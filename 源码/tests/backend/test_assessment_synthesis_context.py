import copy
import json

from app.agents.content_assessment.schemas import Claim, ContentAssessmentState
from app.agents.content_assessment.synthesis_context import (
    MAX_SYNTHESIS_BYTES,
    MAX_SYNTHESIS_CHARS,
    MAX_SYNTHESIS_SOURCES,
    bounded_synthesis_packet,
)
from app.agents.content_assessment.synthesis_context import _sentences


def test_sentence_budget_preserves_original_spacing_and_decimal_values():
    assert _sentences("Alpha. Beta. Gamma 2.5 mL.", 13) == "Alpha. Beta."
    assert _sentences("First line\nSecond line\nThird line", 23) == "First line\nSecond line\n"


def test_large_synthesis_covers_every_point_and_only_uses_original_source_excerpts():
    state = ContentAssessmentState(raw_user_input="拟开展肝脏与心脏芯片药物毒性评价。")
    packets = []
    drafts = {}
    originals = {}
    for index in range(30):
        cid = f"C-{index}"
        state.claims.append(Claim(claim_id=cid, text=f"拟开展第{index}组灌流与药物毒性验证。"))
        literature = []
        for source in range(6):
            eid = f"E-{index}-{source}"
            content = ("This study evaluates perfused liver and heart chips using oxygen monitoring. " * 80
                       + "动态灌流监测保留了药物毒性与氧张力的关联。" * 60)
            originals[eid] = content
            literature.append({"id": eid, "title": f"Liver and heart chip study {index}-{source}",
                               "year": 2026, "scope": "摘要", "content": content})
        packets.append({"point": {"id": cid, "name": f"灌流研究{index}"}, "literature": literature})
        drafts[cid] = {key: [{"dimension": f"dimension-{dim}",
                            "text": "动态灌流监测可用于研究药物毒性与氧张力的关联。" * 22,
                            "evidence_ids": [literature[dim]["id"]]}
                           for dim in range(5)] for key in ("judgement", "evaluation")}
    state.output_json["scholarly_drafts"] = drafts
    before = copy.deepcopy((state.model_dump(), packets))
    packet = bounded_synthesis_packet(state, packets)
    serialized = json.dumps(packet, ensure_ascii=False)
    assert len(serialized) <= MAX_SYNTHESIS_CHARS
    assert len(serialized.encode("utf-8")) <= MAX_SYNTHESIS_BYTES
    assert len(packet["literature"]) <= MAX_SYNTHESIS_SOURCES
    assert len(packet["point"]["points"]) == 30
    allowed = {source["id"] for source in packet["literature"]}
    for point in packet["point"]["points"]:
        assert point["judgement"] and point["evaluation"]
        assert any(row["evidence_ids"] for row in point["judgement"])
        assert all(set(row["evidence_ids"]) <= allowed
                   for key in ("judgement", "evaluation") for row in point[key])
    for source in packet["literature"]:
        assert source["excerpted"]
        assert all(part in originals[source["id"]] for part in source["content"].splitlines())
    after = state.model_dump()
    after["output_json"].pop("synthesis_context")
    assert (after, packets) == before


def test_short_source_and_accepted_paragraph_are_kept_without_padding():
    state = ContentAssessmentState(raw_user_input="拟研究灌流条件。")
    state.claims = [Claim(claim_id="C1", text="拟研究灌流条件。")]
    paragraph = {"text": "灌流方案拟观察氧张力。", "evidence_ids": ["E1"], "dimension": "innovation"}
    state.output_json["scholarly_drafts"] = {"C1": {"judgement": [paragraph]}}
    source = {"id": "E1", "title": "灌流研究", "year": 2026, "scope": "摘要", "content": "研究采用氧张力监测。"}
    result = bounded_synthesis_packet(state, [{"point": {"id": "C1", "name": "灌流条件"}, "literature": [source]}])
    assert result["point"]["points"][0]["judgement"][0] == paragraph
    assert result["literature"][0]["content"] == source["content"]
    assert not result["literature"][0]["excerpted"]


def test_source_limit_never_reassigns_a_multi_source_finding(monkeypatch):
    from app.agents.content_assessment import synthesis_context
    monkeypatch.setattr(synthesis_context, 'MAX_SYNTHESIS_SOURCES', 48)
    state = ContentAssessmentState(raw_user_input="拟比较动态监测条件。")
    packets = []
    drafts = {}
    for index in range(30):
        cid = f"C{index}"
        state.claims.append(Claim(claim_id=cid, text="拟比较动态监测条件。"))
        sources = [{"id": f"E{index}-{j}", "title": "动态监测", "content": "动态监测用于比较。"}
                   for j in range(6)]
        packets.append({"point": {"id": cid, "name": "动态监测"}, "literature": sources})
        drafts[cid] = {"judgement": [{"text": "来源分别支持不同监测条件；尚需同口径验证。",
            "evidence_ids": [s["id"] for s in sources]}]}
    state.output_json["scholarly_drafts"] = drafts
    result = bounded_synthesis_packet(state, packets)
    for point in result["point"]["points"]:
        for row in point["judgement"]:
            assert row["evidence_ids"] == drafts[point["id"]]["judgement"][0]["evidence_ids"]
            assert "尚需同口径验证" in row["text"]
    assert state.output_json["synthesis_context"]["omitted_finding_count"] == 22
