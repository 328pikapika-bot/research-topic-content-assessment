import base64
import io
import json
import zipfile

import pytest
from PIL import Image

from app.agents.topic_selection.schemas import TopicSelectionState, TopicCandidate, EvidenceRecord, CandidateEvidenceLink
from app.agents.topic_selection.literature_review import apply_candidate_literature_reviews
from app.services.report_markdown import package_markdown
from app.services.report_readability import readable_assessment_sections, literature_counts
from app.agents.content_assessment.schemas import ContentAssessmentState, ReportSnapshot, ReportSectionSpec, ReportBlock


def test_literature_review_replaces_generic_text_without_changing_source_relations():
    state = TopicSelectionState(raw_user_input="城市绿地降温")
    state.evidence_pool = [EvidenceRecord(evidence_id="E1", title="绿地空间布局研究", abstract="研究比较了不同绿地布局与地表温度的关系，并讨论空间尺度的影响。")]
    candidate = TopicCandidate(candidate_id="C1", title="绿地布局与降温范围", research_question="布局如何影响降温范围？", evidence_ids=["E1"],
        evidence_links=[CandidateEvidenceLink(link_id="L1", candidate_id="C1", evidence_id="E1", relation="context")],
        reader_content={"background_summary": {"statements": [{"text": "已有研究比较了绿地布局与地表温度的关系，并讨论空间尺度对观察结果的影响，可供本题设置不同尺度的布局对照。", "evidence_ids": ["E1"]}]}})
    state.candidates = [candidate]
    state.report_plan.citation_map = {"E1": 7}
    state.report_plan.sections = [{"key": "candidates", "blocks": [{"kind": "candidate_detail", "candidate_id": "C1", "fields": [{"label": "研究内容", "value": "核心问题：布局影响降温范围。[7]"}, {"label": "相关文献", "value": "通用背景"}]}]}]
    apply_candidate_literature_reviews(state)
    fields = state.report_plan.sections[0]["blocks"][0]["fields"]
    assert fields[0]["value"] == "核心问题：布局影响降温范围。[7]"
    assert fields[1]["label"] == "文献依据综述"
    assert "空间尺度" in fields[1]["value"] and fields[1]["value"].endswith("[7]")
    assert "不据此推定" not in fields[1]["value"]
    assert state.candidates[0].evidence_links[0].relation == "context"
    before = state.model_dump()
    apply_candidate_literature_reviews(state)
    assert before == state.model_dump()


def test_material_version_hash_removed_only_from_known_table_and_duplicates_are_exact():
    fingerprint = "a" * 64
    section = ReportSectionSpec(section_key="scope", title="评估说明", blocks=[
        ReportBlock(kind="table", text=f"| 材料 | 版本或内容依据 |\n| --- | --- |\n| 指南 | {fingerprint} |"),
        ReportBlock(text="相同观察。", evidence_ids=["E1"]),
        ReportBlock(text="相同观察。", evidence_ids=["E1"]),
        ReportBlock(text="相同观察。", evidence_ids=["E2"]),
        ReportBlock(text="不同条件下该观察未成立。", evidence_ids=["E1"]),
    ])
    result = readable_assessment_sections([section])[0]
    assert fingerprint not in result.content and "未标注版本" in result.content
    assert len(result.blocks) == 4
    assert fingerprint in section.blocks[0].text and len(section.blocks) == 5


def test_citation_count_deduplicates_source_aliases_by_published_number():
    state = ContentAssessmentState(raw_user_input="研究")
    state.report_snapshot = ReportSnapshot(snapshot_id="s", generated_at="2026-11-19", citation_numbers={"E1": 1, "E2": 1, "E3": 2})
    assert literature_counts(state) == (0, 2)


def test_reviewed_synthesis_is_shared_by_candidate_and_report_without_rewriting_design(tmp_path, monkeypatch):
    from app.agents.topic_selection import literature_review as review
    monkeypatch.setattr(review, "REVIEW_ROOT", tmp_path)
    state = TopicSelectionState(raw_user_input="绿地研究")
    state.evidence_pool = [EvidenceRecord(evidence_id="E1", title="尺度效应研究", abstract="研究比较了不同尺度的地表温度。")]
    candidate = TopicCandidate(candidate_id="C1", title="绿地尺度与降温", research_question="尺度如何影响观测？", evidence_ids=["E1"])
    state.candidates = [candidate]
    state.report_plan.citation_map = {"E1": 4}
    state.report_plan.sections = [{"blocks": [{"kind": "candidate_detail", "candidate_id": "C1", "fields": [{"label": "研究内容", "value": "核心问题：比较空间尺度。[4]"}]}]}]
    statements = [{"text": "已有研究比较不同尺度的地表温度，可为本题设置尺度对照提供参考。", "evidence_ids": ["E1"]}]
    (tmp_path / f"{review.review_key(candidate,state)}.json").write_text(json.dumps({"source_review_passed": True, "statements": statements}), encoding="utf-8")
    review.apply_candidate_literature_reviews(state)
    fields = state.report_plan.sections[0]["blocks"][0]["fields"]
    assert candidate.reader_content["literature_review"] == []
    assert fields[0]["value"] == "核心问题：比较空间尺度。[4]"
    # Unvalidated v1 files are not silently promoted to current synthesis.
    candidate.reader_content["literature_review"] = statements
    review.apply_candidate_literature_reviews(state)
    assert fields[0]["value"] == "核心问题：比较空间尺度。[4]"
    assert state.report_plan.sections[0]["blocks"][0]["fields"][1] == {"label": "文献依据综述", "value": statements[0]["text"] + " [4]"}
    old_key = review.review_key(candidate, state)
    candidate.reader_content["research_content"] = {"research_object": {"text": "不同研究对象"}}
    assert review.review_key(candidate, state) != old_key


def test_markdown_bundle_contains_every_image_with_resolvable_relative_paths():
    stream = io.BytesIO()
    Image.new("RGB", (20, 20), "blue").save(stream, "PNG")
    image = base64.b64encode(stream.getvalue()).decode()
    result, _ = package_markdown(f"# 报告\n![图1](data:image/png;base64,{image})\n![图2](data:image/png;base64,{image})", "报告")
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        text = archive.read("report.md").decode()
        assert text.count("images/figure-01.png") == 2
        assert archive.read("images/figure-01.png") == stream.getvalue()
        assert "阅读说明.txt" in archive.namelist()
    with pytest.raises(ValueError, match="未完整打包"):
        package_markdown("![遗失图片](images/missing.png)", "报告")


def test_legacy_concise_network_keeps_all_verified_results(monkeypatch):
    import app.services.research_graph_rendering as rendering
    seen = []
    monkeypatch.setattr(rendering, "_card_full_title", lambda draw, box, label, *a, **k: seen.append(label))
    rows = [{"crosslink_id": f"X{i}", "opportunity": f"研究机会{i}", "core": "地理学", "expansion": f"拓展学科{i}", "method": "对照方法"} for i in range(8)]
    parts = rendering.topic_opportunity_parts(rows, concise=True)
    assert len(parts) == 3
    assert all(row["opportunity"] in seen for row in rows)
