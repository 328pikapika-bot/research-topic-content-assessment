"""Select a bounded, source-balanced set of grounded assessment points."""
from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections import Counter
from typing import Any

from .schemas import Claim, ContentAssessmentState


MAX_ASSESSMENT_CLAIMS = 30
SELECTION_VERSION = "assessment-workload-v1"
_TYPE_WEIGHT = {"innovation": 60, "technical": 50, "indicator": 40,
                "compliance": 30, "application": 20}

_POINT_OUTPUTS = (
    "reader_comparisons", "reader_research_analyses", "reader_analysis_checks", "comparison_completion",
    "reader_point_evaluations", "reader_evaluation_inputs", "reader_evaluation_completion",
    "reader_evaluation_reviews", "reader_evaluation_basis", "reader_evaluation_drafts", "point_source_recovery",
    "scholarly_drafts", "scholarly_unit_completion", "scholarly_source_reviews",
)


def _sync_claim_relations(state, mapping, candidates, record):
    """Reconcile an old unfinished checkpoint without losing omitted analyses."""
    selected = {claim.claim_id for claim in state.claims}
    known = {claim.claim_id for claim in candidates}
    archive = record.setdefault("archived_claim_outputs", {})

    def ids(values):
        return list(dict.fromkeys(mapping[cid] for cid in values if cid in mapping))

    for key in _POINT_OUTPUTS:
        rows = state.output_json.get(key)
        if isinstance(rows, dict):
            omitted = {cid: value for cid, value in rows.items() if cid in known and cid not in selected}
            if omitted:
                archive.setdefault(key, {}).update(omitted)
                state.output_json[key] = {cid: value for cid, value in rows.items() if cid not in omitted}
    for name in ("claim_evidence_links", "claim_assessments", "novelty_decisions", "advancedness_decisions", "review_tasks"):
        rows = getattr(state, name)
        omitted = [row for row in rows if row.claim_id and row.claim_id not in selected]
        if omitted:
            archive[name] = [row.model_dump(mode="json") for row in omitted]
            setattr(state, name, [row for row in rows if not row.claim_id or row.claim_id in selected])
    for row in state.claim_assessments:
        row.parent_claim_id = mapping.get(row.parent_claim_id, "")
    plans = []
    for plan in state.query_plans:
        original = plan.model_dump(mode="json")
        plan.claim_ids = ids([plan.claim_id, *plan.claim_ids])
        plan.claim_id = plan.claim_ids[0] if plan.claim_ids else ""
        if plan.claim_id:
            plans.append(plan)
        else:
            archive.setdefault("query_plans", []).append(original)
    state.query_plans = plans
    for row in [*state.evidence_records, *state.evidence_chunks]:
        row.claim_ids = ids(row.claim_ids)
        if hasattr(row, "supports_claim_ids"):
            row.supports_claim_ids = ids(row.supports_claim_ids)
        if hasattr(row, "retrieval_intent_ids"):
            row.retrieval_intent_ids = list(dict.fromkeys(
                "claim:" + mapping[value[6:]] if value.startswith("claim:") else value
                for value in row.retrieval_intent_ids if not value.startswith("claim:") or value[6:] in mapping))
    for package in state.work_packages:
        package.source_refs = list(dict.fromkeys(mapping.get(value, value) for value in package.source_refs
                                                 if value not in known or value in mapping))
    for key in ("comparison_gaps",):
        rows = state.output_json.get(key, [])
        if isinstance(rows, list):
            archive[key] = [row for row in rows if row.get("claim_id") not in selected]
            state.output_json[key] = [row for row in rows if row.get("claim_id") in selected]
    model = state.output_json.get("_model_comparison")
    if isinstance(model, dict):
        for key in ("links", "decisions"):
            rows = model.get(key, [])
            archive.setdefault("_model_comparison", {})[key] = [row for row in rows if row.get("claim_id") not in selected]
            model[key] = [row for row in rows if row.get("claim_id") in selected]
    cache = state.output_json.get("source_review_verified", {})
    if isinstance(cache, dict):
        state.output_json["source_review_verified"] = {key: value for key, value in cache.items()
            if not any(key.endswith(":" + cid) for cid in known - selected)}
    for progress in state.stage_progress.values():
        progress.active_claim_ids = [cid for cid in progress.active_claim_ids if cid in selected]
    if "query_groups" in state.output_json:
        state.output_json["query_groups"] = [plan.model_dump(mode="json") for plan in plans]


def _normalized(value: str) -> str:
    # Preserve both order and exponent signs (Ca2+, cm², mg/ml). Formatting
    # variants of the same units may repeat, but incompatible units must not
    # accidentally become equivalent during deduplication.
    text = unicodedata.normalize("NFC", value).casefold()
    # Keep decimal points, mathematical signs and unit separators: removing
    # them could turn different numerical targets into the same assertion.
    text = text.translate(str.maketrans({"，": ",", "。": ".", "；": ";", "：": ":",
                                         "（": "(", "）": ")", "【": "[", "】": "]"}))
    return re.sub(r"\s+", "", text)


def _limit(value: int | None) -> int:
    if value is None:
        value = os.getenv("CONTENT_ASSESSMENT_MAX_CLAIMS", str(MAX_ASSESSMENT_CLAIMS))
    try:
        return max(1, min(MAX_ASSESSMENT_CLAIMS, int(value)))
    except (ValueError, TypeError, OverflowError):
        return MAX_ASSESSMENT_CLAIMS


def _fingerprint(claims: list[Claim]) -> str:
    # Display titles and report grouping are derived later in the pipeline;
    # changing them must not discard the original candidate audit on resume.
    presentation = {"display_title", "parent_claim_id", "aggregation_group", "aggregation_reason",
                    "is_group_representative", "searchable_terms"}
    payload = [claim.model_dump(mode="json", exclude=presentation) for claim in claims]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _same_point(left: Claim, right: Claim) -> bool:
    # Similar methods and shared keywords alone are not a merge criterion.
    # A paraphrase can change an experimental condition or measured result.
    if not _normalized(left.text) or _normalized(left.text) != _normalized(right.text):
        return False
    if left.assertion_type != right.assertion_type:
        return False
    for key in set(left.claim_fields) & set(right.claim_fields):
        a, b = left.claim_fields[key], right.claim_fields[key]
        if a and b and _normalized(a) != _normalized(b):
            return False
    return True


def limit_assessment_claims(state: ContentAssessmentState, limit: int | None = None) -> dict[str, Any]:
    """Keep at most 30 representative points and an audit copy of all candidates.

    Call after extraction/indicator enrichment and before retrieval. Repeating
    the call on the selected state retains the original selection record, so a
    resumed run does not silently lose its omitted source assertions.
    """
    if state.report_snapshot:
        return state.output_json.get("workload_selection", {})
    limit = _limit(limit)
    previous = state.output_json.get("workload_selection") or {}
    same_input = (previous.get("version") == SELECTION_VERSION
                  and previous.get("selected_fingerprint") == _fingerprint(state.claims))
    if same_input and previous.get("limit") == limit:
        return previous

    candidates = list(state.claims)
    original_relations: dict[str, dict[str, Any]] = {}
    original_validation_relations: dict[str, dict[str, Any]] = {}
    if same_input and previous.get("candidate_claims"):
        # A lower operator-configured limit must apply to the original set,
        # not treat the previous selected 30 points as the entire submission.
        current_by_id = {claim.claim_id: claim for claim in state.claims}
        candidates = [current_by_id.get(raw["claim_id"], Claim.model_validate(raw))
                      for raw in previous["candidate_claims"]]
        original_relations = {item["indicator_id"]: item
                              for item in previous.get("candidate_indicators", [])}
        original_validation_relations = {item["indicator_id"]: item
                                         for item in previous.get("candidate_indicator_validations", [])}
    candidate_snapshots = [claim.model_dump(mode="json") for claim in candidates]
    indicator_snapshots = [
        {**indicator.model_dump(mode="json"), **{
            key: original_relations[indicator.indicator_id][key]
            for key in ("source_claim_id", "source_claim_ids")
            if key in original_relations.get(indicator.indicator_id, {})}}
        for indicator in state.indicators]
    validation_snapshots = [
        {**validation.model_dump(mode="json"), **{
            key: original_validation_relations[validation.indicator_id][key]
            for key in ("source_claim_id", "source_claim_ids")
            if key in original_validation_relations.get(validation.indicator_id, {})}}
        for validation in state.indicator_validations]
    groups: list[dict[str, Any]] = []
    by_text: dict[str, list[dict[str, Any]]] = {}
    for index, claim in enumerate(candidates):
        key = _normalized(claim.text)
        matching = next((group for group in by_text.get(key, [])
                         if all(_same_point(member, claim) for member in group["members"])), None)
        if matching is not None:
            matching["members"].append(claim)
            matching["documents"].add(claim.source_document_id or "user_material")
            continue
        group = {"claim": claim, "index": index, "members": [claim],
                 "documents": {claim.source_document_id or "user_material"}}
        groups.append(group)
        by_text.setdefault(key, []).append(group)

    roles = {record.document_id: record.role for record in state.assessment_profile.document_records}

    def importance(group: dict[str, Any]) -> int:
        claim = group["claim"]
        return (_TYPE_WEIGHT.get(claim.claim_type, 20)
                + min(7, sum(bool(value) for value in claim.claim_fields.values())) * 2
                + (5 if any(roles.get(doc) == "PROJECT" for doc in group["documents"]) else 0)
                + (5 if "user_confirmed_fields" in group["documents"] else 0)
                + (2 if claim.source_span and claim.source_document_id else 0))

    remaining = list(groups)
    selected: list[dict[str, Any]] = []
    covered: set[str] = set()
    loads: Counter[str] = Counter()
    types: set[str] = set()
    while remaining and len(selected) < limit:
        # First cover different source materials. Then prefer substantive
        # innovations, methods and verification points while balancing sources.
        def rank(group: dict[str, Any]) -> tuple:
            documents = group["documents"]
            return (bool(documents - covered),
                    importance(group) - min((loads[doc] for doc in documents), default=0) * 8
                    + (6 if group["claim"].claim_type not in types else 0),
                    -group["index"])

        group = max(remaining, key=rank)
        remaining.remove(group)
        selected.append(group)
        covered.update(group["documents"])
        loads.update(group["documents"])
        types.add(group["claim"].claim_type)

    # Existing IDs and source order stay stable for citations, checkpoints and
    # manual corrections. Selection rank does not redefine source numbering.
    selected.sort(key=lambda group: group["index"])
    selected_ids = {group["claim"].claim_id for group in selected}
    mapping = {member.claim_id: group["claim"].claim_id
               for group in selected for member in group["members"]}
    state.claims = [group["claim"] for group in selected]
    for group in selected:
        representative = group["claim"]
        representative.searchable_terms = list(dict.fromkeys(
            term for member in group["members"] for term in member.searchable_terms))
        for member in group["members"]:
            for key, value in member.claim_fields.items():
                if value and not representative.claim_fields.get(key):
                    representative.claim_fields[key] = value
        if representative.parent_claim_id and representative.parent_claim_id not in selected_ids:
            representative.parent_claim_id = mapping.get(representative.parent_claim_id, "")
            if representative.parent_claim_id == representative.claim_id:
                representative.parent_claim_id = ""

    for item, original in zip([*state.indicators, *state.indicator_validations],
                              [*indicator_snapshots, *validation_snapshots]):
        primary = original.get("source_claim_id", "")
        original = list(dict.fromkeys([primary, *original.get("source_claim_ids", [])]))
        mapped = list(dict.fromkeys(mapping[cid] for cid in original if cid in mapping))
        item.source_claim_ids = mapped
        item.source_claim_id = mapping.get(primary, mapped[0] if mapped else "")

    all_documents = {claim.source_document_id or "user_material" for claim in candidates}
    omitted = [group["claim"].claim_id for group in remaining]
    merged = {member.claim_id: group["claim"].claim_id
              for group in groups for member in group["members"][1:]}
    summary = f"已从 {len(candidates)} 项候选中归并筛选 {len(selected)} 项代表性研究要点，最多评估 {limit} 项。"
    if omitted or merged:
        summary += "其余原文及归并关系已保留，评估优先覆盖核心创新、技术方法、关键指标和各份材料。"
    record = {
        "version": SELECTION_VERSION,
        "limit": limit,
        "candidate_count": len(candidates),
        "unique_count": len(groups),
        "selected_count": len(selected),
        "merged_count": len(candidates) - len(groups),
        "omitted_count": len(remaining),
        "selected_claim_ids": [claim.claim_id for claim in state.claims],
        "omitted_claim_ids": omitted,
        "merged_claim_ids": merged,
        "selected_claim_mapping": mapping,
        "source_count": len(all_documents),
        "covered_source_count": len(covered),
        "selection_method": "source_coverage_and_research_priority",
        "summary": summary,
        "explanation": summary,
        "candidate_claims": candidate_snapshots,
        "candidate_indicators": indicator_snapshots,
        "candidate_indicator_validations": validation_snapshots,
        "selected_fingerprint": _fingerprint(state.claims),
        "archived_claim_outputs": previous.get("archived_claim_outputs", {}) if same_input else {},
    }
    _sync_claim_relations(state, mapping, candidates, record)
    state.output_json["workload_selection"] = record
    return record
