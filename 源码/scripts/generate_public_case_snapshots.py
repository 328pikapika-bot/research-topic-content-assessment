from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import re
import sys
import time
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("CONTENT_ASSESSMENT_LLM_MAX_RETRIES", "1")

from app.agents.content_assessment.schemas import ContentAssessmentState
from app.agents.topic_selection.schemas import TopicSelectionState
from app.services.content_assessment_service import ContentAssessmentService
from app.services.public_cases import CASE_IDS, CASE_ROOT, CASE_SNAPSHOT_VERSION, _complete_case
from app.services.topic_selection_service import TopicSelectionService

CATALOG = ROOT / "frontend" / "web" / "src" / "services" / "homepageCases.json"
STAGING = ROOT / ".tmp" / "public_case_snapshots" / CASE_SNAPSHOT_VERSION
CHECKPOINTS = STAGING / ".checkpoints"
DESTINATION = CASE_ROOT / "snapshots" / CASE_SNAPSHOT_VERSION
MAX_RECOVERIES = 3
GENERATOR_REVISION = 5
GENERIC_EVALUATION_OPENING = re.compile(r"^(?:本|该)(?:材料|项目|研究|论文|方案)")
FALLBACK_CANDIDATE_PROSE = (
    "相较代表文献，拟把", "以可复现实验区分增益来源", "围绕现有基线的误差来源和方法瓶颈",
    "围绕样本覆盖、标签质量或基准缺口", "围绕用户指定场景检验方法迁移",
    "围绕不确定性、失败案例、偏差或合规约束", "围绕资源、周期和部署条件验证原型",
    "在现有数据和资源条件下，如何针对",
)


def _json_default(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"Unsupported snapshot value: {type(value).__name__}")


def _as_dict(value: Any) -> dict[str, Any]:
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else dict(value)


def load_catalog() -> dict[str, dict[str, Any]]:
    cases = json.loads(CATALOG.read_text(encoding="utf-8"))
    result = {item["id"]: item for item in cases}
    if set(result) != set(CASE_IDS):
        raise RuntimeError("Homepage case IDs differ from the public case registry.")
    return result


def case_content_quality_issues(case_id: str, state: dict[str, Any]) -> list[str]:
    """Keep public examples grounded in successful reader-facing generation."""
    issues: list[str] = []
    if case_id.startswith("topic-"):
        calls = {item.get("stage_key"): item for item in state.get("model_calls", [])
                 if isinstance(item, dict)}
        for stage in ("landscape_trend", "candidate_generation"):
            if calls.get(stage, {}).get("status") != "completed":
                issues.append(f"{stage}没有获得模型生成结果")

        analysis = state.get("stage_artifacts", {}).get("landscape_trend", {}).get("analysis", {})
        for key, label in (("method_evolution_summary", "方法演进"), ("future_research_summary", "后续研究方向")):
            summary = analysis.get(key) or {}
            if len(str(summary.get("text") or "").strip()) < 80 or not summary.get("evidence_ids"):
                issues.append(f"{label}缺少有证据支撑的完整分析")

        candidates = state.get("candidates", [])
        if len(candidates) != 5:
            issues.append("候选选题未完整生成五项")
        reasons = []
        for candidate in candidates:
            reader = candidate.get("reader_content") or {}
            reason = str((reader.get("reason") or {}).get("text") or "").strip()
            content = reader.get("research_content") or {}
            values = {
                "选题理由": (reason, 60),
                "研究对象": (str((content.get("research_object") or {}).get("text") or "").strip(), 30),
                "核心问题": (str((content.get("core_question") or {}).get("text") or "").strip(), 35),
                "方法路线": (str((content.get("method_route") or {}).get("text") or "").strip(), 50),
            }
            reasons.append(re.sub(r"\s+", "", reason))
            for label, (value, minimum) in values.items():
                if len(value) < minimum or any(phrase in value for phrase in FALLBACK_CANDIDATE_PROSE):
                    issues.append(f"{candidate.get('candidate_id', '候选题')}的{label}仍是模板兜底或信息不足")
            title = str(candidate.get("display_title") or candidate.get("title") or "")
            if re.search(r"(?:与|和|及)的(?:方法改进|数据与验证|跨场景应用|可靠性治理|工程转化)", title):
                issues.append(f"{candidate.get('candidate_id', '候选题')}标题存在拼接异常")
        if len(set(reasons)) < min(3, len(candidates)):
            issues.append("候选选题理由重复，缺少方向差异")
    else:
        output = state.get("output_json", {})
        evaluations = output.get("reader_point_evaluations", {})
        drafts = output.get("scholarly_drafts", {})
        for claim_id in set(evaluations) | set(drafts):
            rows = evaluations.get(claim_id) or drafts.get(claim_id, {}).get("judgement", [])
            dimensions = {}
            for row in rows:
                key = row.get("dimension")
                if key in {"innovation", "frontier", "advancedness"}:
                    dimensions.setdefault(key, str(row.get("text") or "").strip())
            if len(dimensions) < 3:
                continue
            mechanical = [text for text in dimensions.values() if GENERIC_EVALUATION_OPENING.search(text)]
            if len(mechanical) > 1:
                issues.append(f"{claim_id}的三维评价重复使用材料式开头")
            texts = list(dimensions.values())
            for left in range(len(texts)):
                for right in range(left + 1, len(texts)):
                    normalize = lambda value: re.sub(r"[\s，。；：、\[\]0-9]", "", value)
                    if SequenceMatcher(None, normalize(texts[left]), normalize(texts[right]), autojunk=False).ratio() > .9:
                        issues.append(f"{claim_id}的评价维度内容近似重复")
                        break
                if issues and issues[-1].startswith(f"{claim_id}的评价维度内容近似重复"):
                    break
    return list(dict.fromkeys(issues))


def resume_report_for_prose_issues(state: Any, issues: list[str]) -> bool:
    """Regenerate only rejected evaluation prose from a completed checkpoint."""
    pattern = re.compile(r"^(?P<claim>[^的]+)的三维评价重复使用材料式开头$")
    claim_ids = [match.group("claim") for issue in issues if (match := pattern.match(issue))]
    if not claim_ids or len(claim_ids) != len(issues):
        return False
    dimensions = {"innovation", "frontier", "advancedness"}
    evaluations = state.output_json.setdefault("reader_point_evaluations", {})
    completion = state.output_json.setdefault("reader_evaluation_completion", {})
    for claim_id in claim_ids:
        evaluations[claim_id] = [row for row in evaluations.get(claim_id, [])
                                 if row.get("dimension") not in dimensions]
        completion[claim_id] = {"status": "pending", "completed_dimensions": [], "feedback": []}
    state.output_json["public_case_judgements_to_regenerate"] = list(dict.fromkeys(claim_ids))
    state.report_snapshot = None
    state.output_markdown = ""
    state.current_stage = "report"
    state.resume_from_stage = "report"
    state.confirmation.needed = False
    state.confirmation.reason = ""
    state.confirmation.prompt = ""
    return True


def apply_report_prose_repair(state: Any) -> None:
    """Keep a rejected judgement pending across report-stage retries."""
    claim_ids = state.output_json.get("public_case_judgements_to_regenerate", [])
    if not claim_ids:
        return
    dimensions = {"innovation", "frontier", "advancedness"}
    drafts = state.output_json.setdefault("scholarly_drafts", {})
    unit_completion = state.output_json.setdefault("scholarly_unit_completion", {})
    reviews = state.output_json.setdefault("scholarly_source_reviews", {})
    evaluations = state.output_json.setdefault("reader_point_evaluations", {})
    completion = state.output_json.setdefault("reader_evaluation_completion", {})
    for claim_id in claim_ids:
        evaluations[claim_id] = [row for row in evaluations.get(claim_id, [])
                                 if row.get("dimension") not in dimensions]
        completion[claim_id] = {"status": "pending", "completed_dimensions": [], "feedback": []}
        drafts.setdefault(claim_id, {}).pop("judgement", None)
        unit_completion.setdefault(claim_id, {})["judgement"] = {"status": "pending"}
        reviews.pop(claim_id, None)


def read_staged(case_id: str) -> dict[str, Any] | None:
    path = STAGING / f"{case_id}.json.gz"
    if not path.is_file():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            payload = json.load(stream)
        detail = payload.get("detail") or {}
        state = detail.get("state") or {}
        if (payload.get("case_id") == case_id and payload.get("version") == CASE_SNAPSHOT_VERSION
                and _complete_case(case_id, detail) and not case_content_quality_issues(case_id, state)):
            return payload
    except (OSError, EOFError, json.JSONDecodeError, TypeError, ValueError):
        pass
    return None


def write_staged(case_id: str, payload: dict[str, Any]) -> None:
    STAGING.mkdir(parents=True, exist_ok=True)
    target = STAGING / f"{case_id}.json.gz"
    temporary = target.with_suffix(".tmp")
    with gzip.open(temporary, "wt", encoding="utf-8", compresslevel=9) as stream:
        json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"), default=_json_default)
    temporary.replace(target)


def checkpoint_path(case_id: str) -> Path:
    return CHECKPOINTS / f"{case_id}.json.gz"


def write_checkpoint(case_id: str, case: dict[str, Any], state: Any, recovery_attempts: int) -> None:
    CHECKPOINTS.mkdir(parents=True, exist_ok=True)
    target = checkpoint_path(case_id)
    temporary = target.with_suffix(".tmp")
    payload = {
        "case_id": case_id,
        "version": CASE_SNAPSHOT_VERSION,
        "agent": case["agent"],
        "generator_revision": GENERATOR_REVISION,
        "recovery_attempts": recovery_attempts,
        "state": _as_dict(state),
    }
    with gzip.open(temporary, "wt", encoding="utf-8", compresslevel=6) as stream:
        json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"), default=_json_default)
    temporary.replace(target)


def read_checkpoint(case_id: str, case: dict[str, Any]) -> tuple[Any, int] | None:
    path = checkpoint_path(case_id)
    if not path.is_file():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            payload = json.load(stream)
        if (payload.get("case_id") != case_id or payload.get("version") != CASE_SNAPSHOT_VERSION
                or payload.get("agent") != case["agent"]):
            return None
        model = ContentAssessmentState if case["agent"] == "assessment" else TopicSelectionState
        attempts = max(0, int(payload.get("recovery_attempts", 0)))
        state = model.model_validate(payload["state"])
        if payload.get("generator_revision") != GENERATOR_REVISION:
            attempts = 0
            if case["agent"] == "topic" and not state.resume_from_stage and state.current_stage not in {"completed", "failed"}:
                state.resume_from_stage = state.current_stage
        return state, attempts
    except (OSError, EOFError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def progress(case_id: str, case: dict[str, Any], recovery_state: list[int]):
    last_saved = 0.0
    last_status = None

    async def on_update(state: Any) -> None:
        nonlocal last_saved, last_status
        trace = next((item for item in state.stage_trace if item.stage_key == state.current_stage), None)
        status = trace.status if trace else "running"
        identity = (state.current_stage, status)
        now = time.monotonic()
        if identity != last_status or now - last_saved >= 15 or status != "running":
            name = trace.stage_name if trace else state.current_stage
            print(f"[{case_id}] {name}: {status}", flush=True)
            write_checkpoint(case_id, case, state, recovery_state[0])
            last_status = identity
            last_saved = now
    return on_update


async def generate(case_id: str, case: dict[str, Any]) -> dict[str, Any]:
    checkpoint = read_checkpoint(case_id, case)
    recovery_attempts = checkpoint[1] if checkpoint else 0
    if checkpoint and case["agent"] == "assessment":
        apply_report_prose_repair(checkpoint[0])
    if checkpoint and checkpoint[0].current_stage == "completed":
        issues = case_content_quality_issues(case_id, _as_dict(checkpoint[0]))
        if issues:
            state = checkpoint[0]
            if case["agent"] == "assessment" and resume_report_for_prose_issues(state, issues):
                print(f"[{case_id}] completed workflow fails prose quality; regenerating rejected report judgements", flush=True)
                checkpoint = (state, checkpoint[1])
            else:
                print(f"[{case_id}] completed checkpoint fails prose quality; rebuilding the case", flush=True)
                checkpoint = None
                recovery_attempts = 0
    recovery_state = [recovery_attempts]
    if checkpoint:
        state = checkpoint[0]
        print(f"[{case_id}] resuming saved stage {state.resume_from_stage or state.current_stage}", flush=True)
    callback = progress(case_id, case, recovery_state)
    if case["agent"] == "assessment":
        service = ContentAssessmentService()
        if checkpoint:
            state = checkpoint[0]
        else:
            state = service.create_initial_state(case["input"], scenario_id=case.get("scenarioId", ""))
        while True:
            try:
                state = await service.run(state, on_stage_update=callback)
                if state.current_stage != "failed" or not state.resume_from_stage:
                    break
                raise RuntimeError("评估流程返回失败状态，缺少可恢复阶段")
            except Exception as exc:
                if recovery_attempts >= MAX_RECOVERIES:
                    write_checkpoint(case_id, case, state, recovery_attempts)
                    raise
                recovery_attempts += 1
                recovery_state[0] = recovery_attempts
                write_checkpoint(case_id, case, state, recovery_attempts)
                if not state.resume_from_stage:
                    raise
                state.current_stage = state.resume_from_stage
                write_checkpoint(case_id, case, state, recovery_attempts)
                print(f"[{case_id}] resuming {state.resume_from_stage} after {type(exc).__name__}", flush=True)
                state.confirmation.needed = False
                state.output_json.pop("generation_recovery", None)
                state.output_json.pop("pause_reason", None)
                await asyncio.sleep(min(2 * recovery_attempts, 5))
        status = "completed" if state.current_stage == "completed" else state.current_stage
        title = state.assessment_profile.title or case["title"]
        output = state.output_markdown
        created_at = state.report_snapshot.generated_at if state.report_snapshot else datetime.now().astimezone().isoformat()
    else:
        service = TopicSelectionService()
        if not checkpoint:
            state = service.create_initial_state(case["input"], candidate_count=5, output_preference="balanced", analysis_mode="deep")
        state.analysis_policy.max_stage_timeout_seconds = 180
        from app.agents.topic_selection.recovery import GenerationRecoveryRequired
        while True:
            try:
                state = await service.run(state, on_stage_update=callback)
                break
            except GenerationRecoveryRequired as exc:
                recovery_attempts += 1
                recovery_state[0] = recovery_attempts
                write_checkpoint(case_id, case, state, recovery_attempts)
                if recovery_attempts > MAX_RECOVERIES:
                    raise
                print(f"[{case_id}] resuming {state.resume_from_stage or exc.stage} after {exc.reason}", flush=True)
                await asyncio.sleep(min(2 * recovery_attempts, 5))
        status = "completed" if state.current_stage == "completed" else state.current_stage
        title = state.report_plan.report_title or state.input_profile.title or case["title"]
        output = state.output_markdown
        created_at = state.report_snapshot.created_at or datetime.now().astimezone().isoformat()

    state_data = _as_dict(state)
    task_id = f"public-case:{case_id}"
    detail = {
        "id": task_id,
        "task_id": task_id,
        "title": title,
        "task_type": "创新性评估" if case["agent"] == "assessment" else "智能选题",
        "status": status,
        "current_stage": state.current_stage,
        "completed_steps": sum(item.get("status") == "completed" for item in state_data.get("stage_trace", [])),
        "total_steps": len(state_data.get("stage_trace", [])),
        "needs_confirmation": False,
        "confirmation_status": "not_required",
        "needs_clarification": False,
        "clarification_status": "not_required",
        "summary": state_data.get("report_plan", {}).get("executive_summary", "") if case["agent"] == "topic" else state_data.get("output_json", {}).get("summary", ""),
        "created_at": created_at,
        "updated_at": created_at,
        "completed_at": created_at,
        "duration_seconds": sum(float(item.get("duration_seconds") or 0) for item in state_data.get("stage_trace", [])),
        "user_scope": "",
        "user_name": "公共案例",
        "raw_user_input": case["input"],
        "state": state_data,
        "output_markdown": output,
        "output_json": state_data.get("output_json", {}),
        "stage_trace": state_data.get("stage_trace", []),
        "error_message": None,
    }
    quality_issues = case_content_quality_issues(case_id, state_data)
    if not quality_issues:
        state.output_json.pop("public_case_judgements_to_regenerate", None)
        state_data = _as_dict(state)
    if not _complete_case(case_id, detail) or quality_issues:
        write_checkpoint(case_id, case, state, recovery_attempts)
        reason = "; ".join(quality_issues) if quality_issues else "incomplete report or evidence checks"
        raise RuntimeError(f"{case_id} did not pass case validation (stage={state.current_stage}): {reason}")
    checkpoint_file = checkpoint_path(case_id)
    if checkpoint_file.exists():
        checkpoint_file.unlink()
    return {
        "case_id": case_id,
        "version": CASE_SNAPSHOT_VERSION,
        "agent": case["agent"],
        "generated_at": datetime.now().astimezone().isoformat(),
        "detail": detail,
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description="Generate fixed public homepage case snapshots.")
    parser.add_argument("--case-id", choices=CASE_IDS, help="Generate or resume one case into staging only.")
    args = parser.parse_args()
    catalog = load_catalog()
    STAGING.mkdir(parents=True, exist_ok=True)
    selected = [args.case_id] if args.case_id else list(CASE_IDS)
    for case_id in selected:
        if read_staged(case_id):
            print(f"[{case_id}] staging snapshot already complete; reusing it", flush=True)
            continue
        print(f"[{case_id}] starting real {catalog[case_id]['agent']} workflow", flush=True)
        try:
            payload = await generate(case_id, catalog[case_id])
            write_staged(case_id, payload)
            print(f"[{case_id}] complete; staged snapshot saved", flush=True)
        except Exception as exc:
            print(f"[{case_id}] incomplete; saved checkpoint retained ({type(exc).__name__})", flush=True)
            if args.case_id:
                raise

    if args.case_id:
        return
    snapshots = {case_id: read_staged(case_id) for case_id in CASE_IDS}
    if not all(snapshots.values()):
        missing = [case_id for case_id, payload in snapshots.items() if payload is None]
        raise RuntimeError(f"No cases were published; incomplete snapshots: {', '.join(missing)}")

    DESTINATION.mkdir(parents=True, exist_ok=True)
    for case_id, payload in snapshots.items():
        target = DESTINATION / f"{case_id}.json.gz"
        temporary = target.with_suffix(".tmp")
        with gzip.open(temporary, "wt", encoding="utf-8", compresslevel=9) as stream:
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"), default=_json_default)
        temporary.replace(target)
    manifest = {
        "version": CASE_SNAPSHOT_VERSION,
        "published": True,
        "case_ids": list(CASE_IDS),
        "generated_at": datetime.now().astimezone().isoformat(),
    }
    temporary_manifest = CASE_ROOT / "manifest.json.tmp"
    temporary_manifest.parent.mkdir(parents=True, exist_ok=True)
    temporary_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary_manifest.replace(CASE_ROOT / "manifest.json")
    print(f"Published {len(CASE_IDS)} verified public case snapshots as {CASE_SNAPSHOT_VERSION}.", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
