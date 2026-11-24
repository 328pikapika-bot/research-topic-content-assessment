/** Show saved search conditions; presentation never supplies a new default. */
export function literatureYearRange(state: Record<string, any>, raw = ''): string {
  const explicit = state.input_profile?.time_range || state.report_preferences?.year_range
  if (Array.isArray(explicit) && explicit.length === 2) return explicit.join('—')
  const match = raw.match(/(?:文献)?年份范围\s*[:：]\s*(\d{4})\s*[-—–至]\s*(\d{4})/)
  if (match) return `${match[1]}—${match[2]}`
  const plans = state.query_plans || state.source_queries || []
  const years = [...new Set<number>(plans.flatMap((q: any) => q.year_range || q.time_range || []).filter((v: any) => Number.isInteger(v) && v > 0))].sort((a, b) => a - b)
  return years.length ? `${years[0]}—${years[years.length - 1]}` : '不限年份'
}

export function reportLiteratureCounts(state: Record<string, any>, kind: 'topic' | 'assessment') {
  const snapshot = state.report_snapshot || {}
  const pool = kind === 'topic' ? snapshot.result_data_snapshot?.evidence_pool || state.evidence_pool || []
    : snapshot.audit_data?.evidence_records || state.evidence_records || []
  const plan = snapshot.report_plan_snapshot || state.report_plan || {}
  const referenceBlocks = (plan.sections || []).flatMap((s: any) => s.blocks || []).filter((b: any) => b.kind === 'reference_list')
  const references = referenceBlocks.flatMap((b: any) => b.items || [])
  const ids = kind === 'topic'
    ? referenceBlocks.length ? references.map((r: any) => r.evidence_id || `reference:${r.number}`) : Object.keys(plan.citation_map || {})
    : Object.values(snapshot.citation_numbers || {})
  return { retrieved: new Set(pool.map((e: any) => e.evidence_id).filter(Boolean)).size,
    cited: new Set(ids.filter(Boolean)).size }
}
