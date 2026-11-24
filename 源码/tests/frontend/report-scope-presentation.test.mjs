import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import test from 'node:test'
import ts from '../../frontend/web/node_modules/typescript/lib/typescript.js'
const source = fs.readFileSync(new URL('../../frontend/web/src/services/reportScopePresentation.ts', import.meta.url), 'utf8')
const context = { exports: {} }
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, context)
const { literatureYearRange, reportLiteratureCounts } = context.exports
test('saved year settings take priority and an unrestricted range is explicit', () => {
  assert.equal(literatureYearRange({ report_preferences: { year_range: [2015, 2020] } }, '文献年份范围：2022-2026'), '2015—2020')
  assert.equal(literatureYearRange({}, '文献年份范围：2018至2021'), '2018—2021')
  assert.equal(literatureYearRange({}), '不限年份')
})
test('retrieved records and actual bibliography count use distinct scopes', () => {
  const state = { evidence_records: [{ evidence_id: 'E1' }, { evidence_id: 'E2' }, { evidence_id: 'E3' }], report_snapshot: { citation_numbers: { E1: 1, E2: 1, E3: 2 } } }
  assert.equal(JSON.stringify(reportLiteratureCounts(state, 'assessment')), JSON.stringify({ retrieved: 3, cited: 2 }))
  const topic = { evidence_pool: state.evidence_records, report_plan: { citation_map: { E1: 1, E2: 2, E3: 3 }, sections: [{ blocks: [{ kind: 'reference_list', items: [{ evidence_id: 'E2', number: 2 }] }] }] } }
  assert.equal(reportLiteratureCounts(topic, 'topic').cited, 1)
})
