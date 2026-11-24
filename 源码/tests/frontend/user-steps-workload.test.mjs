import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import vm from 'node:vm'
import test from 'node:test'
import ts from '../../frontend/web/node_modules/typescript/lib/typescript.js'

const require = createRequire(import.meta.url)
const vue = require('../../frontend/web/node_modules/vue')
function loadVueCompiler() {
  try { return require('../../frontend/web/node_modules/@vue/compiler-sfc') } catch {
    const root = fileURLToPath(new URL('../../frontend/web/node_modules/.pnpm/', import.meta.url))
    const packageDir = fs.readdirSync(root).find(name => name.startsWith('@vue+compiler-sfc@'))
    assert.ok(packageDir, 'Vue compiler dependency is not installed')
    return require(path.join(root, packageDir, 'node_modules', '@vue', 'compiler-sfc'))
  }
}
const { parse, compileScript } = loadVueCompiler()

function moduleAt(path) {
  const source = fs.readFileSync(new URL(path, import.meta.url), 'utf8')
  const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText
  const context = { exports: {} }
  vm.runInNewContext(compiled, context)
  return context.exports
}
const stepsModule = moduleAt('../../frontend/web/src/services/userSteps.ts')
const { aggregateSteps, assessmentWorkloadProgress, ASSESSMENT_STEPS, isAssessmentAnalysisPaused, stageRunPresentation } = stepsModule
const claims = Array.from({ length: 30 }, (_, i) => ({ claim_id: `C-${i + 1}`, text: `研究要点 ${i + 1}` }))
const claimIds = claims.map(claim => claim.claim_id)

function runningNotice(stage, total, elapsed = 75, concurrency = 3) {
  const traces = [{ stage_key: stage, status: 'running', started_at: '2026-11-23T01:00:00Z' }]
  const steps = aggregateSteps(ASSESSMENT_STEPS, traces, Date.parse('2026-11-23T01:00:00Z') + elapsed * 1000)
  return stageRunPresentation(steps, traces, stage, 'running', false, {
    progress: { [stage]: { total, completed: 2, active_claim_ids: ['C-3', 'C-4'], concurrency } }, claimIds,
  })
}

test('per-point progress shows completed counts and numbered parallel work without exposing IDs', () => {
  const progress = { total: 30, completed: 12, active_claim_ids: ['C-13', 'C-14', 'C-13', 'not-in-material'] }
  assert.equal(assessmentWorkloadProgress('comparison', progress, claimIds, true), '已分析 12/30 项，正在处理第 13、14 项')
  assert.equal(assessmentWorkloadProgress('assessment', progress, claimIds, false), '已评价 12/30 项')
  assert.equal(assessmentWorkloadProgress('comparison', { total: 3, completed: 8 }), '已分析 3/3 项')
  assert.equal(assessmentWorkloadProgress('assessment', { total: 3, completed: -2 }), '已评价 0/3 项')
  assert.equal(assessmentWorkloadProgress('comparison', { total: 0, completed: 0 }), '')
  assert.equal(assessmentWorkloadProgress('retrieval', progress, claimIds, true), '')
})

test('report point writing exposes real progress without confusing it with final chapters', () => {
  const progress = { total: 30, completed: 12, active_claim_ids: ['C-13', 'C-14'], display_name: '报告研究要点' }
  assert.equal(assessmentWorkloadProgress('report', progress, claimIds, true), '已完成报告研究要点 12/30 项，正在处理第 13、14 项')
  assert.equal(assessmentWorkloadProgress('report', { ...progress, display_name: '报告章节' }), '')
  const traces = [{ stage_key: 'report', status: 'running', duration_seconds: 100 }]
  const notice = stageRunPresentation(aggregateSteps(ASSESSMENT_STEPS, traces), traces, 'report', 'running', false, {
    progress: { report: progress }, claimIds,
  })
  assert.match(notice.description, /已完成报告研究要点 12\/30 项/)
  assert.match(notice.reference, /30 项.*约4–20分钟/)
})

test('time reference scales with point count, stage and bounded concurrency while elapsed time stays real', () => {
  const large = runningNotice('comparison', 30)
  assert.match(large.title, /相关研究分析.*75秒/)
  assert.match(large.description, /已分析 2\/30 项.*第 3、4 项/)
  assert.match(large.reference, /30 项.*约5–15分钟/)
  assert.match(runningNotice('comparison', 3).reference, /3 项.*约1–2分钟/)
  assert.match(runningNotice('comparison', 30, 75, 1).reference, /约15–45分钟/)
  assert.match(runningNotice('comparison', 30, 75, 20).reference, /约5–15分钟/)
  assert.match(runningNotice('assessment', 30).reference, /约4–10分钟/)
})

test('overdue work keeps the real count and elapsed time without promising a new finish time', () => {
  const notice = runningNotice('comparison', 30, 1200)
  assert.match(notice.title, /1200秒/)
  assert.match(notice.description, /已分析 2\/30 项/)
  assert.match(notice.reference, /已超出参考范围/)
  assert.doesNotMatch(notice.reference, /约\d|预计|剩余.*分钟/)
  const traces = [{ stage_key: 'comparison', status: 'blocked', duration_seconds: 1200 }]
  assert.equal(stageRunPresentation(aggregateSteps(ASSESSMENT_STEPS, traces), traces, 'comparison', 'awaiting_clarification'), null)
})

test('only an active analysis-budget confirmation is a resumable analysis pause', () => {
  const confirmation = { needed: true, reason: 'analysis_budget' }
  for (const status of ['awaiting_clarification', 'awaiting_confirmation', 'blocked']) {
    assert.equal(isAssessmentAnalysisPaused(status, confirmation), true)
  }
  for (const status of ['running', 'queued', 'completed', 'failed', 'cancelled']) {
    assert.equal(isAssessmentAnalysisPaused(status, confirmation), false)
  }
  assert.equal(isAssessmentAnalysisPaused('awaiting_clarification', { ...confirmation, needed: false }), false)
  assert.equal(isAssessmentAnalysisPaused('awaiting_clarification', { needed: true, reason: 'missing_fields' }), false)
})

function pageHarness({ resume = true } = {}) {
  const calls = [], events = [], notices = [], watched = [], scope = vue.effectScope()
  const source = fs.readFileSync(new URL('../../frontend/web/src/pages/TaskDetailPage.vue', import.meta.url), 'utf8')
  const compiled = ts.transpileModule(compileScript(parse(source).descriptor, { id: 'assessment-workload-test' }).content.replaceAll('import.meta.env.BASE_URL', "'/'"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const api = {
    submitContentAssessmentConfirmation: async (...args) => {
      calls.push(args)
      return { status: resume ? 'running' : 'awaiting_clarification', state: { ...fixture().state, clarification: { ...fixture().state.clarification, needed: !resume } } }
    },
  }
  const collection = new Proxy({}, { get: () => () => {} })
  const mocks = {
    vue: { ...vue, onMounted() {}, onBeforeUnmount() {}, nextTick: async () => {}, watch(...args) { watched.push(args); return () => {} } },
    '../services/userSteps': stepsModule,
    '../services/contentAssessmentUiApi': api,
    '../services/nstlAuth': { getAuthManager: () => ({ checkAuth: async () => true }), requirePlatformLogin: async () => 'scope' },
    '../composables/useToast': { useToast: () => ({ success: message => notices.push(message), error: message => notices.push(message) }) },
    '../composables/useNstlLiteratureCollection': { useNstlLiteratureCollection: () => collection },
    '../tracker/contentAssessmentTracker': { errorKind: () => '', trackEvent() {}, trackOutcome() {} },
    '../services/taskProgress': { followTaskProgress: () => () => {} },
    '../services/assessmentPagePresentation': { relatedResearchAnalysis: () => ({ evidenceIds: [] }) },
    '../services/stageEvidencePresentation': { frozenPointResult: () => ({}) },
  }
  const context = { exports: {}, console, require: specifier => {
    if (mocks[specifier]) return mocks[specifier]
    if (specifier.endsWith('.vue')) return { default: {} }
    if (specifier.endsWith('.css')) return {}
    return new Proxy({}, { get: (_target, key) => key === '__esModule' ? true : () => {} })
  } }
  vm.runInNewContext(compiled, context)
  const state = scope.run(() => context.exports.default.setup({ taskId: 'bounded-task' }, { expose() {}, emit: (...args) => events.push(args) }))
  return { state, calls, events, notices, watched, cleanup: () => scope.stop() }
}

function fixture() {
  return {
    task_id: 'bounded-task', id: 'bounded-task', status: 'awaiting_clarification', current_stage: 'comparison',
    state: {
      claims, assessment_profile: {},
      clarification: { reason: 'analysis_budget', needed: true, prompt: '已完成 12 项，点击继续处理剩余 18 项。', options: [{ value: 'resume_remaining_points', label: '继续分析' }] },
      stage_progress: { comparison: { total: 30, completed: 12, active_claim_ids: ['C-13'] } },
      stage_trace: [{ stage_key: 'comparison', status: 'blocked', duration_seconds: 600 }],
      output_json: { workload_selection: { candidate_count: 57, selected_count: 30, limit: 30 } },
    },
  }
}

test('paused detail offers continue, retains completed counts and does not reopen a material supplement dialog', async () => {
  const h = pageHarness()
  try {
    h.state.applyTaskDetail(fixture())
    assert.equal(h.state.statusLabel.value, '待继续分析')
    assert.equal(h.state.isTaskInProgress.value, false)
    assert.equal(h.state.stageStatusLabel('blocked'), '待继续')
    assert.equal(h.state.analysisProgressText('comparison'), '已分析 12/30 项')
    assert.equal(h.state.reportStatusTitle.value, '分析已暂停')
    assert.match(h.state.reportStatusDescription.value, /剩余 18 项/)
    assert.match(h.state.workloadSelectionNotice.value, /57 项.*30 项/)
    assert.equal(h.events.at(-1)[1].running, false)
    const clarificationWatch = h.watched.find(([source]) => source === h.state.needsClarification)
    clarificationWatch[1](true)
    assert.equal(h.state.showClarificationDialog.value, false)
    await h.state.confirmClarification()
    assert.equal(h.calls.length, 1)
    assert.equal(h.calls[0][0], 'bounded-task')
    assert.equal(h.calls[0][1], 'resume_remaining_points')
    assert.equal(h.calls[0][3].confirmed_claims, undefined)
    assert.equal(h.calls[0][3].supplemental_input, undefined)
    assert.equal(h.state.isAnalysisBudgetPaused.value, false)
    assert.equal(h.events.at(-1)[1].running, true)
    assert.match(h.notices.at(-1), /接着处理剩余要点/)
  } finally { h.cleanup() }
})

test('a continue response that is still paused does not ask the user to supply materials', async () => {
  const h = pageHarness({ resume: false })
  try {
    h.state.applyTaskDetail(fixture())
    await h.state.confirmClarification()
    assert.equal(h.state.isAnalysisBudgetPaused.value, true)
    assert.match(h.state.clarificationError.value, /尚未恢复运行/)
    assert.doesNotMatch(h.state.clarificationError.value, /补充材料/)
  } finally { h.cleanup() }
})
