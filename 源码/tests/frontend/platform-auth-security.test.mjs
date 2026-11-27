import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'
import test from 'node:test'
import ts from '../../frontend/web/node_modules/typescript/lib/typescript.js'

const projectRoot = path.resolve(fileURLToPath(new URL('../..', import.meta.url)))

function loadTs(relativePath, dependencies = {}, globals = {}) {
  let source = fs.readFileSync(path.join(projectRoot, relativePath), 'utf8')
  source = source.replaceAll('import.meta.env.VITE_API_BASE_URL', 'undefined')
  const compiled = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText
  const context = {
    exports: {},
    require: (specifier) => {
      if (Object.hasOwn(dependencies, specifier)) return dependencies[specifier]
      throw new Error(`Unexpected dependency: ${specifier}`)
    },
    ...globals,
  }
  vm.runInNewContext(compiled, context, { filename: relativePath })
  return context.exports
}

function deferred() {
  let resolve
  const promise = new Promise((done) => { resolve = done })
  return { promise, resolve }
}

function response({ ok = true, status = ok ? 200 : 401, data = {} } = {}) {
  return { ok, status, json: async () => data, text: async () => JSON.stringify(data) }
}

function authHarness(fetchImpl) {
  const events = []
  const module = loadTs('frontend/web/src/services/nstlAuth.ts', {}, {
    fetch: fetchImpl,
    window: { dispatchEvent: (event) => events.push(event) },
    CustomEvent: class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail } },
  })
  return { manager: module.getAuthManager(), events }
}

test('login keeps the account in memory and uses a same-origin session cookie', async () => {
  const calls = []
  const { manager, events } = authHarness(async (url, options) => {
    calls.push({ url, options })
    return response({ data: { user_id: 'user-1', username: 'reader' } })
  })

  assert.equal(await manager.login(' reader ', 'secret'), true)
  assert.deepEqual(calls.map(({ url }) => url), ['/api/service/nstl/ai/agent/content-assessment/v1/auth/mock/login'])
  assert.equal(calls[0].options.credentials, 'same-origin')
  assert.deepEqual(JSON.parse(calls[0].options.body), { username: 'reader', password: 'secret' })
  assert.equal(manager.getUserInfo().userId, 'user-1')
  assert.equal(events.at(-1).type, 'authSuccess')
  assert.doesNotMatch(fs.readFileSync(path.join(projectRoot, 'frontend/web/src/services/nstlAuth.ts'), 'utf8'), /localStorage|sessionStorage/)
})

test('test shortcut obtains the shared account session without embedding or sending its password', async () => {
  const calls = []
  const { manager } = authHarness(async (url, options) => {
    calls.push({ url, options })
    return response({ data: { user_id: 'mock_demo_test', username: 'demo_test' } })
  })
  assert.equal(await manager.loginDemo(), true)
  assert.equal(calls[0].url, '/api/service/nstl/ai/agent/content-assessment/v1/auth/mock/demo-login')
  assert.equal(calls[0].options.credentials, 'same-origin')
  assert.deepEqual(JSON.parse(calls[0].options.body), {})
  assert.equal(manager.getUserInfo().userId, 'mock_demo_test')
})

test('concurrent status checks share one request and stale status cannot undo logout', async () => {
  const status = deferred()
  const calls = []
  const { manager } = authHarness(async (url, options) => {
    calls.push({ url, options })
    if (url.endsWith('/status')) return status.promise
    return response({ data: { success: true } })
  })

  const firstCheck = manager.checkAuth()
  const secondCheck = manager.checkAuth()
  assert.equal(firstCheck, secondCheck)
  await Promise.resolve()
  assert.equal(calls.filter((call) => call.url.endsWith('/status')).length, 1)

  assert.equal(await manager.logout(), true)
  status.resolve(response({ data: { authenticated: true, user: { userId: 'stale', username: 'stale' } } }))
  assert.equal(await firstCheck, false)
  assert.equal(manager.isAuthenticated(), false)
  assert.equal(manager.getUserInfo(), null)
})

test('failed server logout stays locally logged out and blocks status restoration', async () => {
  let statusCalls = 0
  const { manager } = authHarness(async (url) => {
    if (url.endsWith('/login')) return response({ data: { user_id: 'user-1', username: 'reader' } })
    if (url.endsWith('/logout')) return response({ ok: false, status: 503 })
    if (url.endsWith('/status')) {
      statusCalls += 1
      return response({ data: { authenticated: true, user: { userId: 'user-1', username: 'reader' } } })
    }
    throw new Error(`Unexpected request ${url}`)
  })

  assert.equal(await manager.login('reader', 'secret'), true)
  assert.equal(await manager.logout(), false)
  assert.equal(await manager.checkAuth(), false)
  assert.equal(statusCalls, 0)
  assert.equal(manager.getUserInfo(), null)
})

test('late status response cannot replace a newer successful login', async () => {
  const status = deferred()
  const { manager } = authHarness(async (url) => {
    if (url.endsWith('/status')) return status.promise
    if (url.endsWith('/login')) return response({ data: { user_id: 'new-user', username: 'new-reader' } })
    throw new Error(`Unexpected request ${url}`)
  })

  const pendingStatus = manager.checkAuth()
  await Promise.resolve()
  assert.equal(await manager.login('new-reader', 'secret'), true)
  status.resolve(response({ data: { authenticated: true, user: { userId: 'old-user', username: 'old-reader' } } }))
  assert.equal(await pendingStatus, true)
  assert.equal(manager.getUserInfo().userId, 'new-user')
})

test('authenticated API requests use cookies without a caller-supplied user scope', async () => {
  const calls = []
  const auth = { requirePlatformLogin: async () => 'must-not-be-sent' }
  const content = loadTs('frontend/web/src/services/contentAssessmentApi.ts', {
    './nstlAuth': auth,
    './fileUploadErrors': {},
    './apiErrors': {},
    './homepageDraft': {},
    './assessmentInput': { requireCurrentAssessmentPreview: (value) => value },
  }, { fetch: async (url, options) => { calls.push({ url, options }); return response({ data: { success: true } }) } })
  const topic = loadTs('frontend/web/src/services/topicSelectionApi.ts', {
    './nstlAuth': auth,
    './apiErrors': {},
    './generationRecovery': {},
    './homepageDraft': {},
  }, { fetch: async (url, options) => { calls.push({ url, options }); return response({ data: { success: true } }) } })
  const fileUpload = loadTs('frontend/web/src/services/fileUploadApi.ts', {
    './nstlAuth': auth,
    './fileUploadErrors': {},
  }, { fetch: async (url, options) => { calls.push({ url, options }); return response({ data: { success: true } }) } })

  await content.runContentAssessment({ user_input: 'test' })
  await topic.runTopicSelection({ user_input: 'test' })
  await fileUpload.createRun('thread-id', { topic: 'test', structured: { research_type: '', report_length: '', year_range: [2020, 2024], language_pref: '', uploaded_files: [] } })

  assert.equal(calls.length, 3)
  for (const { options } of calls) {
    assert.equal(options.credentials, 'same-origin')
    assert.equal(Object.keys(options.headers || {}).some((key) => key.toLowerCase() === 'x-user-scope'), false)
  }
  assert.match(calls[0].url, /\/v1\/content-assessment\/run$/)
  assert.match(calls[1].url, /\/v1\/topic-selection\/run$/)
})

test('parsed-file persistence is server-only and never falls back to browser data', async () => {
  const calls = []
  const storageCalls = []
  const parser = loadTs('frontend/web/src/services/fileParserService.ts', {
    './nstlAuth': { requirePlatformLogin: async () => 'forged-scope' },
  }, {
    fetch: async (url, options) => {
      calls.push({ url, options })
      return response({ data: { data: [{ file_id: 'f-1', name: 'account-file.pdf', type: 'pdf', content: 'private' }] } })
    },
    localStorage: {
      removeItem: (key) => storageCalls.push(['remove', key]),
      getItem: (key) => { storageCalls.push(['get', key]); return JSON.stringify([{ name: 'previous-account.pdf' }]) },
      setItem: (key) => storageCalls.push(['set', key]),
    },
  })
  const service = new parser.FileParserService()

  await service.saveParsedFiles([{ fileId: 'f-1', name: 'account-file.pdf', type: 'pdf', size: 12, parsedAt: 'now', content: 'private' }])
  const files = await service.getParsedFiles()
  assert.equal(files[0].name, 'account-file.pdf')
  assert.equal(calls.length, 2)
  assert.equal(calls.every(({ options }) => options.credentials === 'same-origin'), true)
  assert.equal(calls.every(({ options }) => Object.keys(options.headers || {}).every((key) => key.toLowerCase() !== 'x-user-scope')), true)
  assert.equal(storageCalls.some(([action]) => action === 'get' || action === 'set'), false)
  assert.equal(storageCalls.every(([, key]) => key === 'content-assessment_parsed_files'), true)
})

test('all task streams use the session without exposing a user scope in the URL', async () => {
  const streams = []
  class EventSource {
    constructor(url) { this.url = url; streams.push(this) }
    addEventListener() {}
    close() {}
  }
  const auth = { requirePlatformLogin: async () => 'must-not-be-sent' }
  const content = loadTs('frontend/web/src/services/contentAssessmentApi.ts', {
    './nstlAuth': auth, './fileUploadErrors': {}, './apiErrors': {}, './homepageDraft': {}, './assessmentInput': {},
  }, { EventSource })
  const topic = loadTs('frontend/web/src/services/topicSelectionApi.ts', {
    './nstlAuth': auth, './apiErrors': {}, './generationRecovery': {}, './homepageDraft': {},
  }, { EventSource })
  const ui = loadTs('frontend/web/src/services/contentAssessmentUiApi.ts', {
    './contentAssessmentApi': {}, './resultSnapshot': {}, './assessmentEvidencePresentation': {}, './apiErrors': {},
    './nstlAuth': auth,
  }, { EventSource })

  await content.subscribeToTaskStream('assessment/task', { onChange() {} })
  await topic.subscribeToTopicTaskStream('topic/task', { onChange() {} })
  ui.subscribeToTaskStream('ui/task', {})
  assert.equal(streams.length, 3)
  for (const stream of streams) {
    assert.match(stream.url, /%2Ftask\/stream$/)
    assert.equal(stream.url.includes('?'), false)
    assert.equal(stream.url.includes('must-not-be-sent'), false)
  }
})

test('all task streams stop and clear local identity when the server expires a session', async () => {
  const streams = []
  let expired = 0
  let errors = 0
  class EventSource {
    constructor(url) { this.url = url; this.listeners = new Map(); this.closed = false; streams.push(this) }
    addEventListener(name, handler) { this.listeners.set(name, handler) }
    close() { this.closed = true }
    emit(name) { this.listeners.get(name)?.({ type: name }) }
  }
  const auth = { requirePlatformLogin: async () => 'user', expireSession: () => { expired += 1 } }
  const content = loadTs('frontend/web/src/services/contentAssessmentApi.ts', {
    './nstlAuth': auth, './fileUploadErrors': {}, './apiErrors': {}, './homepageDraft': {}, './assessmentInput': {},
  }, { EventSource })
  const topic = loadTs('frontend/web/src/services/topicSelectionApi.ts', {
    './nstlAuth': auth, './apiErrors': {}, './generationRecovery': {}, './homepageDraft': {},
  }, { EventSource })
  const ui = loadTs('frontend/web/src/services/contentAssessmentUiApi.ts', {
    './contentAssessmentApi': {}, './resultSnapshot': {}, './assessmentEvidencePresentation': {}, './apiErrors': {}, './nstlAuth': auth,
  }, { EventSource })
  const onError = () => { errors += 1 }
  await content.subscribeToTaskStream('assessment', { onChange() {}, onError })
  await topic.subscribeToTopicTaskStream('topic', { onChange() {}, onError })
  ui.subscribeToTaskStream('ui', { onError })
  for (const stream of streams) stream.emit('auth_expired')
  assert.equal(expired, 3)
  assert.equal(errors, 3)
  assert.equal(streams.every((stream) => stream.closed), true)
})

test('server session expiry prevents an older status request from restoring identity', async () => {
  const status = deferred()
  const { manager, events } = authHarness(async () => status.promise)
  const pending = manager.checkAuth()
  await Promise.resolve()
  manager.expireSession()
  status.resolve(response({ data: { authenticated: true, user: { userId: 'old', username: 'old' } } }))
  assert.equal(await pending, false)
  assert.equal(manager.isAuthenticated(), false)
  assert.equal(events.at(-1).type, 'authLogout')
})
