import json

import pytest

from app.agents.topic_selection import literature_review as review
from app.agents.topic_selection.schemas import TopicCandidate, TopicSelectionState, EvidenceRecord


def fixture_state():
    state = TopicSelectionState(raw_user_input='催化条件与回收研究')
    state.evidence_pool = [EvidenceRecord(evidence_id=f'E{i}', title=f'研究{i}',
        abstract=f'研究{i}比较了反应条件对产物收率的影响，并结合结构表征分析了循环前后催化剂的变化。',
        url=f'https://example.org/{i}') for i in range(1, 5)]
    state.candidates = [TopicCandidate(candidate_id='C1', title='反应条件优化', research_question='比较温度与时间',
        evidence_ids=['E1']), TopicCandidate(candidate_id='C2', title='催化剂回收研究', research_question='比较循环前后结构', evidence_ids=['E1'])]
    state.report_plan.citation_map = {f'E{i}': i for i in range(1, 5)}
    state.report_plan.sections = [
        {'key': 'candidate_evaluation', 'blocks': [{'kind': 'candidate_detail', 'candidate_id': c.candidate_id,
            'fields': [{'label': '研究内容', 'value': '核心问题：比较研究条件。[1]'},
                       {'label': '相关文献', 'value': '用于界定本题研究背景。'}]} for c in state.candidates]},
        {'key': 'references', 'blocks': [{'kind': 'reference_list', 'items': []}]}]
    return state


def statement(state, ids, text):
    sources = {e.evidence_id: e.abstract for e in state.evidence_pool}
    return {'text': text, 'evidence_ids': ids,
            'basis_quotes': [{'evidence_id': eid, 'quote': sources[eid]} for eid in ids]}


def revision(state):
    return {'version': review.VERSION, 'key': review.revision_key(state), 'source_review_passed': True,
        'candidates': [
            {'candidate_id': 'C1', 'statements': [statement(state, ['E1', 'E2', 'E3'],
                '已有研究比较温度和时间对收率的影响，本题拟据此设置因素组合，并比较不同条件下产率的变化。')]},
            {'candidate_id': 'C2', 'statements': [statement(state, ['E1', 'E4'],
                '已有研究结合结构表征分析循环前后的催化剂变化，本题拟据此联结循环产率与结构记录，比较回收过程的稳定性。')]}],
        'excluded_sources': [], 'report_revisions': [], 'gaps': []}


def test_revision_adds_omitted_sources_and_shares_all_markers_with_report(tmp_path, monkeypatch):
    state = fixture_state()
    saved = revision(state)
    assert review.synthesis_errors(saved, review.synthesis_packet(state)) == []
    monkeypatch.setattr(review, 'REVISION_ROOT', tmp_path)
    (tmp_path / f'{saved["key"]}.json').write_text(json.dumps(saved), encoding='utf-8')
    before = [c.research_question for c in state.candidates]
    review.apply_candidate_literature_reviews(state)
    assert len(state.candidates[0].reader_content['literature_review'][0]['evidence_ids']) == 3
    assert 'E4' in state.candidates[1].evidence_ids
    for c, block in zip(state.candidates, state.report_plan.sections[0]['blocks']):
        value = block['fields'][-1]['value']
        for eid in c.reader_content['literature_review'][0]['evidence_ids']:
            assert f'[{state.report_plan.citation_map[eid]}]' in value
        assert '用于界定' not in value
    assert len(state.report_plan.sections[-1]['blocks'][0]['items']) == 4
    assert before == [c.research_question for c in state.candidates]
    snapshot = state.model_dump()
    review.apply_candidate_literature_reviews(state)
    assert state.model_dump() == snapshot


def test_validation_rejects_copyright_disclaimers_missing_quotes_and_omitted_sources():
    state = fixture_state()
    saved = revision(state)
    saved['candidates'][0]['statements'][0]['text'] = '用于界定本题研究背景，不据此推定研究方案成立。'
    saved['candidates'][1]['statements'][0]['basis_quotes'][0]['quote'] = '? 2021 Elsevier B.'
    saved['candidates'][1]['statements'][0]['evidence_ids'] = ['E1']
    errors = review.synthesis_errors(saved, review.synthesis_packet(state))
    assert any('套话' in e for e in errors)
    assert any('连续实质原文' in e for e in errors)
    assert any('全部来源' in e for e in errors)


def test_repeated_source_is_allowed_for_different_uses_but_identical_prose_is_rejected():
    state = fixture_state()
    saved = revision(state)
    assert not review.synthesis_errors(saved, review.synthesis_packet(state))
    saved['candidates'][1]['statements'][0]['text'] = saved['candidates'][0]['statements'][0]['text']
    assert any('重复同一句' in e for e in review.synthesis_errors(saved, review.synthesis_packet(state)))


def test_reference_table_cells_need_source_validation_without_prose():
    state = fixture_state()
    state.report_plan.table_specs = [{'rows': [{'参考文献': '[4]'}]}]
    saved = revision(state)
    saved['report_revisions'] = [{'path': ['table_specs', 0, 'rows', 0, '参考文献'],
        **statement(state, ['E4'], '')}]
    assert review.synthesis_errors(saved, review.synthesis_packet(state)) == []
    saved['report_revisions'][0]['evidence_ids'] = ['unknown']
    assert review.synthesis_errors(saved, review.synthesis_packet(state))


def test_revision_key_changes_with_source_or_design_but_not_candidate_display_order():
    state = fixture_state()
    key = review.revision_key(state)
    state.candidates.reverse()
    assert review.revision_key(state) == key
    state.evidence_pool[-1].abstract += '新增的循环测量结果。'
    assert review.revision_key(state) != key


def test_legacy_english_abstract_does_not_become_a_review():
    from app.agents.topic_selection.schemas import CandidateEvidenceLink
    state = fixture_state()
    c = state.candidates[0]
    state.evidence_pool[0].abstract = '? 2021 Elsevier B.V. A catalyst was tested at multiple temperatures.'
    c.evidence_links = [CandidateEvidenceLink(link_id='l', candidate_id='C1', evidence_id='E1', relation='context')]
    assert review.literature_review_entries(c, state) == []


def test_unknown_source_id_is_recovered_only_by_a_unique_original_quote():
    state = fixture_state()
    row = statement(state, ['E1'], '已有研究比较反应条件。')
    row['evidence_ids'] = ['typo']
    row['basis_quotes'][0]['evidence_id'] = 'typo'
    review.restore_quote_anchors(row, review.synthesis_packet(state)['sources'])
    assert row['evidence_ids'] == ['E1']
    row['evidence_ids'] = ['unknown']
    row['basis_quotes'] = [{'evidence_id': 'unknown', 'quote': '无法在原文找到的内容，并不支持声称的结论。'}]
    review.restore_quote_anchors(row, review.synthesis_packet(state)['sources'])
    assert row['evidence_ids'] == ['unknown']


def test_reviewed_title_changes_retain_checked_literature_uses():
    from app.agents.topic_selection.scholarly_report import sync_reviewed_candidate_titles
    state = fixture_state()
    state.stage_artifacts['candidate_literature'] = revision(state)
    sync_reviewed_candidate_titles(state, {'candidates': [{'id': 'C1', 'title': '反应条件与产率关系研究'}]})
    assert state.candidates[0].title == '反应条件与产率关系研究'
    assert review.load_revision(state)['key'] == review.revision_key(state)


@pytest.mark.asyncio
async def test_new_task_pipeline_matches_each_source_then_reviews_each_candidate():
    state = fixture_state()
    expected = revision(state)
    calls = []
    async def call(purpose, payload):
        calls.append(purpose)
        if '逐来源' in purpose:
            return {'source_matches': [{'evidence_id': e.evidence_id,
                'uses': [{'candidate_id': cid, 'candidate_use': '比较反应或循环条件'}
                         for cid in (['C1', 'C2'] if i == 0 else ['C1'] if i < 3 else ['C2'])]}
                for i, e in enumerate(state.evidence_pool)]}
        if '单个候选题' in purpose:
            return next(c for c in expected['candidates'] if c['candidate_id'] == payload['current_candidate']['candidate_id'])
        if '逐句核对' in purpose or '核对单题' in purpose:
            return {'accepted': True, 'issues': []}
        raise AssertionError(purpose)
    actual = await review.synthesize_reviews(state, call)
    assert actual['source_review_passed']
    assert actual['candidates'] == expected['candidates']
    assert len(calls) == 6
