"""Keep candidate identity, reader grouping and report order consistent."""
from __future__ import annotations

import re
from typing import Any


def clean_candidate_title(value: str) -> str:
    # A direction label is metadata, never part of a scientific title.
    return re.sub(r"^(?:(?:探索方向|推荐方向|推荐选题)\s*[:：]\s*)+", "", str(value or "").strip()).strip()


def candidate_direction(candidate: Any) -> str:
    if candidate.direction_type in {"recommended", "exploratory"}:
        return candidate.direction_type
    if candidate.recommendation_level == "recommended" or candidate.convergence_valid:
        return "recommended"
    if candidate.recommendation_level == "exploratory" or re.match(
        r"^探索方向\s*[:：]", candidate.title or candidate.display_title
    ):
        return "exploratory"
    return "candidate"


def assign_direction_types(state: Any) -> None:
    """Honor the chosen output preference without upgrading evidence grades."""
    preference = state.input_profile.output_preference
    if preference is None:
        for candidate in state.candidates:
            direction = candidate_direction(candidate)
            if direction != "candidate":
                candidate.direction_type = direction
        return
    quota = {"balanced": min(3, len(state.candidates)),
             "recommended": len(state.candidates), "exploratory": 0}[preference]
    # Preserve already assigned designs and curated case identities. Repair a
    # legacy grouping only if it does not meet the explicitly selected output.
    if (all(c.direction_type in {"recommended", "exploratory"} for c in state.candidates)
            and sum(c.direction_type == "recommended" for c in state.candidates) == quota):
        return
    scores = {item.candidate_id: item.total for item in state.score_breakdowns}
    ordered = sorted(state.candidates, key=lambda c: (c.convergence_valid, scores.get(c.candidate_id, -1)), reverse=True)
    for index, candidate in enumerate(ordered):
        candidate.direction_type = "recommended" if index < quota else "exploratory"


def normalize_candidate_report(state: Any) -> None:
    """Adapt a render copy, keeping fields, citations and IDs on their candidate."""
    original = list(state.candidates)
    assign_direction_types(state)
    aliases: dict[str, set[str]] = {}
    for candidate in original:
        title = clean_candidate_title(candidate.title or candidate.display_title)
        for old in (candidate.title, candidate.display_title):
            if old and old != title and not title.startswith(old):
                aliases.setdefault(old, set()).add(title)
        candidate.title = candidate.display_title = title
    rank = {"recommended": 0, "candidate": 1, "exploratory": 2}
    state.candidates.sort(key=lambda c: rank[candidate_direction(c)])
    numbered = {c.candidate_id: index for index, c in enumerate(state.candidates, 1)}
    old_numbers = {str(i): str(numbered[c.candidate_id]) for i, c in enumerate(original, 1)}
    by_id = {c.candidate_id: c for c in original}
    by_title = {clean_candidate_title(c.title): c for c in original}
    replacements = {old: next(iter(titles)) for old, titles in aliases.items() if len(titles) == 1}
    pattern = re.compile("|".join(re.escape(t) for t in sorted(replacements, key=len, reverse=True))) if replacements else None

    def renumber(match):
        start, end = int(match[2]), int(match[3] or match[2])
        if not 1 <= start <= end <= len(original):
            return match[0]
        numbers = [old_numbers[str(i)] for i in range(start, end + 1)]
        if numbers == [str(i) for i in range(start, end + 1)]:
            return match[0]
        return match[1] + '、'.join(numbers)

    def adapt(value):
        if isinstance(value, str):
            text = pattern.sub(lambda m: replacements[m[0]], value) if pattern else value
            return re.sub(r"(候选(?:选)?题\s*)(\d+)(?:\s*(?:至|到|—|～|~|-)\s*(?:候选(?:选)?题\s*)?(\d+))?(?!\d)",
                          renumber, text)
        if isinstance(value, list):
            rows = [adapt(item) for item in value]
            slots = [i for i, row in enumerate(rows) if isinstance(row, dict) and row.get("kind") == "candidate_detail"]
            ordered = sorted((rows[i] for i in slots), key=lambda row: row.get("index", 999))
            for i, row in zip(slots, ordered):
                rows[i] = row
            return rows
        if not isinstance(value, dict) or value.get("kind") == "reference_list" or value.get("key") == "references":
            return value
        result = {key: item if key in {"citation_map", "citation_links", "url", "doi"} or key.endswith(("_id", "_ids")) else adapt(item)
                  for key, item in value.items()}
        if value.get("kind") == "candidate_detail":
            candidate = by_id.get(value.get("candidate_id")) or by_title.get(clean_candidate_title(value.get("title", "")))
            index = value.get("index")
            if candidate is None and isinstance(index, int) and 1 <= index <= len(original):
                candidate = original[index - 1]
            if candidate is not None:
                result.update(candidate_id=candidate.candidate_id, index=numbered[candidate.candidate_id], title=candidate.title)
        return result

    plan = state.report_plan
    for field in ("sections", "section_specs", "table_specs", "executive_summary"):
        setattr(plan, field, adapt(getattr(plan, field)))
    labels = {"recommended": "推荐方向", "exploratory": "探索方向", "candidate": "候选方向"}
    for table in plan.table_specs:
        if table.get("key") == "candidate_priority":
            table.update(columns=["优先级", "候选题", "方向类型"], column_widths=[0.6, 4.9, 1.3], rows=[
                {"优先级": i, "候选题": c.title, "方向类型": labels[candidate_direction(c)]}
                for i, c in enumerate(state.candidates[:5], 1)
            ])
    for entry in plan.toc_entries:
        entry.title = adapt(entry.title)
    # Old chart labels can contain shortened titles; prefer the saved identity.
    for chart in plan.chart_specs:
        for row in chart.get("data", {}).get("rows", []):
            if not isinstance(row, dict):
                continue
            candidate = by_id.get(row.get("candidate_id"))
            if candidate is not None and "label" in row:
                row["label"] = candidate.title
