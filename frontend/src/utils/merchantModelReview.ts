import type { MarketingProposal, MarketingReplayRecommendation } from '@/api/merchantAgent'

const hasText = (value: unknown) => typeof value === 'string' && value.trim() !== ''
const textList = (value: unknown) => Array.isArray(value) && value.every(hasText)
const recognizedStrategy = 'STOCK_LIMITED_VOUCHER_PLAN'
const failureStatuses = new Set(['MODEL_OUTPUT_INVALID', 'MODEL_OUTPUT_TRUNCATED', 'MODEL_REVIEW_REQUIRED'])

function isRecommendation(value: MarketingReplayRecommendation | undefined, shopId: string): value is MarketingReplayRecommendation {
  if (!value || value.shopId !== shopId ||
    (value.selectedStrategyType !== null && value.selectedStrategyType !== recognizedStrategy)) return false
  const effect = value.expectedEffect
  return [value.diagnosisSummary, value.rationale, value.uncertainty].every(hasText) &&
    [value.evidenceRefs, value.riskAnalysis, value.assumptions, value.recommendedActions].every(textList) &&
    value.evidenceRefs.length > 0 && effect?.kind === 'MODEL_GUESS' && effect.metric === 'INCREMENTAL_ORDERS' &&
    effect.validationStatus === 'UNVERIFIED' && effect.low === null && effect.high === null
}

const safeCode = (value: unknown) => typeof value === 'string' && /^[A-Z][A-Z0-9_]{0,95}$/.test(value) ? value : undefined

export function marketingModelReview(proposal: MarketingProposal) {
  const decision = proposal.content.modelDecision
  if (decision === undefined) return null

  const replayed = decision?.provenance === 'REPLAY' && decision.status === 'MODEL_REPLAYED'
  const recommendation = replayed && isRecommendation(decision.proposal, proposal.shopId) ? decision.proposal : undefined
  const status = recommendation ? 'MODEL_REPLAYED'
    : decision?.provenance === 'REPLAY' && failureStatuses.has(decision.status)
      ? decision.status
      : 'MODEL_OUTPUT_INVALID'
  const javaStatus = safeCode(proposal.content.javaModelValidationStatus)

  return {
    status,
    proposal: recommendation,
    reason: decision?.provenance === 'REPLAY' ? safeCode(decision.reason) : undefined,
    javaStatus,
    allowActions: recommendation?.selectedStrategyType === recognizedStrategy && javaStatus === 'PASS',
  }
}
