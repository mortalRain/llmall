import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { beforeEach, test } from 'node:test'
import { createHash } from 'node:crypto'
import { gzipSync } from 'node:zlib'
import ts from 'typescript'

async function importModule(path) {
  const source = readFileSync(new URL(path, import.meta.url), 'utf8')
  const compiled = ts.transpile(source, { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ESNext })
  return import('data:text/javascript;base64,' + Buffer.from(compiled).toString('base64'))
}

const session = await importModule('../src/utils/session.ts')
const { readPublishedMarketingEvidence } = await importModule('../src/utils/marketingEvidence.ts')

function memoryStorage() {
  const data = new Map()
  return { getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key) }
}

beforeEach(() => {
  globalThis.sessionStorage = memoryStorage()
  globalThis.window = { localStorage: memoryStorage() }
  session.saveUser({ userId: '11' })
})

const scope = { taskId: '1', target: '2', action: 'REJECT', version: 3 }
const body = { version: 3, decision: 'REJECT', reason: '模拟选择保留预算', acknowledged: true }
const key = '00000000-0000-7000-8000-000000000001'
const prepare = (values = scope, payload = body) =>
  session.prepareMarketingCommand('11', values, payload, () => key)

test('marketing command restores the bounded explicit rejection reason and reuses its UUIDv7 after refresh', async () => {
  const pending = await prepare()
  assert.equal(pending.key, key)
  assert.deepEqual(session.readMarketingCommand('11'), pending)
  assert.equal(session.readMarketingCommand('11').rejectionReason, body.reason)
  assert.equal(JSON.stringify(pending).includes('acknowledged'), false)
  const replay = await session.prepareMarketingCommand('11', scope, body, () => assert.fail('must reuse key'))
  assert.equal(replay.key, key)
  session.finishMarketingCommand(pending)
  assert.equal(session.readMarketingCommand('11'), null)
})

test('marketing storage never copies arbitrary request fields and rejects invalid recovery text', async () => {
  await assert.rejects(prepare(scope, { ...body, reason: 'a'.repeat(401) }), /INVALID_SIMULATION_REJECTION_REASON/)
  await assert.rejects(prepare(scope, { ...body, reason: 'reject\nreason' }), /INVALID_SIMULATION_REJECTION_REASON/)
  const pending = await prepare(scope, { ...body, password: 'hidden-password', token: 'hidden-token' })
  assert.doesNotMatch(JSON.stringify(pending), /hidden-password|hidden-token|acknowledged/)
})

test('marketing command rejects a changed body, decision, task or proposal while a request is pending', async () => {
  await prepare()
  await assert.rejects(prepare(scope, { ...body, reason: '不同理由' }), /PENDING_MARKETING_COMMAND/)
  for (const changed of [{ action: 'APPROVE' }, { target: '3' }, { taskId: '4' }, { version: 4 }]) {
    await assert.rejects(prepare({ ...scope, ...changed }), /PENDING_MARKETING_COMMAND/)
  }
  assert.equal(session.readMarketingCommand('11').key, key)
})

test('marketing storage is cleared by account switch and logout', async () => {
  await prepare()
  assert.equal(session.readMarketingCommand('22'), null)
  session.saveUser({ userId: '22' })
  assert.equal(session.readMarketingCommand('11'), null)
  session.saveUser({ userId: '11' })
  await prepare()
  session.clearSession()
  assert.equal(session.readMarketingCommand('11'), null)
  await assert.rejects(prepare(), /MARKETING_SESSION_CHANGED/)
})

test('marketing command fails closed when browser storage cannot write', async () => {
  globalThis.sessionStorage.setItem = () => { throw new Error('storage blocked') }
  await assert.rejects(prepare(), /MARKETING_STORAGE_UNAVAILABLE/)
})

test('marketing command fails closed on silent storage write failure', async () => {
  globalThis.sessionStorage.setItem = () => {}
  await assert.rejects(prepare(), /MARKETING_STORAGE_UNAVAILABLE/)
})

test('legacy analysis fingerprint stays compatible and fixture command hashes differently', async () => {
  const legacy = await session.analysisFingerprint(['1', '2'], '测试')
  const expected = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify({ shopIds: ['1', '2'], question: '测试' })))
  assert.equal(legacy, Buffer.from(expected).toString('hex'))
  assert.notEqual(await session.analysisFingerprint(['1', '2'], '测试', 'NEXT53-SYNTHETIC-V1'), legacy)
})

function gzipEvidence(value) {
  const body = JSON.stringify(value)
  return { encoding: 'gzip-base64', payload: gzipSync(body).toString('base64'), projectionSha256: createHash('sha256').update(body).digest('hex') }
}

test('published marketing evidence decodes the bounded projection and rejects an invalid digest', async () => {
  const stores = [{ shopId: '2', status: 'COLLECT_EVIDENCE' }]
  const extension = gzipEvidence({ stores })
  assert.deepEqual(await readPublishedMarketingEvidence(extension), stores)
  await assert.rejects(readPublishedMarketingEvidence({ ...extension, projectionSha256: '0'.repeat(64) }), /MARKETING_EVIDENCE_HASH/)
})

test('published marketing evidence rejects a projection above the expanded limit', async () => {
  await assert.rejects(readPublishedMarketingEvidence(gzipEvidence({ stores: [], padding: 'a'.repeat(2_000_000) })), /MARKETING_EVIDENCE_SIZE/)
})

test('a reloaded conversation restores its exact unconfirmed operation and UUID', () => {
  const binding = { proposalId: '01234567-1234-4123-8123-012345678902', proposalVersion: 2,
    proposalContentHash: 'a'.repeat(64) }
  const command = { messageId: '01234567-1234-7123-8123-012345678901', action: 'REJECT', binding,
    reason: '检查门店预算后再安排活动' }
  session.rememberCopilotCommand('11', 'conversation-a', command)
  assert.throws(() => session.rememberCopilotCommand('11', 'conversation-a', { ...command,
    binding: { ...binding, proposalVersion: 3 } }), /COPILOT_COMMAND_PENDING/)
  assert.deepEqual(session.readCopilotCommand('11', 'conversation-a'), command)
  assert.equal(session.readCopilotCommand('11', 'conversation-b'), null)
  assert.equal(session.readCopilotCommand('22', 'conversation-a'), null)
  session.finishCopilotCommand('11', 'conversation-a', command.messageId)
  assert.equal(session.readCopilotCommand('11', 'conversation-a'), null)
})

test('an unconfirmed operation cannot be overwritten and is cleared when the account changes', () => {
  const command = { messageId: '01234567-1234-7123-8123-012345678901', text: '继续分析本周经营' }
  session.rememberCopilotCommand('11', 'conversation-a', command)
  assert.throws(() => session.rememberCopilotCommand('11', 'conversation-a', { ...command, text: '改变未确认消息' }))
  assert.deepEqual(session.readCopilotCommand('11', 'conversation-a'), command)
  session.saveUser({ userId: '22' })
  assert.equal(session.readCopilotCommand('11', 'conversation-a'), null)
})
