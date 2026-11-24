"""Bound report synthesis to accepted point findings and cited source excerpts."""
from __future__ import annotations

import json
import re


MAX_SYNTHESIS_CHARS = 90000
MAX_SYNTHESIS_BYTES = 180000
MAX_SOURCE_CHARS = 900
# Up to six selected sources per point; the character/byte budget below is
# what bounds model input. Keep all thirty points' citations when possible.
MAX_SYNTHESIS_SOURCES = 180


def _sentences(text, limit):
    """Use consecutive original sentences; never relabel model text as a quote."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    # Split *after* a boundary without consuming the original whitespace or
    # line break. Consuming separators here used to turn "Alpha. Beta." into
    # "Alpha.Beta." in the synthesis packet.
    pieces = re.split(r"(?<=[。！？；!?;])|(?<!\d)(?<=\.)(?!\d)|(?<=\n)", text)
    selected = []
    size = 0
    for piece in pieces:
        if not piece:
            continue
        if size + len(piece) > limit:
            break
        selected.append(piece)
        size += len(piece)
    return "".join(selected) or text[:limit]


def _finding_excerpt(text, limit):
    """Do not cut off a later qualification within an accepted sentence."""
    text = str(text or "")
    if len(text) <= limit:
        return text
    sentences = re.findall(r".+?(?:[。！？!?]|(?<!\d)\.(?!\d)|$)", text, flags=re.S)
    kept = []
    for sentence in sentences:
        if kept and len("".join(kept)) + len(sentence) > limit:
            break
        kept.append(sentence)
        if len("".join(kept)) >= limit:
            break
    return "".join(kept)


def _terms(text):
    return set(re.findall(r"[A-Za-z][A-Za-z0-9-]{2,}|[\u4e00-\u9fff]{2}", str(text or "").lower()))


def _source_excerpt(content, context, limit):
    content = str(content or "")
    if len(content) <= limit:
        return content
    terms = _terms(context)
    sentences = [s for s in re.split(r"(?<=[。！？；.!?;])\s*|\n+", content) if s.strip()]
    ranked = sorted(enumerate(sentences), key=lambda pair: (-len(terms & _terms(pair[1])), pair[0]))
    kept = []
    size = 0
    for index, sentence in ranked:
        if size + len(sentence) <= limit:
            kept.append((index, sentence))
            size += len(sentence)
    if kept:
        return "\n".join(sentence for _, sentence in sorted(kept))
    return content[:limit]


def bounded_synthesis_packet(state, point_packets):
    """Read all point findings; send bounded original excerpts to the writer.

    Report point chapters and stored source records are left intact. Synthesis
    cites only the sources present here; a source omitted from this packet is
    still available in the point chapter and its original audit record.
    """
    drafts = state.output_json.get("scholarly_drafts", {})
    packet_by_id = {packet["point"]["id"]: packet for packet in point_packets}
    shared_design = next(iter(point_packets), {}).get("material_design", {})
    # Cover the points first, then add supplementary cited sources. Do not
    # take sources from the first few points only.
    source_groups = []
    for claim in state.claims:
        packet = packet_by_id[claim.claim_id]
        available = {s["id"] for s in packet["literature"]}
        groups = [list(dict.fromkeys(row.get("evidence_ids", [])))
            for key in ("judgement", "evaluation")
            for row in drafts.get(claim.claim_id, {}).get(key, [])
            if set(row.get("evidence_ids", [])) <= available]
        source_groups.append(groups)
    allowed = set()
    for index in range(max(map(len, source_groups), default=0)):
        for groups in source_groups:
            if index < len(groups) and len(allowed | set(groups[index])) <= MAX_SYNTHESIS_SOURCES:
                allowed.update(groups[index])
    # Every point remains represented. If a submission has unusually verbose
    # accepted rows, decrease each row's summary excerpt before adding sources.
    row_limit, source_limit = 240, MAX_SOURCE_CHARS
    while True:
        points, sources, contexts = [], {}, {}
        for claim in state.claims:
            cid = claim.claim_id
            packet = packet_by_id[cid]
            available = {s["id"]: s for s in packet["literature"]}
            point = {"id": cid, "name": _sentences(packet["point"]["name"], 120),
                     "text": _sentences(claim.text, 500), "assertion_type": claim.assertion_type,
                     "judgement": [], "evaluation": []}
            for key in ("judgement", "evaluation"):
                rows = drafts.get(cid, {}).get(key, [])
                # Prefer one accepted paragraph per dimension, retaining all
                # dimensions rather than selecting only early point numbers.
                dimensions = set()
                for row in rows:
                    dimension = row.get("dimension", "")
                    if dimension in dimensions:
                        continue
                    ids = list(dict.fromkeys(row.get("evidence_ids", [])))
                    # Paragraph references are indivisible. Removing just one
                    # reference could attribute its facts to another paper.
                    if not set(ids) <= available.keys() & allowed:
                        continue
                    dimensions.add(dimension)
                    clean = {"text": _finding_excerpt(row.get("text"), row_limit), "evidence_ids": ids}
                    if dimension:
                        clean["dimension"] = dimension
                    point[key].append(clean)
                    for eid in ids:
                        sources[eid] = available[eid]
                        contexts.setdefault(eid, []).append(clean["text"])
            points.append(point)
        result = {
            "material_type": state.report_preferences.resolved_artifact_type,
            "point": {"id": "summary", "points": points},
            "material_design": {"submitted_text": _sentences(state.raw_user_input, 3000),
                "research_content": _sentences(shared_design.get("research_content"), 4000),
                "technical_route": _sentences(shared_design.get("technical_route"), 3000)},
            "indicators": [],
            "literature": [{"id": eid, "title": _sentences(source.get("title"), min(180, source_limit)),
                "year": source.get("year"), "scope": source.get("scope"),
                "content": _source_excerpt(source.get("content"), " ".join(contexts[eid]), source_limit),
                "excerpted": len(str(source.get("content") or "")) > source_limit}
                for eid, source in sources.items()],
        }
        serialized = json.dumps(result, ensure_ascii=False)
        if len(serialized) <= MAX_SYNTHESIS_CHARS and len(serialized.encode("utf-8")) <= MAX_SYNTHESIS_BYTES:
            state.output_json["synthesis_context"] = {
                "point_count": len(points), "source_count": len(sources),
                "input_characters": len(serialized), "input_bytes": len(serialized.encode("utf-8")),
                "row_excerpt_limit": row_limit, "source_excerpt_limit": source_limit,
                "scope": "accepted_point_findings_and_original_source_excerpts",
                "omitted_finding_count": sum(
                    bool(row.get("evidence_ids")) and not set(row["evidence_ids"]) <= allowed
                    for sections in drafts.values() for key in ("judgement", "evaluation")
                    for row in sections.get(key, [])),
            }
            return result
        if row_limit <= 80 and source_limit <= 120:
            # The approved hard claim limit bounds the point count. Preserve
            # a final explicit guard for malformed historical checkpoints.
            raise ValueError("研究汇总输入超出处理范围，请分批汇总已保存的研究要点")
        row_limit = max(80, int(row_limit * .75))
        source_limit = max(120, int(source_limit * .65))
