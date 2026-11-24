"""Recheck saved topic tasks and cases without mutating their original snapshots.

Writes source/design-keyed presentation revisions shared by history and exports.
Run with PYTHONPATH=.runtime/python-mongo-compat;backend.
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import json
from pathlib import Path

from app.core.config import MONGO_URI, MONGO_DB, TASK_COLLECTION
from app.services.deepseek_client import DeepSeekClient
from app.services.public_cases import CASE_ROOT, CASE_SNAPSHOT_VERSION
from app.agents.topic_selection.schemas import TopicSelectionState, TopicReportPlan
from app.agents.topic_selection.candidate_presentation import normalize_candidate_report
from app.agents.topic_selection.literature_review import (
    REVISION_ROOT, revision_key, synthesize_reviews, synthesis_packet, synthesis_errors, candidate_response,
)

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / '.tmp' / 'literature-review-20261119'


def canonical_state(raw):
    state = TopicSelectionState.model_validate(raw)
    if state.report_snapshot.result_data_snapshot:
        values = {key: value for key, value in state.report_snapshot.result_data_snapshot.items()
                  if key in TopicSelectionState.model_fields and key not in {'report_plan', 'report_snapshot'}}
        state = TopicSelectionState.model_validate({**state.model_dump(), **values})
    if state.report_snapshot.report_plan_snapshot:
        state.report_plan = TopicReportPlan.model_validate(state.report_snapshot.report_plan_snapshot)
    normalize_candidate_report(state)
    return state


async def refresh(name, raw, semaphore):
    state = canonical_state(raw)
    key = revision_key(state)
    target = REVISION_ROOT / f'{key}.json'
    if target.is_file():
        saved = json.loads(target.read_text(encoding='utf-8'))
        if not synthesis_errors(saved, synthesis_packet(state)) and saved.get('source_review_passed'):
            print(name, 'already checked', flush=True)
            return {'id': name, 'status': 'checked', 'key': key}
    async with semaphore:
        print(name, 'checking', len(state.evidence_pool), 'sources', flush=True)
        client = DeepSeekClient()
        log = WORK / f'{name}-calls.jsonl'
        async def call(purpose, payload):
            request_key = hashlib.sha256(json.dumps([purpose, payload], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            cache = WORK / f'{name}-{request_key}.json'
            if purpose == '撰写单个候选题的具体中文文献依据' and not payload.get('corrections') and log.is_file():
                cid = payload.get('current_candidate', {}).get('candidate_id')
                allowed = {s['evidence_id'] for s in payload.get('sources', [])}
                for line in reversed(log.read_text(encoding='utf-8').splitlines()):
                    previous = json.loads(line)
                    if previous['purpose'] not in {purpose, '根据核查意见修正文献依据'}:
                        continue
                    row = candidate_response(previous['result'], cid)
                    if isinstance(row, dict) and row.get('candidate_id') == cid and row.get('statements'):
                        ids = {eid for s in row['statements'] for eid in s.get('evidence_ids', [])}
                        if ids <= allowed:
                            return row
            if cache.is_file() and not payload.get('corrections'):
                cached = json.loads(cache.read_text(encoding='utf-8'))
                # A previous rejection is not a completed checkpoint. Keep
                # successful drafts, but allow actual repairs on a resumed run.
                if cached.get('accepted') is not False:
                    return cached
            # Resume successful matching/drafting calls after an interrupted
            # migration. Final validation still checks every source and quote.
            if log.is_file() and purpose in {'逐来源判断候选题研究环节的适用性', '撰写单个候选题的具体中文文献依据'}:
                for line in reversed(log.read_text(encoding='utf-8').splitlines()):
                    previous = json.loads(line)
                    if previous['purpose'] != purpose:
                        continue
                    value = previous['result']
                    if 'source_matches' in value and {r['evidence_id'] for r in value['source_matches']} == {s['evidence_id'] for s in payload.get('sources', [])}:
                        return value
                    cid = payload.get('candidate', {}).get('candidate_id')
                    if not cid:
                        cid = payload.get('current_candidate', {}).get('candidate_id')
                    row = candidate_response(value, cid)
                    allowed = {s['evidence_id'] for s in payload.get('sources', [])}
                    row_ids = {eid for s in row.get('statements', []) for eid in s.get('evidence_ids', [])} if isinstance(row, dict) else set()
                    if cid and isinstance(row, dict) and row.get('candidate_id') == cid and not payload.get('corrections') and row_ids <= allowed:
                        return row
            budget = 5000 if '逐来源' in purpose else 4000 if '单个候选题' in purpose or '修订报告中' in purpose else 2500 if '核对' in purpose or '争议' in purpose else 12000
            for transport_attempt in range(3):
                try:
                    result = await client.generate_json(
                        system_prompt='你是科研文献编辑，严格依据提供的原文输出JSON。',
                        user_prompt=json.dumps({'purpose': purpose, **payload}, ensure_ascii=False),
                        max_tokens=budget, timeout_seconds=300, max_retries=1)
                    break
                except Exception as exc:
                    if transport_attempt == 2 or not any(code in str(exc) for code in ('503', '502', '504')):
                        raise
                    await asyncio.sleep(2)
            with log.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'purpose': purpose, 'result': result}, ensure_ascii=False) + '\n')
            cache.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
            return result
        try:
            revision = await synthesize_reviews(state, call)
            revision['key'] = key
            revision['task_or_case'] = name
            REVISION_ROOT.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix('.tmp')
            temp.write_text(json.dumps(revision, ensure_ascii=False, indent=2), encoding='utf-8')
            temp.replace(target)
            print(name, 'checked', {r['candidate_id']: len({eid for s in r['statements'] for eid in s['evidence_ids']}) for r in revision['candidates']},
                  'report edits', len(revision.get('report_revisions', [])), flush=True)
            return {'id': name, 'status': 'checked', 'key': key}
        except Exception as exc:
            (WORK / f'{name}-error.txt').write_text(str(exc), encoding='utf-8')
            print(name, 'FAILED', str(exc)[:350], flush=True)
            return {'id': name, 'status': 'failed', 'error': str(exc)}
        finally:
            await client.aclose()


async def main():
    from pymongo import MongoClient
    parser = argparse.ArgumentParser()
    parser.add_argument('--all', action='store_true')
    parser.add_argument('--only', nargs='*')
    parser.add_argument('--concurrency', type=int, default=2)
    args = parser.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    jobs = []
    with MongoClient(MONGO_URI) as client:
        rows = list(client[MONGO_DB][TASK_COLLECTION].find({'task_type': '智能选题', 'status': 'completed'}))
    rows.sort(key=lambda r: r.get('task_id') != 'run_48159b046890')
    for row in rows:
        name = row['task_id']
        if args.only and name not in args.only:
            continue
        if not args.all and not args.only and name != 'run_48159b046890':
            continue
        backup = WORK / f'{name}-original-state.json'
        if not backup.exists():
            backup.write_text(json.dumps(row['state'], ensure_ascii=False), encoding='utf-8')
        jobs.append((name, row['state']))
    for name in ('topic-urban-heat-v2', 'topic-phage-v2', 'topic-perovskite-v2'):
        if args.only and name not in args.only:
            continue
        with gzip.open(CASE_ROOT / 'snapshots' / CASE_SNAPSHOT_VERSION / f'{name}.json.gz', 'rt', encoding='utf-8') as stream:
            raw = json.load(stream)['detail']['state']
        jobs.append((name, raw))
    semaphore = asyncio.Semaphore(max(1, min(4, args.concurrency)))
    results = await asyncio.gather(*(refresh(name, raw, semaphore) for name, raw in jobs))
    (WORK / 'refresh-results.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    if any(row['status'] != 'checked' for row in results):
        raise SystemExit(1)


if __name__ == '__main__':
    asyncio.run(main())
