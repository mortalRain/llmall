import http, { get, post } from '@/api/http'

export const MARKETING_FIXTURE = 'NEXT53-SYNTHETIC-V1'

export interface PublishedMarketingEvidence {
  encoding: 'gzip-base64'
  payload: string
  projectionSha256: string
  manifest: {
    version: string
    baseReportSha256: string
    wp9SnapshotHashes: Record<string, string>
    wp10MetricsHashes: Record<string, string>
    source: {
      fixtureVersion: string
      asOf?: string
      datasetHash: string
      previousWindowStart: string
      previousWindowEnd: string
      windowStart: string
      windowEnd: string
      timezone: string
      coverage: Record<string, string>
    }
  }
}

export interface PublishedBusinessSignal {
  binding: { shopId: string; contractVersion: string; calculationVersion: string }
  signalSetHash: string
  dataStatus: string
  cohort?: { proof: { knownOldCustomerCount: number; windows: Record<'previous' | 'current', { activeOldCustomers: number; repeatOldCustomers: number }> } } | null
  signals: Array<{ signalCode: string; severity: string; evidenceRefs: string[] }>
  comparisons: { paymentConversionBps: [number, number]; paidDiscountExposureBps: [number, number] } | null
  cohortStatus: string
}

export interface MarketingStoreEvidence {
  businessSignal?: PublishedBusinessSignal
  shopId: string
  status: string
  diagnosis: Record<string, unknown> | null
  wp9Snapshot: Record<string, unknown> | null
  wp10Metrics: Record<string, unknown> | null
  qualityEvaluation: { result_status?: string } | null
}

export interface MarketingAuditEvent {
  eventType: string
  actorRole: string
  actorUserId: string | null
  createdAt: string
  details: Record<string, unknown>
}

export interface MarketingReplayRecommendation {
  shopId: string
  selectedStrategyType: string | null
  diagnosisSummary: string
  rationale: string
  evidenceRefs: string[]
  expectedEffect: {
    kind: 'MODEL_GUESS'
    metric: 'INCREMENTAL_ORDERS'
    low: null
    high: null
    validationStatus: 'UNVERIFIED'
  }
  riskAnalysis: string[]
  assumptions: string[]
  recommendedActions: string[]
  uncertainty: string
}

export interface MarketingModelDecision {
  status: string
  provenance: 'REPLAY'
  requestId?: string
  reason?: string
  proposal?: MarketingReplayRecommendation
}

export interface MarketingProposal {
  proposalId: string
  shopId: string
  version: number
  status: string
  amountCents: number
  canDecide: boolean
  content: {
    status?: string
    eligibilityGuard?: { eligible: boolean; decision: string }
    businessAdvice?: { signalCode: string; action: string; evidenceRefs: string[] } | null
    businessSignals?: { cohortStatus: string; comparisons: { paymentConversionBps: number[]; paidDiscountExposureBps: number[] } | null }
    strategy?: Record<string, unknown>
    budget?: Record<string, unknown>
    snapshot?: Record<string, unknown> | null
    wp10Metrics?: Record<string, unknown> | null
    qualityEvaluation?: { result_status?: string } | null
    modelDecision?: MarketingModelDecision | null
    javaModelValidationStatus?: string
  }
  audit: MarketingAuditEvent[]
}

export interface MarketingPortfolio {
  status: string
  portfolioId?: string
  portfolioBudgetCents?: number | null
  reservedCents?: number | null
  proposals: MarketingProposal[]
}

export type MarketingDecision = { version: number; decision: 'APPROVE' | 'REJECT'; reason?: string; acknowledged: true }

export interface SyntheticCampaign {
  proposalId: string
  voucherId: string
  campaignId?: string
  taskBinding?: { taskId: string; runId: string; reportId: string; ownerDecisionId: string }
  startsAt: string
  endsAt: string
  status: 'SYNTHETIC_CAMPAIGN_PUBLISHED'
}

export interface SyntheticCampaignReport extends SyntheticCampaign {
  shopId: string
  reviewId?: string
  observedAt: string
  effectStatus: 'OBSERVATIONAL_ONLY'
  evidence: Array<{ id: string; metric: string; source: string; value: number }>
  findings: Array<{ kind: 'OBSERVED_FACT'; statement: string; evidenceIds: string[] }>
  limitations: string[]
  trace: string[]
}

export interface MerchantShop {
  shopId: string
  name: string
}

export interface Evidence {
  id: string
  shop_id: string
  source: string
  metric: string
  status: 'AVAILABLE' | 'PARTIAL' | 'UNAVAILABLE'
  value: string | number | null
  unit: 'COUNT' | 'CNY_FEN' | 'TEXT'
  note: string
}

export interface Report {
  start: string
  end: string
  shops: Array<{ shop_id: string; shop_name: string; items: Evidence[] }>
  findings: Array<{ shop_id: string; issue: string; possible_cause: string; action: string; evidence_ids: string[]; comparison_shop_id?: string | null }>
  limitations: string[]
  coverage_warnings?: Array<{shop_id: string; metric: string; status: 'PARTIAL' | 'UNAVAILABLE'; evidence_id: string}>
  question?: string
  intent?: { focus: string[]; window: 'PREVIOUS_SEVEN_DAYS'; store_count: number }
  plan?: { summary: string[]; domains: string[]; tool_calls: number }
  model_usage?: { model: string; requests: number; source: 'MOCK_ESTIMATE' | 'PROVIDER_USAGE' }
  marketingEvidence?: PublishedMarketingEvidence
  financialEvidence?: {
    contractVersion: string
    scope: string
    taskId: string
    financialEvidenceBundleHash: string
    shopIds: string[]
  }
}

export interface MerchantTask {
  taskId: string
  state: string
  createdAt: string
  report: Report | null
}

export const merchantAgent = {
  shops: () => http.get<MerchantShop[]>('/merchant-agent/shops').then(r => r.data),
  list: () => http.get<MerchantTask[]>('/merchant-agent/tasks').then(r => r.data),
  task: (task: string) => http.get<MerchantTask>('/merchant-agent/tasks/' + encodeURIComponent(task)).then(r => r.data),
  submit: (shopIds: string[], question: string, key: string, userId: string, marketingFixture?: typeof MARKETING_FIXTURE) =>
    post<MerchantTask>('/merchant-agent/tasks', { shopIds, question, marketingFixture }, commandOptions(userId, key)),
  cancel: (task: string) => http.post('/merchant-agent/tasks/' + encodeURIComponent(task) + '/cancel'),
}

const taskProposals = (taskId: string) => `/merchant-agent/tasks/${encodeURIComponent(taskId)}/proposals`
const proposalCommand = (id: string, command: 'decision' | 'simulate' | 'synthetic-campaign') =>
  `/merchant-agent/proposals/${encodeURIComponent(id)}/${command}`
const commandOptions = (userId: string, key: string) => ({ expectedUserId: userId, headers: { 'Idempotency-Key': key } })

export const merchantMarketing = {
  read: (taskId: string, userId: string) => get<MarketingPortfolio>(taskProposals(taskId), { expectedUserId: userId }),
  generate: (taskId: string, userId: string, key: string) =>
    post<MarketingPortfolio>(taskProposals(taskId), {}, commandOptions(userId, key)),
  decide: (id: string, body: MarketingDecision, userId: string, key: string) =>
    post<MarketingPortfolio>(proposalCommand(id, 'decision'), body, commandOptions(userId, key)),
  simulate: (id: string, body: { version: number }, userId: string, key: string) =>
    post<MarketingPortfolio>(proposalCommand(id, 'simulate'), body, commandOptions(userId, key)),
  publishCampaign: (id: string, version: number, userId: string) =>
    post<SyntheticCampaign>(proposalCommand(id, 'synthetic-campaign'), { version }, { expectedUserId: userId }),
  campaignResults: (id: string, userId: string) =>
    get<SyntheticCampaignReport>(proposalCommand(id, 'synthetic-campaign'), { expectedUserId: userId }),
}

export function newIdempotencyKey(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  let millis = BigInt(Date.now())
  for (let index = 5; index >= 0; index--) {
    bytes[index] = Number(millis & 255n)
    millis >>= 8n
  }
  bytes[6] = (bytes[6] ?? 0) & 15 | 112
  bytes[8] = (bytes[8] ?? 0) & 63 | 128
  const hex = Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0,8), hex.slice(8,12), hex.slice(12,16), hex.slice(16,20), hex.slice(20)].join('-')
}

export type MerchantReviewAction = 'CONFIRM_ISSUE' | 'DISPUTE_FINDING' | 'REQUEST_EVIDENCE' | 'DEFER_REVIEW'
export interface MerchantReviewCommand {
  signalCode: string
  signalHash: string
  reportHash: string
  reviewAction: MerchantReviewAction
  reviewComment: string
}
export interface MerchantReviewRecord extends MerchantReviewCommand {
  reviewId: string
  shopId: string
  taskId: string
  checkpointId: string
  signalContractVersion: string
  reviewerId: string
  evidenceRefs: string[]
  createdAt: string
  updatedAt: string
  idempotencyKey: string
  reviewVersion: number
  result: 'RECORDED'
}
interface MerchantReviewView {
  canReview: boolean
  source: { reportHash: string; checkpointId: string; generationId: string }
  history: MerchantReviewRecord[]
  current: MerchantReviewRecord[]
  nextCursor: string | null
}
export interface StrategyFitPreview {
  previewId: string
  reportHash: string
  checkpointId: string
  signalHash: string
  signalCode: string
  reviewId: string | null
  reviewVersion: number | null
  decisionState: string
  strategyCode: string | null
  strategyCatalogVersion: string
  strategyRuleVersion: string
  matchStatus: string
  mayEvaluateStrategyFit: boolean
  evidenceRefs: string[]
  matchedConditions: string[]
  unmetConditions: string[]
  riskReasons: string[]
  budgetEligibility: { eligible: boolean; policyVersion: string; reason: string }
  explanation: string
}

type PlanFact = { status: string; value: unknown; evidenceRef: string }
export interface MerchantActionPlan {
  planId: string
  planHash: string
  actionType: string
  actionTitle: string
  businessProblem: string
  reportHash: string
  checkpointId: string
  signalHash: string
  evidenceRefs: string[]
  actionSteps: string[]
  requiredEvidence: string[]
  expectedObservation: string
  riskReasons: string[]
  stopConditions: string[]
  observations: Array<{metric: string; previous: PlanFact; current: PlanFact}>
  sampleGate?: { previousPaid: number | null; currentPaid: number | null; minimumPerWindow: number }
  budgetImpact: 'ZERO_SPEND'
  executionMode: 'MANUAL_REVIEW_ONLY'
  catalogVersion: string
  ruleVersion: string
}
export interface ActionPlanOutcome {
  signalCode: string
  signalHash: string
  reportHash: string
  checkpointId: string
  reviewId: string | null
  reviewVersion: number | null
  decisionState: string
  status: string
  actionType: string | null
  plan: MerchantActionPlan | null
  explanation?: string
}

export interface DiscountResearch {
  taskId: string
  shopId: string
  reportHash?: string
  checkpointId?: string
  reviewId?: string | null
  status: string
  assessment?: {
    status: string
    effectEvidenceStatus: string
    minimumPaidPerWindow?: number
    metrics: Record<string, Record<string, number | null>> | null
    issues: string[]
    uncertainties?: string[]
  }
  ledger?: {
    previousWindow: string[]
    currentWindow: string[]
    reconciliationStatus: string
    ledgerHash: string
  } | null
  qualification?: { reviewState: string; qualificationHash: string }
}

export interface DiscountStrategy {
  binding?: { taskId: string; shopId: string; reportHash: string; checkpointId: string; reviewId: string | null }
  eligibility?: { status: string; reviewState: string; unmetConditions: string[] }
  recommendedAction?: string
  support?: string
  refundRisk?: string
  costDataStatus?: string
  profitabilityEvidenceStatus?: string
  holdoutStatus?: string
  decisionHash?: string
  designOptions?: { action: string; available: boolean; missing: string[] }[]
  impactMetrics?: string[]
}

export interface DiscountShadowDecision {
  taskId: string; shopId: string; reportHash: string; checkpointId: string; reviewId: string | null
  strategyCode: string; guardrailDecision: string; downstreamEligibility: string; decisionHash: string
  executionAllowed: false
}

export interface ContributionRatio { status:string; numerator:number|null; denominator:number }
export interface ContributionWindow {
  dates: string[]
  paidOrderCount: number
  sampleStatus: string
  cogsCoverageStatus: string
  evidenceStatus: string
  refundReconciliationStatus: string
  contributionMarginRate: ContributionRatio
  refundRate: ContributionRatio
  contributionPerPaidOrder: ContributionRatio
  [field:string]: unknown
}
export interface MerchantContributionReadModel {
  publicationId?: string
  financialEvidenceBundleHash?: string
  lineAllocationHash?: string
  contributionStatus?: string
  reason?: string
  contractVersion: string
  scope: string
  taskId: string
  shopId: string
  historical: boolean
  reportVersion: number
  reviewVersion: number
  reportHash: string
  checkpointId: string
  ledgerHash: string
  sourceLedgerReportHash: string
  sourceLedgerCheckpointId: string
  previousWindow: ContributionWindow
  currentWindow: ContributionWindow
  insight: string
}

const reviewPath = (task: string, shop: string) =>
  '/merchant-agent/tasks/' + encodeURIComponent(task) + '/reviews/' + encodeURIComponent(shop)

export const merchantReview = {
  contribution: (task:string, shop:string, actor:string, historical:boolean) =>
    get<MerchantContributionReadModel>(reviewPath(task,shop)+'/contribution', { expectedUserId:actor, params:{historical} }),
  discountShadow: (task: string, shop: string, actor: string) =>
    get<{status: string; decisions: DiscountShadowDecision[]}>(reviewPath(task,shop) + '/discount-shadow', { expectedUserId: actor }),
  discountStrategy: (task: string, shop: string, actor: string) =>
    get<DiscountStrategy>(reviewPath(task,shop) + '/discount-strategy', { expectedUserId: actor }),
  discountResearch: (task: string, shop: string, actor: string) =>
    get<DiscountResearch>(reviewPath(task,shop) + '/discount-research', { expectedUserId: actor }),
  actionPlans: (task: string, shop: string, actor: string, before?: {signalCode: string; reviewVersion: number}) =>
    get<{contractVersion: string; taskId: string; shopId: string; view: string; outcomes: ActionPlanOutcome[]}>(
      reviewPath(task,shop)+'/action-plans', { expectedUserId: actor, params: before }),
  preview: (task: string, shop: string, actor: string) =>
    get<{ contractVersion: string; status: string; taskId?: string; shopId?: string; previews: StrategyFitPreview[] }>(
      reviewPath(task,shop) + '/preview', { expectedUserId: actor }),
  read: (task: string, shop: string, actor: string, before?: string) =>
    get<MerchantReviewView>(reviewPath(task, shop), { expectedUserId: actor, params: { before } }),
  submit: (task: string, shop: string, body: MerchantReviewCommand, actor: string, key: string) =>
    post<MerchantReviewRecord>(reviewPath(task, shop), body, commandOptions(actor,key)),
}
