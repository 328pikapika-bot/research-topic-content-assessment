"""Candidate-specific, source-checked Chinese literature synthesis.

Generation is explicit and auditable; viewing a saved task never calls a model.
Saved revisions are keyed to the complete source pool and research designs.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path

from .presentation import candidate_reader_prose, candidate_reader_report_fields

VERSION = "candidate-literature-v2"
GENERIC = re.compile(
    r"所列文献提供相关研究背景|相关文献为.{0,20}提供.{0,10}(?:支撑|背景)"
    r"|用于界定.{0,12}研究背景|不据此|尚未证明|尚不证明|仍需.{0,12}核对"
    r"|具体适用条件|免责声明|摘要记载|Elsevier B\.|All rights reserved", re.I)
REVIEW_ROOT = Path(__file__).resolve().parents[2] / "public_cases" / "reader_reviews" / "v1"
REVISION_ROOT = REVIEW_ROOT.parent / "v2"

RULES = (
    "比较整个sources文献池，为各候选题分别选择实际相关的发现、方法或数据，撰写自然中文文献依据综述。"
    "每题通常2至4句，按具体研究环节组织，先交代来源中的实际内容，再说明本题拟借鉴的具体环节。"
    "英文来源必须提炼为中文，不抄英文摘要，不罗列题名，不输出版权、内部编号或免责声明。"
    "禁止使用用于界定研究背景、不据此推定、尚未证明、具体适用条件仍需核对等套话。"
    "跨对象的方法借鉴要直接说清原文研究对象及所用方法，例如另一反应中的因素设计可供本题设置对照；"
    "不能把另一种材料、疾病或反应的结果说成本题对象的结果。不要编造数值、实验方法、领域空白。"
    "不能仅因研究对象不同就排除所有方法文献；实验设计、因素控制、表征、循环回收、工艺评价等可迁移方法，"
    "只要适合本题具体环节，应准确说明原对象与拟借鉴环节并纳入相应候选题。"
    "各题必须有不同的具体依据。相关来源可以复用，但每次应解释不同研究环节，不能复制同一段。"
    "不要平均分配、轮流编号或为覆盖率乱引。对所有可读来源给出用途判断：与候选题相关的应充分使用，"
    "不相关或信息不足的放入excluded_sources并说明具体原因。每条来源必须恰好归入实际使用或排除。"
    "每句evidence_ids与basis_quotes必须对应，quote逐字复制sources.content中的连续实质原文，至少12字符，"
    "不能以题名或版权当依据。每题必须有文献；确实无法匹配时返回gaps，说明应补检索的对象和关键词，不能编造综述。"
    "保留候选题研究设计。每句source_finding只写原文事实，candidate_use以本题拟开头说明拟议用途，text为二者连接。"
    "返回JSON {candidates:[{candidate_id,statements:[{source_finding,candidate_use,text,evidence_ids,"
    "basis_quotes:[{evidence_id,quote}]}]}],excluded_sources:[{evidence_id,reason}],gaps:[],"
    "report_revisions:[{path,text,evidence_ids,basis_quotes:[{evidence_id,quote}]}]}。"
    "同时检查report_passages：凡引用了排除来源、事实与原文不符、混入与用户研究范围无关的临床/其他领域内容，"
    "须在report_revisions给出该path的完整中文替换段落。保留相关分析，用已用于候选题的文献重新组织；"
    "每条替换也需原文quote。替换内容必须重新撰写，不能原样复制问题段落。不要只去编号却保留无依据断言，不要改正确的段落。"
)


def normalized(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text))).casefold()


def substantive_quote(text):
    # An exact abstract may end with publisher metadata; that does not
    # invalidate its research findings. A publisher line alone is not evidence.
    core = re.sub(r"^[?©\s]*20\d{2}\s+Elsevier\s+(?:B\.(?:V\.?)?|Ltd\.?)\s*", "", str(text), flags=re.I)
    core = re.sub(r"(?:\([cC]\)|©)\s*20\d{2}\s+(?:Elsevier|The Authors|Institution of Chemical Engineers).*$", "", core)
    core = re.sub(r"Elsevier\s+B\.(?:V\.?)?|All rights reserved\.?", "", core, flags=re.I)
    return len(normalized(core)) >= 12


def source_content(record):
    text = (record.abstract or record.excerpt or "").strip()
    text = re.sub(r"^[?©\s]*20\d{2}\s+Elsevier\s+B\.V\.?\s*", "", text, flags=re.I)
    text = re.sub(r"(?:©|Copyright).*?All rights reserved\.?", "", text, flags=re.I)
    return text.strip()


def synthesis_packet(state):
    return {
        "question": state.input_profile.research_question or state.raw_user_input,
        "candidates": [{"candidate_id": c.candidate_id, "title": c.title,
            "research_object": c.research_object, "question": c.research_question,
            "method": c.method_route, "research_content": (c.reader_content or {}).get("research_content", {})}
            for c in state.candidates],
        "sources": [{"evidence_id": e.evidence_id, "title": e.title, "content": source_content(e)}
            for e in state.evidence_pool if len(source_content(e)) >= 30],
        "report_passages": report_passages(state),
    }


def report_passages(state):
    numbers = {number: eid for eid, number in state.report_plan.citation_map.items()}
    rows = []
    def walk(value, path):
        if isinstance(value, str):
            ids = list(dict.fromkeys(numbers[int(n)] for n in re.findall(r"\[(\d+)\]", value) if int(n) in numbers))
            if ids:
                rows.append({"path": path, "text": value, "evidence_ids": ids})
        elif isinstance(value, list):
            for i, item in enumerate(value):
                walk(item, [*path, i])
        elif isinstance(value, dict):
            if value.get("kind") in {"reference_list", "candidate_detail"} or value.get("key") == "references":
                return
            for key, item in value.items():
                if key not in {"content", "url", "doi"} and not key.endswith(("_ids", "_id")):
                    walk(item, [*path, key])
    for name in ("sections", "table_specs"):
        walk(getattr(state.report_plan, name), [name])
    return rows


def revision_key(state):
    packet = synthesis_packet(state)
    packet.pop("report_passages")
    packet["candidates"].sort(key=lambda c: c["candidate_id"])
    return hashlib.sha256(json.dumps([VERSION, packet], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def review_key(candidate, state):
    ids = set(candidate.evidence_ids) | {link.evidence_id for link in candidate.evidence_links}
    packet = {"candidate": [candidate.candidate_id, candidate.title, candidate.research_question, candidate.method_route],
              "reader_design": (candidate.reader_content or {}).get("research_content", {}),
              "sources": [(e.evidence_id, e.title, e.abstract) for e in state.evidence_pool if e.evidence_id in ids]}
    return hashlib.sha256(json.dumps(packet, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def synthesis_errors(result, packet):
    if not isinstance(result, dict):
        return ["返回值必须是JSON对象"]
    sources = {e["evidence_id"]: e["content"] for e in packet["sources"]}
    expected = {c["candidate_id"] for c in packet["candidates"]}
    rows = result.get("candidates", [])
    if not isinstance(rows, list):
        return ["缺少candidates数组"]
    errors, used, texts = [], set(), {}
    ids = [r.get("candidate_id") for r in rows if isinstance(r, dict)]
    if len(ids) != len(expected) or set(ids) != expected:
        errors.append("必须逐一返回全部候选题，编号不能重复")
    for row in rows:
        if not isinstance(row, dict):
            errors.append("候选综述必须为对象")
            continue
        cid = row.get("candidate_id")
        statements = row.get("statements") or []
        if not statements:
            errors.append(f"{cid}缺少具体文献依据，请补匹配来源")
        for statement in statements:
            if not isinstance(statement, dict):
                errors.append(f"{cid}综述语句必须为对象")
                continue
            text = statement.get("text", "")
            refs = statement.get("evidence_ids") or []
            if (len(re.findall(r"[\u4e00-\u9fff]", text)) < 15 or GENERIC.search(text)
                    or re.search(r"E-[A-Za-z0-9_-]+|\[\d+\]", text)):
                errors.append(f"{cid}需用中文写实质综述，去除套话、英文摘录或手写编号")
            if normalized(text) in texts and texts[normalized(text)] != cid:
                errors.append(f"{cid}与其他题重复同一句综述，须解释自身研究环节")
            texts[normalized(text)] = cid
            if not refs or not set(refs) <= sources.keys():
                errors.append(f"{cid}引用缺失或不在来源池")
            quotes = {q.get("evidence_id"): q.get("quote", "") for q in statement.get("basis_quotes", [])}
            for eid in refs:
                quote = quotes.get(eid, "")
                if (not substantive_quote(quote) or normalized(quote) not in normalized(sources.get(eid, ""))):
                    errors.append(f"{cid}/{eid}需要连续实质原文支持，不得使用版权或拼接原文")
            used.update(refs)
    excluded = result.get("excluded_sources") or []
    excluded_ids = [r.get("evidence_id") for r in excluded if isinstance(r, dict)]
    if (len(excluded_ids) != len(set(excluded_ids)) or set(excluded_ids) & used
            or used | set(excluded_ids) != sources.keys()):
        errors.append("全部来源需逐一检查，分别列入实际使用或排除，不能遗漏或重复归类")
    if any(len(str(r.get("reason", ""))) < 8 for r in excluded if isinstance(r, dict)):
        errors.append("排除来源需说明具体不匹配原因")
    if result.get("gaps"):
        errors.append("存在待补检索的文献缺口，不能发布为完整综述")
    passages = {tuple(p["path"]): p for p in packet.get("report_passages", [])}
    edits = result.get("report_revisions") or []
    revised = set()
    for edit in edits:
        if not isinstance(edit, dict):
            errors.append("报告修订必须为对象")
            continue
        path = tuple(edit.get("path", []))
        refs = edit.get("evidence_ids") or []
        if path not in passages or path in revised or not refs or not set(refs) <= used:
            errors.append(f"报告修订{list(path)}：位置必须来自report_passages且仅修订一次；所用来源{refs}必须实际进入候选题综述，不能继续引用已排除来源")
        revised.add(path)
        # A bibliography cell contains markers only. Its source identity and
        # quotes still need validation, but it is not an analytical paragraph.
        citation_cell = path and path[-1] in {"参考文献", "文献引用", "引用文献"} and path[0] == "table_specs"
        if GENERIC.search(edit.get("text", "")) or (not citation_cell and len(re.findall(r"[\u4e00-\u9fff]", edit.get("text", ""))) < 15):
            errors.append("报告修订需为具体中文分析，不含套话")
        quotes = {q.get("evidence_id"): q.get("quote", "") for q in edit.get("basis_quotes", [])}
        for eid in refs:
            quote = quotes.get(eid, "")
            if len(normalized(quote)) < 12 or normalized(quote) not in normalized(sources.get(eid, "")):
                errors.append(f"报告修订{list(path)}/{eid}缺少连续实质原文依据，逐字复制sources.content中的连续原文")
    for path, passage in passages.items():
        if set(passage["evidence_ids"]) - used and path not in revised:
            errors.append(f"报告段落{list(path)}引用了未匹配候选题的来源{sorted(set(passage['evidence_ids']) - used)}，需结合候选题实际所用来源完整重写，不能保留无关事实")
    return errors


def candidate_response(value, cid):
    if not isinstance(value, dict):
        return value
    if value.get('candidate_id') == cid:
        return value
    rows = value.get('candidates', [])
    if isinstance(rows, list):
        return next((r for r in rows if isinstance(r, dict) and r.get('candidate_id') == cid), value)
    return value


def clean_synthesis_row(row):
    """Internal IDs sometimes leak from headings; identity stays in evidence_ids."""
    for statement in row.get('statements', []):
        if statement.get('source_finding') and statement.get('candidate_use'):
            finding = str(statement['source_finding']).strip().rstrip('。')
            use = str(statement['candidate_use']).strip().rstrip('。')
            statement['text'] = finding + '。' + use + '。'
        statement['text'] = re.sub(r"(?:文献)?\[?E-[A-Za-z0-9_-]+\]?\s*", "", statement.get('text', ''))
    return row


def restore_quote_anchors(row, sources):
    """Use the actual full source passage when a model translates its quote.

    This never alters a finding or makes it pass factual review. It supplies
    the reviewer with the exact original passage instead of a fabricated quote.
    """
    originals = {s['evidence_id']: s['content'] for s in sources}
    for statement in row.get('statements', [row]):
        # Recover a mistyped internal ID only when its supplied verbatim quote
        # uniquely identifies an actual source. Unknown claims still fail.
        aliases = {}
        for quote in statement.get('basis_quotes', []):
            eid, value = quote.get('evidence_id'), normalized(quote.get('quote', ''))
            if eid not in originals and len(value) >= 20:
                matches = [key for key, content in originals.items() if value in normalized(content)]
                if len(matches) == 1:
                    aliases[eid] = matches[0]
        if aliases:
            statement['evidence_ids'] = list(dict.fromkeys(aliases.get(eid, eid) for eid in statement.get('evidence_ids', [])))
            for quote in statement.get('basis_quotes', []):
                quote['evidence_id'] = aliases.get(quote.get('evidence_id'), quote.get('evidence_id'))
        quotes = {q.get('evidence_id'): q.get('quote', '') for q in statement.get('basis_quotes', [])}
        statement['basis_quotes'] = [{'evidence_id': eid, 'quote':
            quotes[eid] if len(normalized(quotes.get(eid, ''))) >= 12 and normalized(quotes[eid]) in normalized(originals.get(eid, ''))
            else originals.get(eid, '')} for eid in statement.get('evidence_ids', [])]
    return row


def clean_report_edit(edit, sources):
    if not isinstance(edit, dict):
        return edit
    path = edit.get('path', [])
    citation_cell = path and path[0] == 'table_specs' and path[-1] in {'参考文献', '文献引用', '引用文献'}
    edit['text'] = '' if citation_cell else re.sub(r"(?:文献)?\[?E-[A-Za-z0-9_-]+\]?\s*", "", edit.get('text', ''))
    return restore_quote_anchors(edit, sources)


async def checked_candidate(candidate, sources, matching, question, call):
    row = None
    errors = []
    cid = candidate['candidate_id']
    for attempt in range(3):
        value = await call("撰写单个候选题的具体中文文献依据", {
            "rules": "只为current_candidate写文献依据，不改变研究设计。中文写清来源实际研究对象、发现/方法及本题拟借鉴的具体环节。"
                "跨对象借鉴明确原对象，不转移其数值或结论。来源仅说筛选因素时，不能称原文进行了正交试验。"
                "本题计划使用的方法与原文实际使用的方法分清，不把推测写成事实。"
                "不罗列题名、不复制英文摘要、不写免责声明或内部ID，不使用用于界定研究背景、不据此推定等套话。"
                "每句分别提供source_finding（只写原文已有发现或方法）与candidate_use（以本题拟开头写具体借鉴安排）。"
                "两部分不能混写，source_finding不得写本题拟开展的比较或实验。"
                "仅返回{candidate_id,statements:[{source_finding,candidate_use,text,evidence_ids,basis_quotes:[{evidence_id,quote}]}]}。"
                "通常2至4句，每句60至140中文字，可综合两篇互补方法文献。优先纳入不同的具体方法。"
                "quote逐字复制sources.content中的连续原文，英文不得翻译，不得引用previous中的中文概括。",
            "question": question, "source_matching": matching, "sources": sources,
            "previous": row, "corrections": errors,
            "current_candidate": candidate, "required_candidate_id": cid})
        row = candidate_response(value, cid)
        if not isinstance(row, dict) or row.get('candidate_id') != cid:
            errors = [f'仅返回{cid}的一条完整综述对象']
            continue
        row = clean_synthesis_row(row)
        restore_quote_anchors(row, sources)
        used = {eid for s in row.get('statements', []) for eid in s.get('evidence_ids', [])}
        packet = {'candidates': [candidate], 'sources': sources}
        result = {'candidates': [row], 'excluded_sources': [{'evidence_id': s['evidence_id'], 'reason': '本段采用其他更直接的研究依据。'} for s in sources if s['evidence_id'] not in used]}
        errors = synthesis_errors(result, packet)
        if errors:
            continue
        review = await call('核对单题综述的原文事实', {
            'rules': '仅核对fact_statements中的已有文献事实是否来自sources原文。作者本题拟研究安排已移除，不在本次核查范围。'
                '重点核对具体试验类型（筛选因素不等于正交试验）、仪器、数值及循环前后表征。'
                '把每句分为文献事实与作者提议两部分：“本题拟...”是作者的新设计，无须在来源找到本题或该提议；'
                '只要拟借鉴环节合理、原文事实准确就应通过，不能因来源未研究本题对象或未提出本题方案而拒绝。'
                '跨对象方法借鉴可用，但准确说明原对象。只返回{accepted:boolean,issues:[具体错误]}。',
            'sources': [s for s in sources if s['evidence_id'] in used],
            'fact_statements': [{'text': s.get('source_finding') or re.split(r'本题|本课题|本研究拟|本选题', s['text'])[0],
                'evidence_ids': s['evidence_ids']} for s in row['statements']]})
        if isinstance(review, dict) and review.get('accepted') is True and not review.get('issues'):
            return row
        errors = (review or {}).get('issues') or ['原文事实核对未通过']
        if attempt == 2:
            # Check a disputed translation against only its cited originals.
            # This is a second factual review, not permission to ignore errors.
            adjudication = await call('复核单题原文与核查争议', {
                'rules': '逐条对照原文与source_finding（无该字段时取text中本题拟之前的已有事实），'
                    '判定previous_issues指出的错误是否真实存在。区分同义翻译、跨对象的拟议借鉴与事实错误。'
                    '真实的错误对象、数值、方法或无来源断言必须拒绝；不能因合理同义表述而拒绝。'
                    '返回{accepted:boolean,issues:[仍存在的具体事实错误]}，仅无错误时accepted=true且issues=[]。',
                'sources': [s for s in sources if s['evidence_id'] in used],
                'candidate': row, 'previous_issues': errors})
            if isinstance(adjudication, dict) and adjudication.get('accepted') is True and not adjudication.get('issues'):
                return row
            errors = (adjudication or {}).get('issues') or errors
    raise ValueError(f'{cid}综述未通过原文核对：' + json.dumps(errors, ensure_ascii=False)[:900])


async def synthesize_reviews(state, call):
    """Match small source batches, draft each candidate, then review the whole use map."""
    packet = synthesis_packet(state)
    matches = []
    for start in range(0, len(packet["sources"]), 8):
        batch = packet["sources"][start:start + 8]
        expected = {s["evidence_id"] for s in batch}
        matching = await call("逐来源判断候选题研究环节的适用性", {
            "rules": "逐篇阅读sources，覆盖本批全部来源。返回{source_matches:[{evidence_id,"
                "uses:[{candidate_id,source_finding,candidate_use}],exclusion_reason:无用途时的具体原因}]}。"
                "按照各题question和method判断，题名包含通用词时仍需看其实际设计。"
                "直接研究相同对象的发现可用；不同对象中的实验设计、因素优化、表征、循环回收、工艺评价"
                "也可借鉴，说明原对象与本题具体环节；不能仅因对象不同就排除，也不能转移其数值或结论。"
                "每篇最多匹配3个最相关候选题，用途说明简洁具体，不要求各题来源互斥。",
            "question": packet["question"], "candidates": packet["candidates"], "sources": batch})
        rows = (matching or {}).get("source_matches", [])
        if {r.get("evidence_id") for r in rows} != expected:
            raise ValueError("文献逐篇匹配未覆盖全部来源")
        matches.extend(rows)
    result = {"candidates": [], "excluded_sources": [], "gaps": [], "report_revisions": []}
    source_by_id = {s["evidence_id"]: s for s in packet["sources"]}
    for candidate in packet["candidates"]:
        cid = candidate["candidate_id"]
        relevant = [m for m in matches if any(u.get("candidate_id") == cid for u in m.get("uses", []))]
        # A broad/legacy direction still gets an independent comparison; do not
        # publish an empty review merely because its initial title was generic.
        row = await checked_candidate(candidate, packet['sources'], relevant, packet['question'], call)
        result["candidates"].append(row)
    used = {eid for c in result["candidates"] for s in c.get("statements", []) for eid in s.get("evidence_ids", [])}
    reasons = {m['evidence_id']: m.get('exclusion_reason') or '与当前候选题的具体研究环节相比，未提供新增的方法或数据依据。' for m in matches}
    result["excluded_sources"] = [{"evidence_id": eid, "reason": reasons[eid]} for eid in source_by_id if eid not in used]
    async def refresh_report_edits():
        passages = {tuple(p['path']): p for p in packet['report_passages']}
        edits = {tuple(e['path']): e for e in result['report_revisions'] if isinstance(e, dict) and tuple(e.get('path', [])) in passages}
        available = [source_by_id[eid] for eid in used if eid in source_by_id]
        for path, passage in passages.items():
            current = edits.get(path)
            if current and current.get('evidence_ids') and set(current['evidence_ids']) <= used:
                continue
            if current is None and set(passage['evidence_ids']) <= used:
                continue
            errors = []
            for _ in range(3):
                edit = await call("修订报告中偏离研究范围或引用未采用来源的段落", {
            "rules": "根据用户研究问题重写这一段。保留相关分析，移除与研究对象无关的分支和不准确事实。"
                "只返回{path,text,evidence_ids,basis_quotes:[{evidence_id,quote}]}。path原样复制。"
                "文献事实来自sources，quote逐字复制连续原文。不要照抄问题段落，不加免责声明，正文不写内部ID或引用编号。"
                "原段落可能包含已排除来源，evidence_ids只能取本次sources中实际提供的ID，不能沿用passage中的其他ID。"
                "若path指向表格参考文献单元格，只更新引用来源，text可以为空，不能往编号列填入综述。",
                    "question": packet['question'], "passage": passage,
                    "candidates": result['candidates'], "sources": available,
                    "previous": current, "corrections": errors})
                current = clean_report_edit(edit, available)
                if isinstance(current, dict):
                    current['path'] = list(path)
                    refs = current.get('evidence_ids') or []
                    if refs and set(refs) <= used:
                        edits[path] = current
                        break
                errors = ['evidence_ids必须从本次sources中选取至少一条，不能使用原段落中已排除的来源；重写整个段落以对应新来源。']
            else:
                raise ValueError(f'报告段落{list(path)}尚未匹配到候选题实际使用的来源')
        result['report_revisions'] = list(edits.values())
    for attempt in range(3):
        await refresh_report_edits()
        errors = synthesis_errors(result, packet)
        review = None
        if not errors:
            review = await call("逐句核对文献事实与选题用途", {
                "rules": "候选综述已经逐题核对过，修订后的文献事实仍需对照report_sources重新核对；quote仅用于定位，不代表陈述已正确。"
                    "同时检查实际陈述与用途：各题是否对应自己的研究环节，是否复制相同内容。报告修订仍须核对已有事实。"
                    "本次不评价或改写既有候选题设计，不因题名旧、宽泛或方法尚待实证而拒绝文献综述。"
                    "文献池已逐篇匹配并筛选；检索到的全部资料不必全部作为正式参考文献。"
                    "本次检查draft实际采用的来源与具体用途，不要求把未采用来源或所有相似方法补入正文。"
                    "跨对象借鉴只要明确原对象和本题拟用环节即可，不要求来源已经研究本题。"
                    "只列确实需要纠正的错误，不把符合规则或无错误的说明放入issues。"
                    "返回{accepted:boolean,issues:[具体错误，指出candidate_id或报告path]}，无错误时accepted=true且issues=[]。",
                "question": packet['question'], "candidate_designs": [
                    {key: c[key] for key in ('candidate_id', 'title', 'question', 'method')} for c in packet['candidates']],
                "report_sources": [source_by_id[eid] for eid in used if eid in source_by_id],
                "draft": {'candidates': [{'candidate_id': c['candidate_id'], 'statements': [{
                    'source_finding': s.get('source_finding') or re.split(r'本题|本课题|本研究拟|本选题', s['text'])[0],
                    'proposed_use': s.get('candidate_use') or (s['text'][len(re.split(r'本题|本课题|本研究拟|本选题', s['text'])[0]):]),
                    'evidence_ids': s['evidence_ids'], 'basis_quotes': s['basis_quotes']}
                    for s in c['statements']]} for c in result['candidates']],
                    'report_revisions': result['report_revisions']}})
            if isinstance(review, dict) and review.get("accepted") is True and not review.get("issues"):
                return {**result, "version": VERSION, "source_review_passed": True}
            errors = (review or {}).get("issues") or ["来源核对未通过"]
        if attempt == 2:
            break
        repaired = await call("根据核查意见修正文献依据", {
            "rules": RULES + "仅返回需要修订的candidates和report_revisions条目，原样保留candidate_id/path；"
                "不要遗漏问题条目的basis_quotes，不要返回未修改项。可补充此前漏用的相关方法文献。",
            "source_material": packet, "previous": result, "corrections": errors})
        if isinstance(repaired, dict):
            updates = {r.get('candidate_id'): restore_quote_anchors(clean_synthesis_row(r), packet['sources']) for r in repaired.get('candidates', [])}
            result['candidates'] = [updates.get(r['candidate_id'], r) for r in result['candidates']]
            edits = {tuple(r.get('path', [])): clean_report_edit(r, packet['sources']) for r in repaired.get('report_revisions', [])}
            result['report_revisions'] = [edits.get(tuple(r['path']), r) for r in result['report_revisions']]
            for path, edit in edits.items():
                if path not in {tuple(r['path']) for r in result['report_revisions']}:
                    result['report_revisions'].append(edit)
            used = {eid for c in result['candidates'] for s in c.get('statements', []) for eid in s.get('evidence_ids', [])}
            result['excluded_sources'] = [{'evidence_id': eid, 'reason': reasons[eid]} for eid in source_by_id if eid not in used]
    raise ValueError("文献依据核对未完成：" + json.dumps(errors, ensure_ascii=False)[:1500])


def load_revision(state):
    saved = state.stage_artifacts.get("candidate_literature", {})
    key = revision_key(state)
    if saved.get("key") == key and saved.get("source_review_passed"):
        return saved
    try:
        saved = json.loads((REVISION_ROOT / f"{key}.json").read_text(encoding="utf-8"))
        if saved.get("key") == key and saved.get("version") == VERSION and saved.get("source_review_passed"):
            return saved
    except (OSError, ValueError, TypeError):
        pass
    return None


def install_revision(state, revision):
    """Associate reviewed uses without upgrading a source's evidence relation."""
    from .schemas import CandidateEvidenceLink
    rows = {r["candidate_id"]: r for r in revision["candidates"]}
    for candidate in state.candidates:
        entries = rows[candidate.candidate_id]["statements"]
        ids = list(dict.fromkeys(eid for s in entries for eid in s["evidence_ids"]))
        candidate.evidence_ids = list(dict.fromkeys([*candidate.evidence_ids, *ids]))
        linked = {l.evidence_id for l in candidate.evidence_links}
        candidate.evidence_links.extend(CandidateEvidenceLink(link_id=f"{candidate.candidate_id}:{eid}:review",
            candidate_id=candidate.candidate_id, evidence_id=eid, relation="context", evidence_scope="abstract")
            for eid in ids if eid not in linked)
        candidate.reader_content = {**candidate.reader_content, "literature_review": entries}


def literature_review_entries(candidate, state):
    content = candidate.reader_content or {}
    records = {e.evidence_id for e in state.evidence_pool}
    allowed = (set(candidate.evidence_ids) | {l.evidence_id for l in candidate.evidence_links}) & records
    entries = []
    for key in ("literature_review", "evidence_summary", "background_summary"):
        saved = content.get(key) or []
        rows = saved if isinstance(saved, list) else saved.get("statements") or [saved]
        for row in rows:
            text = candidate_reader_prose(row.get("text", ""))
            ids = list(dict.fromkeys(eid for eid in row.get("evidence_ids", []) if eid in allowed))
            if text and ids and not GENERIC.search(text) and len(re.findall(r"[\u4e00-\u9fff]", text)) >= 15:
                if not any(e["text"] == text for e in entries):
                    entries.append({"text": text, "evidence_ids": ids})
        if key == "literature_review" and entries:
            return entries
    if entries:
        return entries
    # Never turn a random English sentence or a link diagnostic into a review.
    # Chinese legacy findings remain readable until the explicit revision runs.
    for link in candidate.evidence_links:
        text = candidate_reader_prose(link.rationale)
        if link.evidence_id in allowed and len(text) >= 30 and not GENERIC.search(text) and not re.search(r"关联主题|空白\s*G\d+", text):
            entries.append({"text": text, "evidence_ids": [link.evidence_id]})
    return entries


def apply_candidate_literature_reviews(state):
    revision = load_revision(state)
    if revision:
        install_revision(state, revision)
    candidates = {c.candidate_id: c for c in state.candidates}
    for candidate in state.candidates:
        candidate.reader_content = {**candidate.reader_content,
            "literature_review": literature_review_entries(candidate, state)}
    if revision:
        # Add new sources before rendering markers; compaction later rebuilds
        # the bibliography and all visible numbers as one operation.
        ids = {eid for c in state.candidates for s in c.reader_content["literature_review"] for eid in s["evidence_ids"]}
        for eid in sorted(ids):
            if eid not in state.report_plan.citation_map:
                state.report_plan.citation_map[eid] = max(state.report_plan.citation_map.values(), default=0) + 1
        for edit in revision.get("report_revisions", []):
            path = edit["path"]
            root = getattr(state.report_plan, path[0])
            try:
                owner = root
                for key in path[1:-1]:
                    owner = owner[key]
                refs = "".join(f"[{state.report_plan.citation_map[eid]}]" for eid in edit["evidence_ids"])
                citation_cell = path[0] == 'table_specs' and path[-1] in {'参考文献', '文献引用', '引用文献'}
                owner[path[-1]] = refs if citation_cell else re.sub(r"\[\d+\]", "", edit["text"]).rstrip() + " " + refs
            except (KeyError, IndexError, TypeError):
                raise ValueError("报告修订与保存的章节位置不一致")
    for sections in (state.report_plan.sections, state.report_plan.section_specs):
        for section in sections:
            for block in section.get("blocks", []):
                if block.get("kind") != "candidate_detail":
                    continue
                candidate = candidates.get(block.get("candidate_id")) or next((c for c in state.candidates if c.title == block.get("title")), None)
                if candidate is None:
                    continue
                fields = [f for f in block.get("fields", []) if f.get("label") not in {"文献依据", "证据依据", "相关文献", "文献依据综述"}]
                reviewed = next((f for f in candidate_reader_report_fields(candidate, state.report_plan.citation_map) if f["label"] == "文献依据综述"), None)
                if reviewed and not GENERIC.search(reviewed["value"]):
                    fields.append(reviewed)
                block["fields"] = fields
            if revision and section.get('key') != 'references' and section.get('blocks'):
                section['content'] = '\n'.join(
                    block.get('text', '') if block.get('kind') != 'candidate_detail' else
                    '\n'.join(f"{field.get('label', '')}：{field.get('value', '')}" for field in block.get('fields', []))
                    for block in section['blocks'])
    if revision and any(s.get("key") == "references" for s in state.report_plan.sections):
        from .scholarly_report import compact_citations
        compact_citations(state)
        state.stage_artifacts["candidate_literature_usage"] = {
            "version": VERSION,
            "candidate_sources": {c.candidate_id: list(dict.fromkeys(eid for s in c.reader_content["literature_review"] for eid in s["evidence_ids"])) for c in state.candidates},
            "excluded_sources": revision.get("excluded_sources", []),
        }


async def generate_candidate_literature_reviews(agent, state, callback):
    if state.analysis_policy.mode != "deep" or not state.analysis_policy.model_enabled:
        return
    revision = load_revision(state)
    if not revision:
        async def call(purpose, payload):
            key = hashlib.sha256(json.dumps([VERSION, purpose, payload], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            work = state.stage_artifacts.setdefault("candidate_literature_work", {})
            if key in work:
                return work[key]
            result = await agent._stage_model_json(state, callback, stage_key="candidate_generation",
                prompt_version=VERSION, purpose=purpose, payload=payload, expected_keys=set(),
                evidence_refs=[e.evidence_id for e in state.evidence_pool], max_tokens=14000)
            if result:
                work[key] = result
            return result
        try:
            revision = await synthesize_reviews(state, call)
        except ValueError as exc:
            from .recovery import GenerationRecoveryRequired
            raise GenerationRecoveryRequired("candidate_generation", "literature_synthesis", str(exc)) from exc
        revision["key"] = revision_key(state)
        state.stage_artifacts["candidate_literature"] = revision
        state.stage_artifacts.pop("candidate_literature_work", None)
    install_revision(state, revision)
