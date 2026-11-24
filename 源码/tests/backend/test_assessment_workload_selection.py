from app.agents.content_assessment.schemas import Claim, ContentAssessmentState, Indicator, IndicatorValidation
from app.agents.content_assessment.workload_selection import limit_assessment_claims


def point(index, *, document="material", text=None, kind="technical", assertion="planned", **fields):
    text = text or f"研究方案 {index}：验证技术模块 {index} 的响应机制。"
    return Claim(claim_id=f"C-{index:03d}", text=text, source_span=text,
                 source_document_id=document, claim_type=kind, assertion_type=assertion,
                 source_char_start=index * 100, source_char_end=index * 100 + len(text),
                 claim_fields=fields)


def test_fifty_points_across_seven_materials_selects_thirty_and_covers_every_material():
    state = ContentAssessmentState(raw_user_input="评估材料")
    state.claims = [point(i, document=f"file-{(i - 1) // 8}",
                          kind="innovation" if i == 50 else "technical") for i in range(1, 51)]
    original_spans = {claim.claim_id: claim.source_span for claim in state.claims}
    record = limit_assessment_claims(state)

    assert len(state.claims) == 30
    assert {claim.source_document_id for claim in state.claims} == {f"file-{i}" for i in range(7)}
    assert "C-050" in {claim.claim_id for claim in state.claims}
    assert all(claim.source_span == original_spans[claim.claim_id] for claim in state.claims)
    assert record["candidate_count"] == len(record["candidate_claims"]) == 50
    assert record["omitted_count"] == 20
    assert record["covered_source_count"] == 7


def test_deduplication_keeps_distinct_numbers_conditions_and_assertion_states():
    state = ContentAssessmentState(raw_user_input="评估材料")
    state.claims = [
        point(1, text="计划采用闭环灌流，流量保持在 0.5 ml/min。", method="闭环灌流"),
        point(2, document="second", text="计划采用闭环灌流, 流量保持在0.5 ml/min。", method="闭环灌流"),
        point(3, text="计划采用闭环灌流，流量保持在 0.6 ml/min。", method="闭环灌流"),
        point(4, text="计划采用闭环灌流，流量保持在 0.5 ml/min。", method="开放灌流"),
        point(5, text="计划采用闭环灌流，流量保持在 0.5 ml/min。", assertion="completed"),
    ]
    record = limit_assessment_claims(state)

    assert [claim.claim_id for claim in state.claims] == ["C-001", "C-003", "C-004", "C-005"]
    assert record["merged_claim_ids"] == {"C-002": "C-001"}
    assert record["covered_source_count"] == 2
    assert len(record["candidate_claims"]) == 5


def test_deduplication_does_not_erase_numeric_unit_meaning():
    state = ContentAssessmentState(raw_user_input="评估材料")
    state.claims = [
        point(1, text="测量 Ca2+ 浓度为 1,000 mg/cm²。"),
        point(2, text="测量 Ca2+ 浓度为 1000 mg/cm²。"),
        point(3, text="测量 Ca2+ 浓度为 1,000 mg/cm2。"),
    ]

    assert limit_assessment_claims(state)["merged_count"] == 0
    assert len(state.claims) == 3


def test_missing_fields_do_not_bridge_contradictory_conditions_when_merging():
    state = ContentAssessmentState(raw_user_input="评估材料")
    state.claims = [point(1, text="测量药物暴露下的细胞响应。"),
                    point(2, text="测量药物暴露下的细胞响应。", time="24小时"),
                    point(3, text="测量药物暴露下的细胞响应。", time="48小时")]

    assert limit_assessment_claims(state)["merged_count"] == 1
    assert [claim.claim_fields.get("time") for claim in state.claims] == ["24小时", "48小时"]


def test_small_input_does_not_pad_or_change_stable_ids_and_is_idempotent():
    state = ContentAssessmentState(raw_user_input="研究方案")
    state.claims = [point(17), point(43)]
    record = limit_assessment_claims(state)
    again = limit_assessment_claims(state)

    assert [claim.claim_id for claim in state.claims] == ["C-017", "C-043"]
    assert record["selected_count"] == record["candidate_count"] == 2
    assert record is again


def test_indicator_and_validation_relations_follow_representative_and_never_dangle():
    state = ContentAssessmentState(raw_user_input="研究方案")
    state.claims = [point(1), point(2, text=point(1).text), point(3)]
    state.indicators = [
        Indicator(indicator_id="I-1", name="重复性", source_claim_id="C-002", source_claim_ids=["C-002"]),
        Indicator(indicator_id="I-2", name="验证值", source_claim_id="C-003", source_claim_ids=["C-003"]),
        Indicator(indicator_id="I-3", name="共享指标", source_claim_id="C-003",
                  source_claim_ids=["C-003", "C-002"]),
    ]
    state.indicator_validations = [IndicatorValidation(indicator_id="I-1", source_claim_id="C-002",
                                                     source_claim_ids=["C-002"])]
    record = limit_assessment_claims(state, limit=1)

    assert state.indicators[0].source_claim_id == "C-001"
    assert state.indicators[1].source_claim_id == ""
    assert state.indicators[1].source_claim_ids == []
    assert state.indicators[2].source_claim_id == "C-001"
    assert state.indicator_validations[0].source_claim_id == "C-001"
    selected = {claim.claim_id for claim in state.claims}
    assert all(set(item.source_claim_ids) <= selected for item in state.indicators)
    assert record["candidate_indicators"][1]["source_claim_id"] == "C-003"


def test_resume_preserves_original_fifty_point_audit_record():
    state = ContentAssessmentState(raw_user_input="研究方案")
    state.claims = [point(index) for index in range(1, 51)]
    record = limit_assessment_claims(state)
    restored = ContentAssessmentState.model_validate(state.model_dump())
    repeat = limit_assessment_claims(restored)

    assert repeat == record
    assert repeat["candidate_count"] == 50
    assert repeat["omitted_count"] == 20
    assert len(restored.claims) == 30


def test_display_and_grouping_changes_do_not_replace_original_candidate_audit():
    state = ContentAssessmentState(raw_user_input="研究方案")
    state.claims = [point(index) for index in range(1, 51)]
    record = limit_assessment_claims(state)
    state.claims[0].display_title = "报告中的研究要点名称"
    state.claims[0].aggregation_group = "报告归类"
    state.claims[0].searchable_terms.append("检索别名")

    assert limit_assessment_claims(state) is record
    assert record["candidate_count"] == 50


def test_lowering_then_raising_limit_reselects_from_original_candidates_and_indicator_relations():
    state = ContentAssessmentState(raw_user_input="研究方案")
    state.claims = [point(index) for index in range(1, 51)]
    state.indicators = [Indicator(indicator_id="I-1", name="第20项指标", source_claim_id="C-020",
                                  source_claim_ids=["C-020"])]
    limit_assessment_claims(state)
    record = limit_assessment_claims(state, limit=12)
    assert record["candidate_count"] == 50
    assert len(record["candidate_claims"]) == 50
    assert record["omitted_count"] == 38
    assert state.indicators[0].source_claim_id == ""

    record = limit_assessment_claims(state, limit=30)
    assert record["candidate_count"] == 50
    assert state.indicators[0].source_claim_id == "C-020"
    assert len(state.claims) == 30


def test_configuration_cannot_raise_hard_limit_but_can_lower_it(monkeypatch):
    state = ContentAssessmentState(raw_user_input="研究方案")
    state.claims = [point(index) for index in range(1, 51)]
    monkeypatch.setenv("CONTENT_ASSESSMENT_MAX_CLAIMS", "100")
    assert limit_assessment_claims(state)["selected_count"] == 30
    assert limit_assessment_claims(state, limit=100)["limit"] == 30
    monkeypatch.setenv("CONTENT_ASSESSMENT_MAX_CLAIMS", "12")
    assert limit_assessment_claims(state)["selected_count"] == 12


def test_invalid_configuration_uses_safe_default_and_empty_input_stays_empty(monkeypatch):
    state = ContentAssessmentState(raw_user_input="研究方案")
    monkeypatch.setenv("CONTENT_ASSESSMENT_MAX_CLAIMS", "invalid")
    record = limit_assessment_claims(state)

    assert record["limit"] == 30
    assert record["candidate_count"] == record["selected_count"] == 0
    assert state.claims == []


def test_legacy_checkpoint_reconciles_relations_and_archives_omitted_analysis():
    from app.agents.content_assessment.schemas import (
        ClaimAssessmentDetail, ClaimEvidenceLink, EvidenceChunk, EvidenceRecord, QueryPlan,
    )
    state = ContentAssessmentState(raw_user_input="研究方案", claims=[point(i) for i in range(1, 51)])
    cids = [claim.claim_id for claim in state.claims]
    state.query_plans = [QueryPlan(claim_id=cid, claim_ids=[cid], query=cid) for cid in cids]
    state.evidence_records = [EvidenceRecord(evidence_id="E1", title="研究文献", source_type="literature",
        claim_ids=cids, abstract="真实文献摘要", retrieval_intent_ids=["claim:" + cid for cid in cids])]
    state.evidence_chunks = [EvidenceChunk(chunk_id="CH1", evidence_id="E1", excerpt="原文片段",
        claim_ids=cids, supports_claim_ids=cids)]
    state.claim_evidence_links = [ClaimEvidenceLink(claim_id=cid, evidence_id="E1", relation="insufficient_evidence") for cid in cids]
    state.claim_assessments = [ClaimAssessmentDetail(claim_id=cid) for cid in cids]
    state.output_json["reader_point_evaluations"] = {cid: [{"text": cid}] for cid in cids}
    record = limit_assessment_claims(state)
    selected = set(record["selected_claim_ids"])
    assert len(state.query_plans) == len(state.claim_assessments) == len(state.claim_evidence_links) == 30
    assert set(state.output_json["reader_point_evaluations"]) == selected
    assert set(state.evidence_records[0].claim_ids) == selected
    assert set(state.evidence_chunks[0].supports_claim_ids) == selected
    assert set(state.evidence_records[0].retrieval_intent_ids) == {"claim:" + cid for cid in selected}
    assert len(record["archived_claim_outputs"]["reader_point_evaluations"]) == 20
    assert state.evidence_records[0].abstract == "真实文献摘要"


def test_published_snapshot_and_inputs_are_never_reselected():
    from app.agents.content_assessment.schemas import ReportSnapshot
    state = ContentAssessmentState(raw_user_input="历史材料", claims=[point(i) for i in range(1, 51)],
        report_snapshot=ReportSnapshot(snapshot_id="published", generated_at="2026-11-01"))
    before = state.model_dump()
    limit_assessment_claims(state)
    assert state.model_dump() == before
