import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { gzipSync } from 'node:zlib'
import test from 'node:test'
import { readPublishedMarketingEvidence } from '../src/utils/marketingEvidence.ts'

function fixture(payload) {
  const raw = Buffer.from(JSON.stringify(payload))
  return {
    encoding: 'gzip-base64', payload: gzipSync(raw).toString('base64'),
    projectionSha256: createHash('sha256').update(raw).digest('hex'),
  }
}

test('published signal appears on its own store before proposal generation', async () => {
  const store = { shopId: '101', status: 'NO_PROPOSAL' }
  const businessSignal = { binding: { shopId: '101' }, signals: [{ signalCode: 'STABLE_OPERATIONS', evidenceRefs: [] }] }
  const [row] = await readPublishedMarketingEvidence(fixture({
    stores: [store], businessSignals: { contractVersion: 'business-signal-contract.v1', stores: [businessSignal] },
  }))
  assert.deepEqual(row.businessSignal, businessSignal)
})

test('old reports read and cross-store extension fails closed', async () => {
  const stores = [{ shopId: '101' }]
  assert.deepEqual(await readPublishedMarketingEvidence(fixture({ stores })), stores)
  await assert.rejects(readPublishedMarketingEvidence(fixture({
    stores, businessSignals: { contractVersion: 'business-signal-contract.v1', stores: [{ binding: { shopId: '202' } }] },
  })), /BUSINESS_SIGNAL_BINDING_MISMATCH/)
})
