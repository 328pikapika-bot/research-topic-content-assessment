"""Create reviewed, source-keyed presentation supplements for existing cases.

Original cases, research designs, conclusions and citation maps stay unchanged.
Run from the repository with PYTHONPATH=backend.
"""
import asyncio
import json
import re
import unicodedata
from pathlib import Path

from app.core import config  # Load the project's existing model configuration.
from app.services.deepseek_client import DeepSeekClient
from app.services.public_cases import get_case
from app.agents.topic_selection.schemas import TopicSelectionState
from app.agents.topic_selection.literature_review import REVIEW_ROOT, review_key


def normalized(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text))).casefold()


async def refresh(case_id):
    _, detail = get_case(case_id)
    state = TopicSelectionState.model_validate(detail["state"])
    sources = {e.evidence_id: e for e in state.evidence_pool}
    packet = []
    for candidate in state.candidates:
        # Use only already published references; never silently renumber.
        ids = set(candidate.evidence_ids) & set(state.report_plan.citation_map)
        packet.append({"candidate_id": candidate.candidate_id, "title": candidate.title,
            "question": candidate.research_question, "method": candidate.method_route, "reader_design": (candidate.reader_content or {}).get("research_content", {}),
            "sources": [{"evidence_id": eid, "title": sources[eid].title, "content": sources[eid].abstract,
                         "relation": next((l.relation for l in candidate.evidence_links if l.evidence_id == eid), "context")}
                        for eid in ids if eid in sources]})
    client = DeepSeekClient()
    try:
        draft_path = Path('.tmp/feedback-seven-20261119') / f'{case_id}-review-draft.json'
        result = json.loads(draft_path.read_text(encoding='utf-8')) if draft_path.is_file() else await client.generate_json(system_prompt="你是科研文献编辑。严格按所给原文撰写中文综述，不改变候选题设计或证据关系。",
            user_prompt="为每个候选题写一段150至230字的文献依据综述，返回candidates数组，每项{candidate_id,statements:[{text,evidence_ids,basis_quotes:[{evidence_id,quote}]}]}。"
                "每题2至3句，具体说明文献提供了什么发现、数据或方法，它们能为当前题目的哪一研究环节提供参考。"
                "引用每句紧随各自陈述；每句用1至2个最相关来源。basis_quotes必须逐字复制来源中的连续原文，用来核对事实，text用自然中文。"
                "不要复述选题理由，不逐条罗列标题、作者或摘要，不使用泛化背景句，不重复相同结尾。正文禁止出现E-开头的内部ID，每题只能引用该题sources中的来源。"
                "只有context关系时解释方法或数据的可借鉴处，不把拟验证方案写成已成立的结论；不得声称文献未开展某研究，不写新增数值或已有材料未出现的方法。\n"
                + json.dumps(packet, ensure_ascii=False), max_tokens=12000, timeout_seconds=240, max_retries=1)
        draft_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        if isinstance(result, list):
            result = {'candidates': result}
        while 'candidates' not in result and isinstance(result.get('draft'), dict):
            result = result['draft']
        for attempt in range(4):
            errors = []
            for row in result.get('candidates', []):
                item = next((p for p in packet if p['candidate_id'] == row.get('candidate_id')), None)
                allowed_ids = {s['evidence_id'] for s in item['sources']} if item else set()
                for index, statement in enumerate(row.get('statements', [])):
                    if not statement.get('evidence_ids') or not set(statement['evidence_ids']) <= allowed_ids:
                        errors.append({'candidate_id': row['candidate_id'], 'statement': index, 'error': '本句只能引用该候选题自己的sources，不能借用其他候选题来源'})
                    if re.search(r'E-[a-f0-9]{8,}', statement.get('text', '')):
                        errors.append({'candidate_id': row['candidate_id'], 'statement': index, 'error': '正文不可出现内部证据ID，请用自然语言表述，不逐条罗列文献'})
                    for quote in statement.get('basis_quotes', []):
                        if quote.get('evidence_id') not in sources or len(normalized(quote.get('quote'))) < 10 or normalized(quote['quote']) not in normalized(sources[quote['evidence_id']].abstract):
                            errors.append({'candidate_id': row['candidate_id'], 'statement': index, 'quote': quote})
            if not errors:
                break
            for cid in dict.fromkeys(error['candidate_id'] for error in errors):
                item = next(p for p in packet if p['candidate_id'] == cid)
                row = next(r for r in result['candidates'] if r['candidate_id'] == cid)
                repaired = await client.generate_json(system_prompt='你是科研文献编辑，仅返回所要求的JSON对象。',
                    user_prompt='仅为下面这一个候选题重写一段150至230字的文献依据综述。只能引用本题sources中出现的evidence_id。不要使用其他来源，也不要因题目设想而夸大文献发现。正文不能出现候选题编号或证据ID，用“本题”表述研究设计。必须逐字引用连续原文作为basis_quotes，不翻译或拼接quote。返回 {candidate_id,statements:[{text,evidence_ids,basis_quotes:[{evidence_id,quote}]}]}。只要2至3句，每句最多2个来源。\n'
                        + json.dumps({'candidate':item,'previous':row,'errors':[e for e in errors if e['candidate_id']==cid]},ensure_ascii=False),
                    max_tokens=6000,timeout_seconds=240,max_retries=1)
                if 'candidates' in repaired: repaired = repaired['candidates'][0]
                assert repaired.get('candidate_id') == cid and repaired.get('statements')
                result['candidates'] = [repaired if r['candidate_id'] == cid else r for r in result['candidates']]
                draft_path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        for row in result['candidates']:
            for statement in row['statements']:
                statement['text'] = re.sub(r'C[1-9]题', '本题', statement['text'])
        rows = {r["candidate_id"]: r for r in result.get("candidates", [])}
        assert set(rows) == {c.candidate_id for c in state.candidates}, "missing candidate reviews"
        for item in packet:
            row = rows[item["candidate_id"]]
            allowed = {s["evidence_id"] for s in item["sources"]}
            assert 1 <= len(row["statements"]) <= 4
            for statement in row["statements"]:
                assert statement.get("text") and 30 <= len(statement["text"]) <= 260
                assert statement.get("evidence_ids") and set(statement["evidence_ids"]) <= allowed
                quotes = statement.get("basis_quotes") or []
                assert {q["evidence_id"] for q in quotes} >= set(statement["evidence_ids"])
                assert all(len(normalized(q["quote"])) >= 10 and normalized(q["quote"]) in normalized(sources[q["evidence_id"]].abstract) for q in quotes)
        review = await client.generate_json(system_prompt="独立核对科研综述与来源，不根据题名猜测文献事实。",
            user_prompt="仅核查draft.candidates[].statements中的新增综述。candidate内的reader_design是既有设计，仅作相关性背景，不是本次待审文字；不要审查其research_object/core_question/method_route或要求修改既有引用。逐句检查新增综述是否准确来自sources，和对应candidate的研究设计是否相关。"
                "核查文献自身发现必须准确；本题的拟借鉴或拟验证设计是作者提议，不要求来源已经做过本题。context文献可以借鉴数据、方法或已知发现，但必须明确适用边界，不能写成当前假设已被支持；不能仅因来源未做本题就拒绝清楚限定的参考建议。任何新增数值、凭空方法、领域缺失断言或把不同对象混为一谈都应拒绝。"
                "每个候选题返回{candidate_id,accepted:boolean,issues:[具体问题]}，顶层candidates。必须核对全部候选题。\n"
                + json.dumps({"sources_and_candidates": packet, "draft": result}, ensure_ascii=False),
            max_tokens=6000, timeout_seconds=240, max_retries=1)
        accepted = {r["candidate_id"] for r in review.get("candidates", []) if r.get("accepted") is True and not r.get("issues")}
        if accepted != set(rows):
            review_path = draft_path.with_name(draft_path.stem + '-source-review.json')
            review_path.write_text(json.dumps(review,ensure_ascii=False,indent=2),encoding='utf-8')
            raise RuntimeError('Source review requested corrections; original draft retained: ' + json.dumps(review,ensure_ascii=False))
        REVIEW_ROOT.mkdir(parents=True, exist_ok=True)
        for candidate in state.candidates:
            row = rows[candidate.candidate_id]
            target = REVIEW_ROOT / f"{review_key(candidate, state)}.json"
            target.write_text(json.dumps({"case_id": case_id, "candidate_id": candidate.candidate_id,
                "source_review_passed": True, "statements": [{"text": s["text"], "evidence_ids": s["evidence_ids"]} for s in row["statements"]],
                "source_quotes": [s["basis_quotes"] for s in row["statements"]]}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(case_id, "reviewed", len(rows), flush=True)
    finally:
        await client.aclose()


async def main():
    # Keep normal service model capacity available; process cases sequentially.
    for cid in ("topic-urban-heat-v2", "topic-phage-v2", "topic-perovskite-v2"):
        _, detail = get_case(cid)
        state = TopicSelectionState.model_validate(detail['state'])
        if all((REVIEW_ROOT / f'{review_key(c,state)}.json').is_file() for c in state.candidates):
            print(cid, 'already reviewed', len(state.candidates), flush=True)
            continue
        await refresh(cid)


if __name__ == "__main__":
    asyncio.run(main())
