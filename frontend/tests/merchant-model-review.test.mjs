import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import ts from 'typescript'

const source = readFileSync(new URL('../src/utils/merchantModelReview.ts', import.meta.url), 'utf8')
const compiled = ts.transpile(source, { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ESNext })
const { marketingModelReview } = await import('data:text/javascript;base64,' + Buffer.from(compiled).toString('base64'))

const recommendation = {
  shopId: '101',
  selectedStrategyType: 'STOCK_LIMITED_VOUCHER_PLAN',
  diagnosisSummary: 'GROWTH_OPPORTUNITY',
  rationale: 'VALIDATE_WITH_BOUNDED_EXPOSURE',
  evidenceRefs: ['ev_current_paid_orders'],
  expectedEffect: { kind: 'MODEL_GUESS', metric: 'INCREMENTAL_ORDERS', low: null, high: null, validationStatus: 'UNVERIFIED' },
  riskAnalysis: ['MONITOR_REFUNDS'],
  assumptions: ['SYNTHETIC_FIXTURE'],
  recommendedActions: ['REVIEW_RETURN_RATE'],
  uncertainty: 'NO_CAUSAL_PROOF',
}
const replay = { status: 'MODEL_REPLAYED', provenance: 'REPLAY', requestId: 'r1', proposal: recommendation }
const proposal = (modelDecision, javaModelValidationStatus, audit = []) => ({
  shopId: '101',
  content: { modelDecision, javaModelValidationStatus },
  audit,
})

test('NEXT53 historical decisions retain their controls without assigning model provenance', () => {
  assert.equal(marketingModelReview(proposal(undefined)), null)
})

test('replay success retains same-shop evidence and only explicit Java PASS enables actions', () => {
  const verified = marketingModelReview(proposal(replay, 'PASS'))
  assert.equal(verified.status, 'MODEL_REPLAYED')
  assert.equal(verified.allowActions, true)
  assert.deepEqual(verified.proposal.evidenceRefs, recommendation.evidenceRefs)
  const approval = { eventType: 'SIMULATED_APPROVED', details: { validation: { javaDecisionValidationStatus: 'PASS' } } }
  for (const javaStatus of [undefined, 'BLOCKED', false]) {
    assert.equal(marketingModelReview(proposal(replay, javaStatus, [approval])).allowActions, false)
  }
})

test('actions fail closed on malformed, live, mismatched-store, and non-voucher output', () => {
  for (const modelDecision of [
    null,
    { ...replay, status: 'MODEL_LIVE_GENERATED', provenance: 'DEEPSEEK' },
    { ...replay, status: 'MODEL_LIVE_GENERATED' },
    { ...replay, provenance: 'DEEPSEEK' },
    { ...replay, proposal: undefined },
    { ...replay, proposal: { ...recommendation, shopId: '202' } },
    { ...replay, proposal: { ...recommendation, evidenceRefs: [] } },
    { ...replay, proposal: { ...recommendation, evidenceRefs: 'ev_current_paid_orders' } },
    { ...replay, proposal: { ...recommendation, expectedEffect: 'UNVERIFIED' } },
    { ...replay, proposal: { ...recommendation, expectedEffect: { ...recommendation.expectedEffect, low: 10, high: 1 } } },
    { ...replay, proposal: { ...recommendation, selectedStrategyType: null } },
  ]) {
    const review = marketingModelReview(proposal(modelDecision, 'PASS'))
    assert.equal(review.allowActions, false)
    assert.notEqual(review.status, 'MODEL_LIVE_GENERATED')
  }
})

test('model rejection explains the status and never surfaces an accompanying recommendation', () => {
  const blocked = marketingModelReview(proposal({ ...replay, status: 'MODEL_OUTPUT_INVALID', reason: 'EVIDENCE_REF_UNKNOWN' }, 'PASS'))
  assert.equal(blocked.allowActions, false)
  assert.equal(blocked.status, 'MODEL_OUTPUT_INVALID')
  assert.equal(blocked.reason, 'EVIDENCE_REF_UNKNOWN')
  assert.equal(blocked.proposal, undefined)
})

test('an abstaining replay remains visible without enabling an action', () => {
  const review = marketingModelReview(proposal({
    ...replay, proposal: { ...recommendation, selectedStrategyType: null },
  }, 'PASS'))
  assert.equal(review.status, 'MODEL_REPLAYED')
  assert.equal(review.proposal.selectedStrategyType, null)
  assert.equal(review.allowActions, false)
})
