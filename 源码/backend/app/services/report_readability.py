"""Shared reader projections for saved reports. Never mutate audit records."""
from __future__ import annotations

import re


def literature_counts(state, kind="assessment"):
    if kind == "topic":
        pool = state.evidence_pool
        refs = [b for s in state.report_plan.sections for b in s.get("blocks", []) if b.get("kind") == "reference_list"]
        ids = {r.get("evidence_id") or f"ref:{r.get('number')}" for b in refs for r in b.get("items", [])}
        cited = len(ids) if refs else len(set(state.report_plan.citation_map))
    else:
        pool = state.evidence_records
        cited = len(set(state.report_snapshot.citation_numbers.values())) if state.report_snapshot else 0
        if state.report_snapshot and "evidence_records" in state.report_snapshot.audit_data:
            pool = state.report_snapshot.audit_data["evidence_records"]
    retrieved = len({e.get("evidence_id") if isinstance(e, dict) else e.evidence_id for e in pool})
    return retrieved, cited


def literature_count_text(state, kind="assessment"):
    retrieved, cited = literature_counts(state, kind)
    return f"检索文献 {retrieved} 篇；报告引用 {cited} 篇"


def material_version_description(document):
    """A fingerprint verifies bytes, not a human-authored document version."""
    for key in ("version", "version_label"):
        value = getattr(document, key, "")
        if value:
            return str(value)
    return "材料未标注版本；按本次提交内容评估"


def readable_assessment_sections(sections):
    """Remove exact duplicate blocks within a section, retaining source identity.

    Semantically similar paragraphs are kept: they may differ in conditions,
    negations or citations. Only the known material-version table is sanitized.
    """
    result = []
    for original in sections:
        spec = original.model_copy(deep=True)
        seen = set()
        blocks = []
        for block in spec.blocks:
            if block.kind == "table" and "版本或内容依据" in block.text:
                lines = block.text.splitlines()
                lines = [re.sub(r"(?<=\|)\s*(?:sha256[:：]?)?[a-fA-F0-9]{32,128}\s*(?=\|)",
                                " 材料未标注版本；按本次提交内容评估 ", line) for line in lines]
                block.text = "\n".join(lines)
            identity = (block.kind, block.text.strip(), block.claim_id,
                        tuple(block.evidence_ids), block.heading_level)
            if block.kind not in {"heading", "figure", "table"} and identity in seen:
                continue
            seen.add(identity)
            blocks.append(block)
        spec.blocks = blocks
        if blocks:
            from app.agents.content_assessment.report_composition import refresh_section
            refresh_section(spec)
        result.append(spec)
    return result


def present_assessment_detail(detail):
    """History and public cases share the same copy used by current exports."""
    from copy import deepcopy
    from app.agents.content_assessment.schemas import ReportSectionSpec
    presented = deepcopy(detail)
    state = presented.get("state") or {}
    snapshot = state.get("report_snapshot") or {}
    sections = snapshot.get("sections") or (state.get("report_plan") or {}).get("section_specs") or []
    if sections:
        values = [s.model_dump() for s in readable_assessment_sections([ReportSectionSpec.model_validate(s) for s in sections])]
        if snapshot:
            snapshot["sections"] = values
        state.setdefault("report_plan", {}).update(section_specs=values, sections=values)
    for trace in [*presented.get("stage_trace", []), *state.get("stage_trace", [])]:
        if trace.get("stage_key") == "document_intake":
            trace["stage_name"] = "需求解析与评估边界确认"
    return presented


def restore_topic_graph_branches(state):
    """Restore saved grounded branches hidden by an older chart display cap."""
    if not state.crosslinks:
        return
    from app.agents.topic_selection.agent import TopicSelectionAgent
    generated = next((c for c in TopicSelectionAgent._chart_specs(state)
                      if c.get("key") == "discipline_network"), None)
    if not generated or not generated["data"]["rows"]:
        return
    for chart in state.report_plan.chart_specs:
        if chart.get("key") == "discipline_network":
            chart["data"] = {**chart.get("data", {}), **generated["data"]}
            chart["data"].pop("display_limit", None)
