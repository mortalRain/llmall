import assert from 'node:assert/strict'
import test from 'node:test'
import { copilotCommandFailure, copilotOwnerActions, copilotProgress, copilotProposalStatus } from '../src/utils/merchantCopilot.ts'

test('polling continues only for authoritative queued or running analysis', () => {
  assert.deepEqual(copilotProgress('QUEUED'), { text: '分析任务已排队', polling: true, canContinue: false })
  assert.equal(copilotProgress('RUNNING').polling, true)
  assert.deepEqual(copilotProgress('SUCCEEDED'), { text: '经营分析已完成', polling: false, canContinue: true })
  assert.equal(copilotProgress('FAILED').canContinue, false)
  assert.equal(copilotProgress('UNKNOWN').polling, false)
})

test('network failures retain the command while denied and conflicting commands require a fresh read', () => {
  assert.equal(copilotCommandFailure().retrySame, true)
  assert.equal(copilotCommandFailure(503).retrySame, true)
  assert.equal(copilotCommandFailure(403).retrySame, false)
  assert.equal(copilotCommandFailure(409).retrySame, false)
  assert.equal(copilotCommandFailure(422).retrySame, false)
})

test('renders approval only from Java status and separates isolated publication', () => {
  const proposal = { status: 'SIMULATED_APPROVED', canDecide: true }
  assert.equal(copilotProposalStatus(proposal.status), '隔离模拟审批已通过，尚未发布真实营销活动')
  assert.equal(copilotProposalStatus('UNKNOWN'), '请核对审批状态')
  assert.deepEqual(copilotOwnerActions({ stage: 'OWNER_APPROVAL_INTERRUPT', proposal }), [])
  assert.deepEqual(copilotOwnerActions({ stage: 'OWNER_APPROVAL_INTERRUPT',
    proposal: { ...proposal, status: 'WAITING_SIMULATED_REVIEW' } }), ['APPROVE', 'REJECT'])
  const approved = { stage: 'REVALIDATE', proposal }
  assert.deepEqual(copilotOwnerActions(approved), [])
  assert.deepEqual(copilotOwnerActions({ ...approved, isolatedPublicationAvailable: true }), ['RESUME'])
  assert.deepEqual(copilotOwnerActions({ ...approved, isolatedPublicationAvailable: true,
    proposal: { ...proposal, canDecide: false } }), [])
})
