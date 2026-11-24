"""Bound point analysis and merge isolated results before durable publication."""
from __future__ import annotations

import asyncio
import copy
import os
import types
from contextlib import asynccontextmanager
from datetime import datetime
from weakref import WeakKeyDictionary

from .schemas import ConfirmationState


def _setting(name, default, lower, upper):
    try:
        return max(lower, min(upper, float(os.getenv(name, str(default)))))
    except (TypeError, ValueError, OverflowError):
        return default


def stage_budget_seconds():
    return _setting("CONTENT_ASSESSMENT_ANALYSIS_BUDGET_SECONDS", 600, 30, 1200)


def point_budget_seconds():
    return _setting("CONTENT_ASSESSMENT_POINT_BUDGET_SECONDS", 240, 10, 600)


def task_parallelism():
    return int(_setting("CONTENT_ASSESSMENT_POINT_CONCURRENCY", 3, 1, 3))


_LOOP_LIMITERS = WeakKeyDictionary()


def _global_limiter():
    loop = asyncio.get_running_loop()
    if loop not in _LOOP_LIMITERS:
        _LOOP_LIMITERS[loop] = asyncio.Semaphore(int(_setting(
            "CONTENT_ASSESSMENT_GLOBAL_POINT_CONCURRENCY", 6, 1, 12)))
    return _LOOP_LIMITERS[loop]


class AnalysisBudgetExceeded(Exception):
    """A deliberate checkpoint pause, distinct from a failed generation."""


@asynccontextmanager
async def analysis_budget(state, stage):
    """Include source recovery and model/reviewer waits in the stage deadline."""
    if state.report_snapshot:
        yield
        return
    seconds = stage_budget_seconds()
    previous = state.output_json.get("analysis_budget", {})
    state.output_json["analysis_budget"] = {
        "stage": stage, "status": "running", "budget_seconds": seconds,
        "started_at": datetime.now().astimezone().isoformat(),
        "point_concurrency": task_parallelism(),
        "continuing": previous.get("stage") == stage and previous.get("status") in {"paused", "resuming"},
    }
    try:
        async with asyncio.timeout(seconds):
            yield
    except TimeoutError as exc:
        raise AnalysisBudgetExceeded() from exc
    else:
        state.output_json["analysis_budget"]["status"] = "completed"


def pause_analysis(graph, state, stage):
    graph._refresh_stage_progress(state, stage, completed=False)
    progress = state.stage_progress[stage]
    progress.active_claim_ids = []
    budget = state.output_json.setdefault("analysis_budget", {})
    budget.update(stage=stage, status="paused", completed=progress.completed,
                  total=progress.total, remaining=max(0, progress.total - progress.completed))
    prompt = (f"本轮已完成 {progress.completed}/{progress.total} 项分析，已保存现有结果。"
              "本轮已达到处理时限，可继续分析剩余要点。")
    state.confirmation = ConfirmationState(needed=True, reason="analysis_budget", prompt=prompt,
        options=[{"value": "continue_analysis", "label": "继续分析剩余要点"}])
    state.resume_from_stage = stage
    state.output_json.pop("generation_recovery", None)
    now = datetime.now().astimezone().isoformat()
    for steps in state.process_trace.values():
        for step in steps:
            if step.status == "running":
                step.status = "blocked"
                step.completed_at = now
                step.summary = "本轮分析暂停，现有结果已保存。"


_POINT_MAPS = (
    "reader_comparisons", "reader_research_analyses", "reader_analysis_checks",
    "comparison_completion", "reader_point_evaluations", "reader_evaluation_inputs",
    "reader_evaluation_completion", "reader_evaluation_reviews", "reader_evaluation_basis",
    "reader_evaluation_drafts",
)


def _worker_state(state):
    # Large, read-only evidence/material lists can be shared. Each mutable
    # output map is private; only the current point's rows are merged below.
    worker = state.model_copy()
    worker.output_json = copy.deepcopy({key: value for key, value in state.output_json.items()
                                       if key != "workload_selection"})
    worker.process_trace = {}
    worker.stage_progress = copy.deepcopy(state.stage_progress)
    worker.output_json["model_response_diagnostics"] = []
    worker.output_json["model_usage"] = {"stages": []}
    return worker


async def run_point_jobs(graph, state, *, stage, claims, handler,
                         extra_point_maps=(), point_timeout_seconds=None, stop_map=""):
    """At most three jobs per task and six globally; never persist worker copies."""
    if not claims or state.report_snapshot:
        return
    lock = asyncio.Lock()
    active = set()
    timed_out = []
    interrupted = asyncio.Event()
    queue = iter(claims)
    # Sharing the HTTP client avoids one connection pool per point. Runtime
    # flags remain private to each graph copy. Creation does not perform I/O.
    from . import graph as graph_module
    if graph._model_client is None and graph_module.CONTENT_ASSESSMENT_LLM_ENABLED:
        try:
            graph._model_client = graph_module.DeepSeekClient()
        except (graph_module.DeepSeekClientError, ValueError):
            # The ordinary request path records a controlled fallback if
            # model configuration is missing, rather than failing the stage.
            pass

    async def publish(worker_graph, worker, cid, *, finished=False):
        async with lock:
            for key in (*_POINT_MAPS, *extra_point_maps):
                value = worker.output_json.get(key, {})
                target = state.output_json.setdefault(key, {})
                if cid in value:
                    target[cid] = copy.deepcopy(value[cid])
                elif cid in target:
                    target.pop(cid, None)
            verified = state.output_json.setdefault("source_review_verified", {})
            for key, value in worker.output_json.get("source_review_verified", {}).items():
                if key.endswith(":" + cid):
                    verified[key] = copy.deepcopy(value)
            for key in ("comparison_gaps",):
                state.output_json[key] = [row for row in state.output_json.get(key, [])
                                         if row.get("claim_id") != cid] + copy.deepcopy([
                    row for row in worker.output_json.get(key, []) if row.get("claim_id") == cid])
            model = worker.output_json.get("_model_comparison")
            if isinstance(model, dict):
                combined = state.output_json.setdefault("_model_comparison", {"links": [], "decisions": []})
                for key in ("links", "decisions"):
                    combined[key] = [row for row in combined.get(key, []) if row.get("claim_id") != cid] + copy.deepcopy([
                        row for row in model.get(key, []) if row.get("claim_id") == cid])
                if not any(combined.values()):
                    state.output_json.pop("_model_comparison", None)
            # Drain new call records rather than replaying another worker's
            # baseline. Process steps keep their identity while status changes.
            for key in ("model_response_diagnostics",):
                records = worker.output_json.get(key, [])
                state.output_json.setdefault(key, []).extend(records)
                del state.output_json[key][:-100]
                records.clear()
            records = worker.output_json.get("model_usage", {}).get("stages", [])
            state.output_json.setdefault("model_usage", {}).setdefault("stages", []).extend(records)
            records.clear()
            for trace_stage, steps in worker.process_trace.items():
                target = state.process_trace.setdefault(trace_stage, [])
                for index, step in enumerate(steps):
                    identity = f"{trace_stage}:point:{cid}:{index}"
                    saved = step.model_copy(update={"step_key": identity}, deep=True)
                    position = next((i for i, old in enumerate(target) if old.step_key == identity), None)
                    if position is None:
                        target.append(saved)
                    else:
                        target[position] = saved
            if worker_graph._model_block_reason:
                graph._model_block_reason = worker_graph._model_block_reason
            if finished:
                active.discard(cid)
            graph._refresh_stage_progress(state, stage, completed=False)
            state.stage_progress[stage].active_claim_ids = [c.claim_id for c in state.claims if c.claim_id in active]
            await graph._emit_stage_update(state)

    async def consume():
        while True:
            if interrupted.is_set():
                return
            try:
                claim = next(queue)
            except StopIteration:
                return
            async with _global_limiter():
                if interrupted.is_set():
                    return
                cid = claim.claim_id
                worker = _worker_state(state)
                # Report drafting may refine a point's display title. Keep
                # that mutation local until this point is published.
                job_claim = claim.model_copy(deep=True) if stage == "report" else claim
                if stage == "report":
                    worker.claims = [job_claim if c.claim_id == claim.claim_id else c for c in state.claims]
                worker_graph = copy.copy(graph)
                worker_graph._model_unavailable = False
                # Tests and integrations may override methods on an instance.
                # Bound methods must still see the worker's private flags and
                # callback. Plain injected functions keep their own contract.
                for name, value in vars(worker_graph).items():
                    if isinstance(value, types.MethodType) and value.__self__ is graph:
                        setattr(worker_graph, name, types.MethodType(value.__func__, worker_graph))
                # Bind model/progress methods to the copied graph; ordinary
                # instance test doubles are intentionally preserved.
                async def update(current, job_graph=worker_graph, job_cid=cid):
                    await publish(job_graph, current, job_cid)
                worker_graph._on_stage_update = update
                active.add(cid)
                try:
                    timeout = point_budget_seconds() if point_timeout_seconds is None else point_timeout_seconds
                    async with asyncio.timeout(timeout):
                        await handler(worker_graph, worker, job_claim)
                except TimeoutError:
                    timed_out.append(cid)
                finally:
                    if stop_map and worker.output_json.get(stop_map, {}).get(cid):
                        interrupted.set()
                    for steps in worker.process_trace.values():
                        for step in steps:
                            if step.status == "running":
                                step.status = "blocked"
                                step.summary = "本轮处理暂停，现有结果已保存。"
                                step.completed_at = datetime.now().astimezone().isoformat()
                    # Await this before releasing the slot or returning a
                    # pause. No child may publish after the final checkpoint.
                    if stage == "report":
                        claim.display_title = job_claim.display_title
                    await publish(worker_graph, worker, cid, finished=True)

    jobs = [asyncio.create_task(consume()) for _ in range(min(task_parallelism(), len(claims)))]
    try:
        await asyncio.gather(*jobs)
    finally:
        for job in jobs:
            if not job.done() and not job.cancelling():
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        active.clear()
        graph._refresh_stage_progress(state, stage, completed=False)
        state.stage_progress[stage].active_claim_ids = []
    if timed_out:
        if stage == "report":
            raise RuntimeError("报告个别要点处理达到时限，已保存完成章节，可重试继续。")
        state.output_json.setdefault("analysis_budget", {})["timed_out_claim_ids"] = timed_out
        raise AnalysisBudgetExceeded()
