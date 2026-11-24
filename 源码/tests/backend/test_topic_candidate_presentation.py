"""Output preference, topic identity and evidence must survive report rendering."""
import asyncio
from copy import deepcopy

import pytest

from app.agents.topic_selection.agent import TopicSelectionAgent
from app.agents.topic_selection.candidate_presentation import normalize_candidate_report
from app.agents.topic_selection.schemas import TopicCandidate, TopicSelectionState
from app.services.topic_selection_report import _bounded_export_state, build_topic_markdown, present_topic_detail


def legacy_report(preference="balanced"):
    state = TopicSelectionState(raw_user_input="城市热暴露研究")
    state.input_profile.output_preference = preference
    state.candidates = [TopicCandidate(candidate_id=f"C{i}", title=f"探索方向：城市形态变量{i}对热暴露的影响",
        display_title="探索方向：城市形态", research_question=f"变量{i}的影响？",
        recommendation_level="pending_evidence") for i in range(1, 6)]
    state.report_plan.citation_map = {"E-a": 7, "E-b": 2}
    state.report_plan.sections = [{"key": "candidate_evaluation", "blocks": [{"kind": "table_ref", "key": "candidate_priority"}, *[
        {"kind": "candidate_detail", "candidate_id": c.candidate_id, "index": i, "title": c.title,
         "fields": [{"label": "研究内容", "value": f"核心问题：变量{i}的影响[7][2]"}]}
        for i, c in enumerate(state.candidates, 1)]]}]
    state.report_plan.table_specs = [{"key": "candidate_priority", "rows": [{"候选题": "探索方向：旧题名"}]}]
    return state


@pytest.mark.parametrize("preference,expected", [("balanced", 3), ("recommended", 5), ("exploratory", 0)])
def test_report_honors_selected_preference_without_promoting_evidence(preference, expected):
    state = legacy_report(preference)
    normalize_candidate_report(state)
    rows = state.report_plan.table_specs[0]["rows"]
    assert [r["方向类型"] for r in rows] == ["推荐方向"] * expected + ["探索方向"] * (5 - expected)
    blocks = state.report_plan.sections[0]["blocks"][1:]
    assert [r["候选题"] for r in rows] == [b["title"] for b in blocks] == [c.title for c in state.candidates]
    assert all("探索方向：" not in c.title for c in state.candidates)
    assert all(c.recommendation_level == "pending_evidence" for c in state.candidates)
    assert state.report_plan.citation_map == {"E-a": 7, "E-b": 2}
    before = state.model_dump()
    normalize_candidate_report(state)
    assert state.model_dump() == before


def test_reordering_keeps_each_design_and_citation_attached_to_its_id():
    state = legacy_report()
    for candidate in state.candidates:
        candidate.direction_type = "recommended" if candidate.candidate_id in {"C2", "C4", "C5"} else "exploratory"
    state.report_plan.executive_summary = "候选题1可与候选选题4进行比较；候选题1至3共享数据。"
    normalize_candidate_report(state)
    assert [c.candidate_id for c in state.candidates] == ["C2", "C4", "C5", "C1", "C3"]
    assert state.report_plan.executive_summary == "候选题4可与候选选题2进行比较；候选题4、1、5共享数据。"
    for index, block in enumerate(state.report_plan.sections[0]["blocks"][1:], 1):
        number = block["candidate_id"][1:]
        assert block["fields"][0]["value"] == f"核心问题：变量{number}的影响[7][2]"
        assert block["index"] == index


def test_frozen_history_and_download_share_presentation_without_overwriting_snapshot():
    state = legacy_report()
    state.report_snapshot.frozen = True
    state.report_snapshot.report_plan_snapshot = state.report_plan.model_dump()
    state.report_snapshot.result_data_snapshot = {"candidates": [c.model_dump() for c in state.candidates]}
    before = state.model_dump()
    detail = present_topic_detail({"state": before})
    presented = _bounded_export_state(TopicSelectionState.model_validate(detail["state"]))
    markdown = build_topic_markdown(state)[0].decode()
    assert "探索方向：" not in markdown
    assert markdown.count("| 推荐方向 |") == 3
    assert markdown.count("| 探索方向 |") == 2
    assert '核心问题：变量1的影响<a class="citation" href="#ref-7">[7]</a><a class="citation" href="#ref-2">[2]</a>' in markdown
    assert [c.model_dump() for c in presented.candidates] == detail["state"]["report_snapshot"]["result_data_snapshot"]["candidates"]
    assert state.model_dump() == before


def test_title_repair_uses_existing_design_and_preserves_scientific_fields(monkeypatch):
    agent = TopicSelectionAgent()
    state = legacy_report()
    state.analysis_policy.model_enabled = True
    state.analysis_policy.mode = "deep"
    state.candidates = state.candidates[:1]
    state.candidates[0].title = "探索方向：城市热暴露的可靠性治理"
    original = deepcopy(state.candidates[0].model_dump())
    async def refine(*args, **kwargs):
        assert kwargs["payload"]["candidates"][0]["research_question"] == original["research_question"]
        return {"candidates": [{"candidate_id": "C1", "title": "城市形态变量对热暴露评估不确定性的影响"}]}
    monkeypatch.setattr(agent, "_stage_model_json", refine)
    asyncio.run(agent._refine_candidate_titles(state))
    assert state.candidates[0].title == "城市形态变量对热暴露评估不确定性的影响"
    assert state.candidates[0].model_dump(exclude={"title"}) == {k: v for k, v in original.items() if k != "title"}


def test_unrepaired_template_title_does_not_publish_as_a_finished_topic(monkeypatch):
    from app.agents.topic_selection.recovery import GenerationRecoveryRequired
    agent = TopicSelectionAgent()
    state = legacy_report()
    state.analysis_policy.model_enabled = True
    state.analysis_policy.mode = "deep"
    state.candidates[0].title = "城市热暴露的工程转化"
    async def empty(*args, **kwargs):
        return {"candidates": []}
    monkeypatch.setattr(agent, "_stage_model_json", empty)
    with pytest.raises(GenerationRecoveryRequired, match="题名"):
        asyncio.run(agent._refine_candidate_titles(state))


def test_title_check_preserves_scientific_slash_notation(monkeypatch):
    agent = TopicSelectionAgent()
    state = legacy_report()
    state.analysis_policy.model_enabled = True
    state.analysis_policy.mode = "deep"
    state.candidates = state.candidates[:1]
    state.candidates[0].title = "紫杉醇对Hela细胞G2/M期阻滞与凋亡的影响"
    async def unexpected(*args, **kwargs):
        pytest.fail("Scientific slash notation must not trigger a title rewrite")
    monkeypatch.setattr(agent, "_stage_model_json", unexpected)
    asyncio.run(agent._refine_candidate_titles(state))


def test_reviewed_title_correction_is_shared_with_candidate_stage_and_report():
    from app.agents.topic_selection.scholarly_report import sync_reviewed_candidate_titles
    state = legacy_report()
    new_title = "城市形态变量1与居民热暴露差异的关系"
    sync_reviewed_candidate_titles(state, {"candidates": [{"id": "C1", "title": new_title}]})
    assert state.candidates[0].title == state.candidates[0].display_title == new_title
    assert state.report_plan.table_specs[0]["rows"][0]["候选题"] == new_title
    assert state.report_plan.sections[0]["blocks"][1]["title"] == new_title
    assert state.report_plan.sections[0]["blocks"][1]["fields"][0]["value"].endswith('[7][2]')
