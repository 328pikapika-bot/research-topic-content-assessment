"""Concurrent analysis keeps ownership, bounded work and resumable checkpoints."""
import asyncio
import copy

import pytest

from app.agents.content_assessment import analysis_execution as execution
from app.agents.content_assessment import graph as graph_module
from app.agents.content_assessment.graph import ContentAssessmentGraph
from app.agents.content_assessment.schemas import Claim, ContentAssessmentState, ProcessTraceStep


def material(count=7):
    return ContentAssessmentState(raw_user_input="研究材料", claims=[
        Claim(claim_id=f"C{i}", text=f"研究方法{i}及其验证条件") for i in range(count)])


def test_point_parallelism_and_out_of_order_results_never_cross_ownership(monkeypatch):
    monkeypatch.setattr(graph_module, "CONTENT_ASSESSMENT_LLM_ENABLED", False)

    async def run():
        state, graph = material(), ContentAssessmentGraph()
        busy = 0
        peak = 0
        order = []
        snapshots = []

        async def persist(current):
            assert current is state  # Only the canonical merged state is saved.
            snapshots.append(copy.deepcopy(current.model_dump()))
            await asyncio.sleep(0)

        async def point(worker, local, claim):
            nonlocal busy, peak
            cid = claim.claim_id
            busy += 1
            peak = max(peak, busy)
            worker._model_unavailable = cid == "C0"
            # All three workers overlap and complete in a different order.
            await asyncio.sleep(.025 if cid == "C0" else .005)
            assert worker._model_unavailable == (cid == "C0")
            local.output_json.setdefault("reader_comparisons", {})[cid] = {"source": f"E-{cid}"}
            local.output_json.setdefault("comparison_completion", {})[cid] = {"status": "completed"}
            local.output_json.setdefault("source_review_verified", {})["review:" + cid] = [cid]
            local.output_json.setdefault("model_response_diagnostics", []).append({"point": cid})
            local.output_json["model_usage"]["stages"].append({"point": cid})
            local.process_trace["comparison"] = [ProcessTraceStep(step_key="model:0", title=cid, status="completed")]
            await worker._emit_stage_update(local)
            busy -= 1
            order.append(cid)

        graph._on_stage_update = persist
        await execution.run_point_jobs(graph, state, stage="comparison", claims=state.claims, handler=point)
        assert peak == 3 and order[0] != "C0"
        assert state.stage_progress["comparison"].completed == 7
        assert state.stage_progress["comparison"].active_claim_ids == []
        assert len(state.process_trace["comparison"]) == 7
        assert len({step.step_key for step in state.process_trace["comparison"]}) == 7
        assert len(state.output_json["model_response_diagnostics"]) == 7
        assert len(state.output_json["model_usage"]["stages"]) == 7
        for claim in state.claims:
            cid = claim.claim_id
            assert state.output_json["reader_comparisons"][cid] == {"source": f"E-{cid}"}
            assert state.output_json["source_review_verified"]["review:" + cid] == [cid]
        counts = [s["stage_progress"]["comparison"]["completed"] for s in snapshots]
        assert counts == sorted(counts)
        assert any(s["stage_progress"]["comparison"]["active_claim_ids"] for s in snapshots)
    asyncio.run(run())


def test_global_limit_applies_across_concurrent_tasks(monkeypatch):
    monkeypatch.setenv("CONTENT_ASSESSMENT_GLOBAL_POINT_CONCURRENCY", "4")

    async def run():
        busy = 0
        peak = 0

        async def point(worker, local, claim):
            nonlocal busy, peak
            busy += 1
            peak = max(peak, busy)
            await asyncio.sleep(.01)
            busy -= 1

        async def task():
            state = material(6)
            await execution.run_point_jobs(ContentAssessmentGraph(), state, stage="assessment", claims=state.claims, handler=point)
        await asyncio.gather(task(), task(), task())
        assert peak == 4
    asyncio.run(run())


def test_parallel_report_preserves_point_chapters_titles_and_verified_reviews(monkeypatch):
    monkeypatch.setattr(graph_module, "CONTENT_ASSESSMENT_LLM_ENABLED", False)

    async def run():
        state, graph = material(6), ContentAssessmentGraph()
        active, peak = 0, 0
        persisted = []

        async def save(current):
            persisted.append(copy.deepcopy(current.model_dump()))

        async def report(worker, local, claim):
            nonlocal active, peak
            cid = claim.claim_id
            active += 1
            peak = max(peak, active)
            claim.display_title = "报告" + cid
            assert next(c for c in state.claims if c.claim_id == cid).display_title != claim.display_title
            await asyncio.sleep(.02 if cid == "C0" else .005)
            local.output_json.setdefault("scholarly_drafts", {})[cid] = {
                key: [{"text": cid, "evidence_ids": ["E-" + cid]}]
                for key in ("progress", "comparison", "judgement", "evaluation")}
            local.output_json.setdefault("scholarly_unit_completion", {})[cid] = {
                key: {"status": "completed"} for key in ("progress", "comparison", "judgement", "evaluation")}
            local.output_json.setdefault("scholarly_source_reviews", {})[cid] = {"status": "completed"}
            local.output_json.setdefault("source_review_verified", {})["scholarly_source_reviews:" + cid] = [cid]
            await worker._emit_stage_update(local)
            active -= 1

        graph._on_stage_update = save
        await execution.run_point_jobs(graph, state, stage="report", claims=state.claims, handler=report,
            extra_point_maps=("scholarly_drafts", "scholarly_unit_completion", "scholarly_source_reviews"),
            point_timeout_seconds=1)
        assert peak == 3
        assert state.stage_progress["report"].completed == 6
        assert state.stage_progress["report"].total == 6
        for claim in state.claims:
            cid = claim.claim_id
            assert claim.display_title == "报告" + cid
            assert state.output_json["scholarly_drafts"][cid]["comparison"][0]["evidence_ids"] == ["E-" + cid]
            assert state.output_json["source_review_verified"]["scholarly_source_reviews:" + cid] == [cid]
        assert persisted[-1]["stage_progress"]["report"]["completed"] == 6
    asyncio.run(run())


def test_stage_budget_cancels_children_saves_partial_and_resumes_without_rewrite(monkeypatch):
    monkeypatch.setattr(execution, "stage_budget_seconds", lambda: .04)
    events = []
    graph, original = ContentAssessmentGraph(), material(3)

    async def handler(worker, local, claim):
        cid = claim.claim_id
        if local.output_json.get("comparison_completion", {}).get(cid, {}).get("status") == "completed":
            return
        local.output_json.setdefault("reader_comparisons", {})[cid] = {"accepted": cid}
        await worker._emit_stage_update(local)
        try:
            if cid != "C0":
                await asyncio.sleep(10)
            local.output_json.setdefault("comparison_completion", {})[cid] = {"status": "completed"}
            events.append(cid)
        finally:
            events.append("exit:" + cid)

    async def stage(state):
        async with execution.analysis_budget(state, "comparison"):
            await execution.run_point_jobs(graph, state, stage="comparison", claims=state.claims, handler=handler)

    graph._comparison_stage = stage
    async def run():
        result = await graph._make_stage_node("comparison")({"payload": original.model_dump()})
        saved = ContentAssessmentState.model_validate(result["payload"])
        assert saved.current_stage == "awaiting_confirmation"
        assert saved.confirmation.reason == "analysis_budget"
        assert saved.confirmation.options[0]["value"] == "continue_analysis"
        assert saved.resume_from_stage == "comparison"
        assert saved.output_json["analysis_budget"]["status"] == "paused"
        assert saved.stage_progress["comparison"].completed == 1
        assert saved.stage_progress["comparison"].active_claim_ids == []
        assert len(saved.output_json["reader_comparisons"]) == 3
        before = copy.deepcopy(saved.model_dump())
        await asyncio.sleep(.02)
        assert saved.model_dump() == before  # No abandoned worker publishes later.
        assert "exit:C1" in events and "exit:C2" in events
        old = copy.deepcopy(saved.output_json["reader_comparisons"]["C0"])
        monkeypatch.setattr(execution, "stage_budget_seconds", lambda: 1)

        async def finish(worker, local, claim):
            if local.output_json.get("comparison_completion", {}).get(claim.claim_id, {}).get("status") == "completed":
                return
            assert local.output_json["reader_comparisons"][claim.claim_id]["accepted"] == claim.claim_id
            local.output_json.setdefault("comparison_completion", {})[claim.claim_id] = {"status": "completed"}

        saved.confirmation.needed = False
        async with execution.analysis_budget(saved, "comparison"):
            await execution.run_point_jobs(graph, saved, stage="comparison", claims=saved.claims, handler=finish)
        assert saved.stage_progress["comparison"].completed == 3
        assert saved.output_json["reader_comparisons"]["C0"] == old
    asyncio.run(run())


def test_per_point_timeout_preserves_another_points_result(monkeypatch):
    monkeypatch.setattr(execution, "point_budget_seconds", lambda: .03)

    async def run():
        graph, state = ContentAssessmentGraph(), material(2)

        async def point(worker, local, claim):
            if claim.claim_id == "C0":
                await asyncio.sleep(10)
            local.output_json.setdefault("comparison_completion", {})[claim.claim_id] = {"status": "completed"}

        with pytest.raises(execution.AnalysisBudgetExceeded):
            await execution.run_point_jobs(graph, state, stage="comparison", claims=state.claims, handler=point)
        assert state.stage_progress["comparison"].completed == 1
        assert state.output_json["comparison_completion"] == {"C1": {"status": "completed"}}
        assert state.output_json["analysis_budget"]["timed_out_claim_ids"] == ["C0"]
    asyncio.run(run())


def test_prefilled_rule_assessments_are_not_completed_model_analysis():
    from app.agents.content_assessment.schemas import ClaimAssessmentDetail
    graph, state = ContentAssessmentGraph(), material(2)
    state.claim_assessments = [ClaimAssessmentDetail(claim_id=c.claim_id) for c in state.claims]
    graph._refresh_stage_progress(state, "comparison", completed=False)
    assert state.stage_progress["comparison"].completed == 0


def test_analysis_continue_endpoint_uses_saved_stage_without_changing_inputs(monkeypatch, authenticated_scope):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from app.api import routes
    from app.agents.content_assessment.schemas import ContentAssessmentConfirmationRequest

    state, graph = material(2), ContentAssessmentGraph()
    state.output_json["comparison_completion"] = {"C0": {"status": "completed"}}
    state.output_json["reader_comparisons"] = {"C0": {"E1": "已核对的分析"}}
    execution.pause_analysis(graph, state, "comparison")
    state.current_stage = "awaiting_confirmation"
    task = {"task_id": "budget-task", "status": "awaiting_confirmation", "state": state.model_dump()}
    repository = SimpleNamespace(get=AsyncMock(return_value=task))
    manager = SimpleNamespace(is_running=lambda _: False)
    resume = AsyncMock()
    monkeypatch.setattr(routes, "get_task_history_repo", lambda: repository)
    monkeypatch.setattr(routes, "_resume_task", resume)
    with authenticated_scope("platform_admin"):
        response = asyncio.run(routes.submit_content_assessment_confirmation(
            "budget-task", ContentAssessmentConfirmationRequest(selected_option="continue_analysis",
                supplemental_input="不应改变的材料", scope_summary="不应覆盖原边界"),
            x_user_scope="platform_admin", task_manager=manager))
    assert response.status == "running"
    continued = response.state
    assert continued.current_stage == continued.resume_from_stage == "comparison"
    assert not continued.confirmation.needed
    assert continued.raw_user_input == state.raw_user_input
    assert continued.assessment_profile.scope_summary == state.assessment_profile.scope_summary
    assert continued.output_json["reader_comparisons"] == state.output_json["reader_comparisons"]
    assert continued.output_json["analysis_budget"]["status"] == "resuming"
    resume.assert_awaited_once()


def test_deadline_waits_for_inflight_database_write_before_publishing_pause(monkeypatch):
    import threading
    monkeypatch.setattr(execution, "stage_budget_seconds", lambda: .03)

    async def run():
        graph, state = ContentAssessmentGraph(), material(2)
        release = threading.Event()
        entered = threading.Event()
        writes = []
        async def persist(current):
            snapshot = current.model_dump()
            if snapshot["current_stage"] == "comparison" and snapshot["output_json"].get("reader_comparisons"):
                entered.set()
                await asyncio.to_thread(release.wait, 2)
            writes.append(snapshot)
        async def point(worker, local, claim):
            local.output_json.setdefault("reader_comparisons", {})[claim.claim_id] = {"accepted": True}
            await worker._emit_stage_update(local)
            await asyncio.sleep(10)
        async def stage(current):
            async with execution.analysis_budget(current, "comparison"):
                await execution.run_point_jobs(graph, current, stage="comparison", claims=current.claims, handler=point)
        graph._on_stage_update = persist
        graph._comparison_stage = stage
        job = asyncio.create_task(graph._make_stage_node("comparison")({"payload": state.model_dump()}))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            await asyncio.sleep(.05)
            assert not job.done()  # The earlier database write is still joined.
            release.set()
            response = await asyncio.wait_for(job, 1)
            assert response["payload"]["current_stage"] == "awaiting_confirmation"
            assert writes[-1]["current_stage"] == "awaiting_confirmation"
            before = len(writes)
            await asyncio.sleep(.02)
            assert len(writes) == before
        finally:
            release.set()
            if not job.done():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
    asyncio.run(run())

