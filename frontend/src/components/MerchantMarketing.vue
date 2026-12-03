<script setup lang="ts">
import MerchantReviewWorkbench from './MerchantReviewWorkbench.vue'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { isAxiosError } from 'axios'
import { merchantMarketing, newIdempotencyKey } from '@/api/merchantAgent'
import type { MarketingDecision, MarketingPortfolio, MarketingProposal, MarketingStoreEvidence, Report } from '@/api/merchantAgent'
import type { SyntheticCampaign, SyntheticCampaignReport } from '@/api/merchantAgent'
import { readPublishedMarketingEvidence } from '@/utils/marketingEvidence'
import { marketingModelReview } from '@/utils/merchantModelReview'
import { finishMarketingCommand, getStoredUser, prepareMarketingCommand, readMarketingCommand } from '@/utils/session'
import type { MarketingCommandScope, PendingMarketingCommand } from '@/utils/session'

const props = defineProps<{ taskId: string; report?: Report; userId: string; readOnly?: boolean }>()
const portfolio = ref<MarketingPortfolio | null>(null)
const evidence = ref<MarketingStoreEvidence[]>([])
const pending = ref(props.readOnly ? null : readMarketingCommand(props.userId))
const acknowledged = ref(false)
const decision = ref<'APPROVE' | 'REJECT' | null>(null)
const target = ref('')
const reason = ref('')
const busy = ref(false)
const reading = ref(false)
const evidenceError = ref(false)
const error = ref('')
const campaignsEnabled = import.meta.env.VITE_NEXT56_ISOLATED_CAMPAIGN === 'true'
const campaigns = ref<Record<string, SyntheticCampaign>>({})
const campaignReports = ref<Record<string, SyntheticCampaignReport>>({})
let active = true
const authenticated = () => active && props.userId === getStoredUser()?.userId
const extension = computed(() => props.report?.marketingEvidence)
const source = computed(() => extension.value?.manifest.source)
const proposals = computed(() => portfolio.value?.proposals ?? [])
const proposalCards = computed(() => proposals.value.map(proposal => ({ proposal, review: marketingModelReview(proposal) })))
const remaining = computed(() => {
  const cap = portfolio.value?.portfolioBudgetCents
  const reserved = portfolio.value?.reservedCents
  return cap == null || reserved == null ? null : cap - reserved
})
const labels: Record<string, string> = {
  LEGACY_SIGNAL_EXTENSION_UNAVAILABLE: '历史报告缺少双窗口业务信号，无法生成新提案',
  REVIEW_REQUIRED: '需要人工复核',
  PAYMENT_CONVERSION_DECLINE: '支付转化下降', PAYMENT_FUNNEL_REVIEW: '检查下单到支付的漏斗',
  EXCESSIVE_DISCOUNT_COST: '优惠成本异常', DISCOUNT_COST_REVIEW: '复核优惠成本，暂停扩大优惠',
  OLD_CUSTOMER_REPEAT_DECLINE: '历史老客复购下降', REPURCHASE_REVIEW: '复核老客回访与复购',
  TRAFFIC_UP_NET_RECEIPTS_DOWN: '客流上升、净收款下降', NET_RECEIPTS_REVIEW: '复核退款和优惠明细',
  INSUFFICIENT_EVIDENCE: '统计证据不足',
  ELIGIBLE: '可进入资格评估', COLLECT_EVIDENCE: '待收集证据', DATA_REPAIR: '待修复数据',
  NO_PROPOSAL: '暂无营销机会', NOT_SUPPORTED: '当前配置合同不支持', REPLAN_REQUIRED: '预算不足，需调整方案',
  WAITING_SIMULATED_REVIEW: '待模拟审批', SIMULATED_APPROVED: '模拟已批准',
  SIMULATED_REJECTED: '模拟已驳回', SIMULATED_EXECUTION_RECORDED: '模拟执行已记录',
  NOT_GENERATED: '待生成', SIMULATION_ONLY: '仅模拟', NOT_VERIFIED: '待核验', BLOCKED: '阻断',
  STABLE_OPERATIONS: '经营稳定',
  CAPPED_GROWTH_VALIDATION: '限额验证增长机会', CAPPED_DEMAND_VALIDATION: '限额验证门店需求',
  REFUND_RISK_GOVERNANCE: '治理退款风险', PRODUCT_STRUCTURE_REVIEW: '复核商品结构',
  STOCK_LIMITED_VOUCHER_PLAN: '限量优惠券方案', WITHIN_SIMULATED_CEILING_NOT_APPROVED: '符合模拟预算上限',
  NOT_SELECTED: '未进入预算分配', NOT_VERIFIED_NO_DRAFT_COST: '草案成本待核验',
  MODEL_REPLAYED: '离线回放策略建议', MODEL_OUTPUT_INVALID: '模型输出未通过校验',
  MODEL_OUTPUT_TRUNCATED: '离线响应截断', MODEL_REVIEW_REQUIRED: '模型结果需要复核',
  REVIEW_TRAFFIC: '审核流量变化', REVIEW_PUBLISHED_TRAFFIC: '审核已发布流量证据',
  REVIEW_ORDER_TREND: '审核订单趋势', REVIEW_REFUNDS: '分析退款情况',
  REVIEW_DISCOUNT_EXPOSURE: '审核优惠敞口', REVIEW_REPEAT_PURCHASE: '审核门店复购',
  REVIEW_PRODUCT_STRUCTURE: '审核商品结构', REVIEW_NET_RECEIPTS: '审核净收入',
  CHECK_TRAFFIC_CONVERSION: '检查流量转化', CHECK_ORDER_FUNNEL: '检查订单漏斗',
  REVIEW_REFUND_CAUSES: '核对退款原因', REVIEW_EXPOSURE_AND_NET_RECEIPTS: '核对优惠敞口与净收入',
  REVIEW_REPEAT_PURCHASE_COHORT: '核对复购人群', REVIEW_PRODUCT_MIX: '核对商品组合',
  REVIEW_NET_RECEIPTS_DRIVERS: '分析净收入影响因素',
  NO_REAL_COLLECTION_TIME: '采集时间待核验', REFUND_RATE_INCREASE: '退款率上升',
  HIGH_REFUND_RATE: '退款率较高', DISCOUNT_EXPOSURE_INCREASE: '优惠敞口增加',
  REDEMPTION_REVIEW_REQUIRED: '券核销需要复核', INSUFFICIENT_SAMPLE: '样本不足',
  OWNER_MANUAL_REVIEW: '门店 OWNER 人工复核', NO_ROI_GUARANTEE: '投资回报待核验',
  NO_AUTOMATIC_EXECUTION: '仅限模拟', NO_CAUSAL_OR_PROFIT_PROOF: '因果关系与利润均待核验',
}
const actions = { GENERATE: '生成模拟提案', APPROVE: '模拟批准', REJECT: '模拟驳回', SIMULATE: '执行 Dry Run' }
const money = (value: unknown) => typeof value === 'number' ? `${value} 分` : '不可用'
const label = (value: unknown) => typeof value === 'string' && value ? labels[value] ?? value : '不可用'
const code = (value: unknown) => typeof value === 'string' && value && labels[value] ? `${labels[value]}（${value}）` : label(value)
const shop = (shopId: string) => props.report?.shops.find(item => item.shop_id === shopId)?.shop_name ?? `门店 ${shopId}`
const published = (shopId: string) => evidence.value.find(item => item.shopId === shopId)
const proposalMetrics = (proposal: MarketingProposal) => proposal.content.wp10Metrics
  ?? (proposal.content.snapshot?.analysisResult as Record<string, unknown> | undefined)?.businessMetrics
const quality = (proposal: MarketingProposal) => {
  const row = published(proposal.shopId)
  return proposal.content.qualityEvaluation?.result_status ?? row?.qualityEvaluation?.result_status ?? row?.diagnosis?.evidenceStatus
}
const pendingHere = computed(() => pending.value?.taskId === props.taskId ? pending.value : null)
const time = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'medium', timeZone: 'Asia/Shanghai' })
const stamp = (iso: string) => { const date = new Date(iso); return Number.isNaN(date.getTime()) ? iso : time.format(date) }

async function refresh() {
  if (reading.value || !authenticated()) return
  reading.value = true
  try {
    const loaded = await merchantMarketing.read(props.taskId, props.userId)
    if (authenticated()) portfolio.value = loaded
  } catch (failure) {
    if (!authenticated()) return
    const status = isAxiosError(failure) ? failure.response?.status : undefined
    if (status === 403 || status === 404) portfolio.value = null
    error.value = status === 403 || status === 404 ? '营销提案不可用或门店授权已变更。' : '暂时无法读取营销提案，请重试。'
  } finally { reading.value = false }
}

function openDecision(id: string, action: 'APPROVE' | 'REJECT') {
  target.value = id
  decision.value = action
  acknowledged.value = false
  reason.value = action === 'REJECT' && pendingHere.value?.target === id ? pendingHere.value.rejectionReason ?? '' : ''
}

function resetDecision() {
  target.value = ''
  decision.value = null
  acknowledged.value = false
  reason.value = ''
}

async function runCommand(scope: MarketingCommandScope, body: MarketingDecision | { version: number } | Record<string, never>) {
  if (!authenticated() || busy.value || props.readOnly) return
  busy.value = true
  error.value = ''
  let command: PendingMarketingCommand | undefined
  try {
    command = await prepareMarketingCommand(props.userId, scope, body, newIdempotencyKey)
    if (!authenticated()) return
    pending.value = command
    const result = await (scope.action === 'GENERATE'
      ? merchantMarketing.generate(props.taskId, props.userId, command.key)
      : scope.action === 'SIMULATE'
        ? merchantMarketing.simulate(scope.target, body as { version: number }, props.userId, command.key)
        : merchantMarketing.decide(scope.target, body as MarketingDecision, props.userId, command.key))
    finishMarketingCommand(command)
    if (authenticated()) {
      pending.value = readMarketingCommand(props.userId)
      portfolio.value = result
      resetDecision()
      if (!['DATA_REPAIR', 'LEGACY_SIGNAL_EXTENSION_UNAVAILABLE'].includes(result.status)) await refresh()
    }
  } catch (failure) {
    if (!authenticated()) return
    const status = isAxiosError(failure) ? failure.response?.status : undefined
    if (command && status && [400, 403, 404, 409, 422].includes(status)) {
      finishMarketingCommand(command)
      pending.value = readMarketingCommand(props.userId)
      resetDecision()
      await refresh()
      const payload: unknown = isAxiosError(failure) ? failure.response?.data : undefined
      const budgetConflict = typeof payload === 'string' ? payload.includes('SIMULATED_BUDGET_INSUFFICIENT')
        : !!payload && typeof payload === 'object' && Object.values(payload).includes('SIMULATED_BUDGET_INSUFFICIENT')
      error.value = budgetConflict ? '组合预算或单店预算不足，操作未占用预算。请查看剩余预算。'
        : status === 409 ? '提案版本或请求状态冲突。请查看最新提案和预算后再操作。'
        : status === 403 || status === 404 ? '操作未获授权或提案不可用。' : '操作未通过请求校验。'
    } else if (failure instanceof Error && failure.message === 'PENDING_MARKETING_COMMAND') {
      pending.value = readMarketingCommand(props.userId)
      error.value = '待确认操作的请求内容不同。请恢复原操作并填写原驳回原因后重试。'
    } else if (failure instanceof Error && failure.message === 'INVALID_SIMULATION_REJECTION_REASON') {
      error.value = '请输入 1–400 字的驳回原因。'
    } else if (!command) {
      error.value = '浏览器无法保存待确认请求。请启用会话存储后再操作。'
    } else {
      error.value = '操作结果未确认。刷新后仍可用原请求编号重试。'
    }
  } finally { busy.value = false }
}

function generate() {
  void runCommand({ taskId: props.taskId, target: props.taskId, action: 'GENERATE' }, {})
}

const eligible = (proposal: MarketingProposal) => proposal.content.eligibilityGuard?.eligible === true

function confirmDecision(proposal: MarketingProposal) {
  const action = decision.value
  if (!action || (action === 'APPROVE' && !eligible(proposal)) || !proposal.canDecide || marketingModelReview(proposal)?.allowActions === false ||
    !acknowledged.value || (action === 'REJECT' && !reason.value.trim())) return
  const prior = pendingHere.value
  const version = prior?.target === proposal.proposalId && prior.action === action ? prior.version ?? proposal.version : proposal.version
  const body: MarketingDecision = { version, decision: action, ...(action === 'REJECT' ? { reason: reason.value.trim() } : {}), acknowledged: true }
  void runCommand({ taskId: props.taskId, target: proposal.proposalId, action, version }, body)
}

function simulate(proposal: MarketingProposal) {
  if (!eligible(proposal) || !proposal.canDecide || marketingModelReview(proposal)?.allowActions === false) return
  const prior = pendingHere.value
  const version = prior?.target === proposal.proposalId && prior.action === 'SIMULATE' ? prior.version ?? proposal.version : proposal.version
  void runCommand({ taskId: props.taskId, target: proposal.proposalId, action: 'SIMULATE', version }, { version })
}

function retry(proposal: MarketingProposal) {
  const action = pendingHere.value?.action
  if (action === 'SIMULATE') simulate(proposal)
  if (action === 'APPROVE' || action === 'REJECT') openDecision(proposal.proposalId, action)
}

async function loadCampaign(proposal: MarketingProposal, publish: boolean) {
  if (!campaignsEnabled || !authenticated() || busy.value || props.readOnly || !proposal.canDecide ||
    proposal.status !== 'SIMULATED_EXECUTION_RECORDED') return
  busy.value = true
  error.value = ''
  const id = proposal.proposalId
  try {
    const campaign = publish
      ? await merchantMarketing.publishCampaign(id, proposal.version, props.userId)
      : await merchantMarketing.campaignResults(id, props.userId)
    if (!authenticated()) return
    if (campaign.proposalId !== id || (campaign.taskBinding && campaign.taskBinding.taskId !== props.taskId)
      || ('shopId' in campaign && campaign.shopId !== proposal.shopId)) {
      throw new Error('CAMPAIGN_SCOPE_MISMATCH')
    }
    campaigns.value[id] = campaign
    if ('findings' in campaign) campaignReports.value[id] = campaign as SyntheticCampaignReport
  } catch (failure) {
    if (!authenticated()) return
    const status = isAxiosError(failure) ? failure.response?.status : undefined
    if (status === 403 || status === 404) {
      delete campaigns.value[id]
      delete campaignReports.value[id]
    }
    error.value = status === 403 || status === 404 ? '活动尚未发布或当前无权访问。' : '活动结果暂不可用，可以重试。'
  } finally { busy.value = false }
}

onMounted(() => {
  void refresh()
  const publishedExtension = extension.value
  if (publishedExtension) void readPublishedMarketingEvidence(publishedExtension).then(rows => {
    if (authenticated()) evidence.value = rows
  }).catch(() => { if (authenticated()) evidenceError.value = true })
})
onUnmounted(() => { active = false })
</script>

<template>
  <section class="marketing" aria-labelledby="merchant-marketing">
    <h2 id="merchant-marketing">营销提案与模拟审批</h2>
    <aside class="simulation-notice">
      <strong>SYNTHETIC / ISOLATED / SIMULATION_ONLY</strong>
      <p v-if="campaignsEnabled">模拟活动券只在隔离合成交易环境使用。复盘显示领取、支付、核销与退款的观察数据。</p>
      <p v-else>仅使用隔离合成数据。效果及收益待核验。</p>
    </aside>
    <p v-if="error" class="feedback" role="alert">{{ error }}</p>
    <p v-if="pendingHere" role="status">有待确认操作：{{ actions[pendingHere.action] }}。请重试原操作，系统将沿用原请求编号。</p>
    <p v-else-if="pending" role="status">其他分析任务有待确认的营销操作。请从分析历史返回该任务重试。</p>

    <section v-if="source" aria-labelledby="published-marketing-evidence">
      <h3 id="published-marketing-evidence">已发布双窗口证据</h3>
      <p>上期 {{ source.previousWindowStart }} 至 {{ source.previousWindowEnd }} · 本期 {{ source.windowStart }} 至 {{ source.windowEnd }}（{{ source.timezone }}，结束日不计）</p>
      <details>
        <summary>报告与数据集摘要</summary>
        <dl class="identities">
          <dt>证据合同</dt><dd>{{ extension?.manifest.version }} · {{ source.fixtureVersion }}</dd>
          <dt>数据集 SHA-256</dt><dd>{{ source.datasetHash }}</dd>
          <dt>原报告 SHA-256</dt><dd>{{ extension?.manifest.baseReportSha256 }}</dd>
          <dt>证据投影 SHA-256</dt><dd>{{ extension?.projectionSha256 }}</dd>
        </dl>
      </details>
      <p v-if="evidenceError" class="feedback" role="alert">浏览器无法核验证据投影。请刷新后查看。</p>
      <MerchantReviewWorkbench v-if="report && !readOnly" :task-id="taskId" :user-id="userId" :report="report" :stores="evidence" />
      <article v-for="row in evidence" :key="row.shopId" class="evidence-row">
        <h4>{{ shop(row.shopId) }} · {{ code(row.status) }}</h4>
        <p v-if="row.qualityEvaluation">WP9 数据质量 {{ code(row.qualityEvaluation.result_status) }}</p>
        <p v-if="row.wp9Snapshot">原始 JavaParityStatus {{ code(row.wp9Snapshot.JavaParityStatus) }}</p>
        <details>
          <summary>WP9 证据及提案快照</summary>
          <pre v-if="row.wp9Snapshot">{{ JSON.stringify(row.wp9Snapshot, null, 2) }}</pre><p v-else>当前门店暂无可用 WP9 快照。</p>
        </details>
        <details>
          <summary>WP10 组合指标</summary>
          <pre v-if="row.wp10Metrics">{{ JSON.stringify(row.wp10Metrics, null, 2) }}</pre><p v-else>当前门店暂无可用 WP10 指标。</p>
        </details>
      </article>
    </section>
    <p v-else-if="report">此历史报告缺少双窗口营销证据。待收集证据（COLLECT_EVIDENCE），仍可查看上方原始经营分析报告。</p>
    <p v-else-if="readOnly">已生成提案 · 只读查看</p>

    <p v-if="reading && !portfolio" role="status">正在读取提案…</p>
    <button v-if="error && !portfolio" type="button" :disabled="reading || busy" @click="error = ''; refresh()">重新读取提案</button>
    <p v-if="portfolio" role="status">提案组合 · {{ code(portfolio.status) }}</p>
    <button v-if="(portfolio?.status === 'NOT_GENERATED' && evidence.some(row => row.status === 'ELIGIBLE' && row.businessSignal) && !pending && !evidenceError) || pendingHere?.action === 'GENERATE'"
      class="primary" type="button" :disabled="busy || reading" @click="generate">{{ pendingHere?.action === 'GENERATE' ? '重试生成模拟提案' : '生成模拟提案' }}</button>

    <section v-if="portfolio?.portfolioId || proposals.length" aria-labelledby="marketing-budget">
      <h3 id="marketing-budget">组合预算</h3>
      <dl class="budget-grid">
        <div><dt>组合预算上限</dt><dd>{{ money(portfolio?.portfolioBudgetCents) }}</dd></div>
        <div><dt>已模拟批准占用</dt><dd>{{ money(portfolio?.reservedCents) }}</dd></div>
        <div><dt>剩余可分配</dt><dd>{{ money(remaining) }}</dd></div>
      </dl>
    </section>

    <section v-if="proposals.length" aria-labelledby="marketing-proposals">
      <h3 id="marketing-proposals">门店提案</h3>
      <article v-for="{ proposal, review } in proposalCards" :key="proposal.proposalId" class="proposal" :data-proposal-id="proposal.proposalId" :data-shop-id="proposal.shopId">
        <header class="proposal-heading">
          <h4>{{ shop(proposal.shopId) }}</h4><strong class="state" role="status">{{ code(proposal.status) }}</strong>
        </header>
        <dl class="summary-grid">
          <div><dt>经营问题</dt><dd>{{ code(proposal.content.businessAdvice?.signalCode ?? proposal.content.strategy?.problemAddressed) }}</dd></div>
          <div><dt>策略类型</dt><dd>{{ code(proposal.content.businessAdvice?.action ?? proposal.content.strategy?.selectedAdviceType) }}</dd></div>
          <div><dt>申请预算</dt><dd>{{ money(proposal.amountCents) }}</dd></div>
          <div><dt>营销资格</dt><dd>{{ code(proposal.content.eligibilityGuard?.decision ?? published(proposal.shopId)?.status ?? source?.coverage[proposal.shopId] ?? proposal.content.status) }}</dd></div>
          <div><dt>数据质量</dt><dd>{{ code(quality(proposal)) }}</dd></div>
          <div><dt>版本</dt><dd>{{ proposal.version }}</dd></div>
        </dl>
        <template v-if="readOnly">
          <details v-if="proposal.content.snapshot">
            <summary>WP9 证据及提案快照</summary>
            <p>原始 JavaParityStatus {{ code(proposal.content.snapshot.JavaParityStatus) }}</p>
            <pre>{{ JSON.stringify(proposal.content.snapshot, null, 2) }}</pre>
          </details>
          <details v-if="proposalMetrics(proposal)">
            <summary>WP10 组合指标</summary>
            <pre>{{ JSON.stringify(proposalMetrics(proposal), null, 2) }}</pre>
          </details>
        </template>
        <details>
          <summary>提案内容、风险与适用条件<template v-if="review"> · RULE_BASELINE</template></summary>
          <p v-if="!proposal.content.businessAdvice"><b>配置类型</b> {{ label(proposal.content.strategy?.selectedStrategyType) }}</p>
          <details v-if="proposal.content.businessAdvice?.evidenceRefs.length">
            <summary>已发布证据引用</summary>
            <ul><li v-for="ref in proposal.content.businessAdvice.evidenceRefs" :key="ref"><code>{{ ref }}</code></li></ul>
          </details>
          <p><b>风险</b> {{ Array.isArray(proposal.content.strategy?.riskCodes) && proposal.content.strategy.riskCodes.length ? proposal.content.strategy.riskCodes.join('、') : '见证据及方案详情' }}</p>
          <p><b>不确定性</b> 效果、利润和投资回报仍待核验（NOT_VERIFIED）。</p>
          <p><b>适用条件</b> 已发布证据具备资格、模拟预算覆盖草案成本，并且门店 OWNER 已确认模拟审批。</p>
          <p><b>不适用条件</b> 样本不足、数据待修复、配置无支持或预算不足时保留检查建议。</p>
          <pre v-if="proposal.content.strategy">{{ JSON.stringify(proposal.content.strategy, null, 2) }}</pre>
        </details>
        <section v-if="review" class="model-review" aria-label="离线模型策略复核">
          <h5>{{ code(review.status) }}</h5>
          <p v-if="review.reason" class="feedback">原因 {{ code(review.reason) }}</p>
          <template v-if="review.proposal">
            <p><b>策略</b> {{ review.proposal.selectedStrategyType ? label(review.proposal.selectedStrategyType) : '保留观察建议' }} · {{ label(review.proposal.diagnosisSummary) }}</p>
            <p><b>推荐理由</b> {{ label(review.proposal.rationale) }}</p>
            <dl class="identities">
              <dt>Evidence 引用</dt><dd>{{ review.proposal.evidenceRefs.join('、') }}</dd>
              <dt>预期效果</dt><dd>增量订单待核验（UNVERIFIED）</dd>
              <dt>风险</dt><dd>{{ review.proposal.riskAnalysis.map(label).join('、') || '未提供' }}</dd>
              <dt>假设</dt><dd>{{ review.proposal.assumptions.map(label).join('、') || '未提供' }}</dd>
              <dt>建议后续操作</dt><dd>{{ review.proposal.recommendedActions.map(label).join('、') || '未提供' }}</dd>
              <dt>不确定性</dt><dd>{{ label(review.proposal.uncertainty) }}</dd>
            </dl>
            <p v-if="review.javaStatus === 'PASS'">Java 独立规则复核 · JAVA_VALIDATED</p>
            <p v-else-if="review.javaStatus">Java 独立规则复核 · {{ code(review.javaStatus) }}</p>
          </template>
          <p v-if="!review.allowActions">该回放结果不进入模拟审批。规则基线及证据仍可查看。</p>
        </section>
        <details>
          <summary>门店预算分配</summary>
          <dl class="summary-grid">
            <div><dt>门店预算上限</dt><dd>{{ money(proposal.content.budget?.budgetCapCents) }}</dd></div>
            <div><dt>候选分配</dt><dd>{{ money(proposal.content.budget?.candidateAllocationCents) }}</dd></div>
            <div><dt>草案最高成本</dt><dd>{{ money(proposal.content.budget?.nativeProposalMaxCostCents) }}</dd></div>
            <div><dt>预算校验</dt><dd>{{ code(proposal.content.budget?.fundingCompatibility) }}</dd></div>
          </dl>
          <p v-if="proposal.content.budget?.excludedReason">未分配原因 {{ proposal.content.budget.excludedReason }}</p>
          <p v-else-if="proposal.content.budget?.fundingCompatibility === 'REPLAN_REQUIRED'">候选分配低于草案最高成本，无法进入模拟审批。</p>
          <pre v-if="proposal.content.budget">{{ JSON.stringify(proposal.content.budget, null, 2) }}</pre>
        </details>

        <div v-if="proposal.canDecide && !readOnly && review?.allowActions !== false" class="actions">
          <template v-if="!pending && proposal.status === 'WAITING_SIMULATED_REVIEW'">
            <button v-if="eligible(proposal)" class="primary" type="button" :disabled="busy || reading" @click="openDecision(proposal.proposalId, 'APPROVE')">模拟批准</button>
            <button type="button" :disabled="busy || reading" @click="openDecision(proposal.proposalId, 'REJECT')">模拟驳回</button>
          </template>
          <button v-if="!pending && eligible(proposal) && proposal.status === 'SIMULATED_APPROVED'" class="primary" type="button" :disabled="busy || reading" @click="simulate(proposal)">执行 Dry Run</button>
          <template v-if="campaignsEnabled && !pending && eligible(proposal) && proposal.status === 'SIMULATED_EXECUTION_RECORDED'">
            <button v-if="!campaigns[proposal.proposalId]" class="primary" type="button" :disabled="busy || reading" @click="loadCampaign(proposal, true)">发布隔离活动券</button>
            <button type="button" :disabled="busy || reading" @click="loadCampaign(proposal, false)">读取活动复盘</button>
          </template>
          <button v-if="pendingHere?.target === proposal.proposalId && pendingHere.action !== 'GENERATE' && (pendingHere.action === 'REJECT' || eligible(proposal)) && target !== proposal.proposalId"
            type="button" :disabled="busy || reading" @click="retry(proposal)">重试{{ actions[pendingHere.action] }}</button>
        </div>
        <form v-if="proposal.canDecide && !readOnly && review?.allowActions !== false && target === proposal.proposalId && decision" class="decision" @submit.prevent="confirmDecision(proposal)">
          <h5>确认{{ actions[decision] }}</h5>
          <label v-if="decision === 'REJECT'" class="reason">驳回原因
            <input v-model="reason" required maxlength="400" :disabled="busy" />
          </label>
          <label class="confirm"><input v-model="acknowledged" type="checkbox" :disabled="busy" /> 我确认这是隔离环境中的模拟操作。</label>
          <div class="actions">
            <button class="primary" type="submit" :disabled="busy || reading || !acknowledged || (decision === 'REJECT' && !reason.trim())">确认{{ actions[decision] }}</button>
            <button type="button" :disabled="busy" @click="resetDecision">关闭确认</button>
          </div>
        </form>

        <section v-if="campaigns[proposal.proposalId] && proposal.canDecide && !readOnly">
          <h5>隔离活动</h5>
          <p>活动券 {{ campaigns[proposal.proposalId]?.voucherId }} · {{ campaigns[proposal.proposalId]?.startsAt }} 至 {{ campaigns[proposal.proposalId]?.endsAt }}</p>
          <template v-if="campaignReports[proposal.proposalId]">
            <p v-for="finding in campaignReports[proposal.proposalId]?.findings" :key="finding.statement">{{ finding.statement }}</p>
            <details>
              <summary>复盘证据与执行轨迹</summary>
              <p v-if="campaignReports[proposal.proposalId]?.reviewId">复盘编号 <code>{{ campaignReports[proposal.proposalId]?.reviewId }}</code></p>
              <p>{{ campaignReports[proposal.proposalId]?.trace.join(' → ') }}</p>
              <ul>
                <li v-for="fact in campaignReports[proposal.proposalId]?.evidence" :key="fact.id">
                  {{ fact.metric }} · {{ fact.value }} · {{ fact.source }} <code>{{ fact.id }}</code>
                </li>
              </ul>
              <p v-for="limitation in campaignReports[proposal.proposalId]?.limitations" :key="limitation">{{ limitation }}</p>
            </details>
          </template>
        </section>

        <details :open="proposal.audit.length > 0">
          <summary>审批、Dry Run 与审计时间线</summary>
          <p v-if="!proposal.audit.length">暂无模拟审批或执行记录。</p>
          <ol v-else class="timeline">
            <li v-for="(entry, index) in proposal.audit" :key="index">
              <b>{{ code(entry.eventType) }}</b> · <time :datetime="entry.createdAt">{{ stamp(entry.createdAt) }}</time>
              <p>操作角色 {{ entry.actorRole }}<template v-if="entry.actorUserId"> · 操作者 {{ entry.actorUserId }}</template></p>
              <p v-if="entry.details?.reason">驳回原因 {{ entry.details.reason }}</p>
              <p v-if="entry.eventType === 'SIMULATED_EXECUTION_RECORDED' && entry.details?.validation">
                Dry Run Java 模拟校验 · {{ (entry.details.validation as Record<string, unknown>).javaDecisionValidationStatus }}
              </p>
              <details v-if="entry.details && Object.keys(entry.details).length"><summary>事件明细与预算快照</summary><pre>{{ JSON.stringify(entry.details, null, 2) }}</pre></details>
            </li>
          </ol>
        </details>
      </article>
    </section>
  </section>
</template>

<style scoped>
.marketing { display: grid; gap: 1rem; padding: 1.25rem; border: 1px solid #dadfe1; border-radius: .85rem; background: #fff; color: #17292b; }
.marketing h2, h3, h4, h5, p, dl { margin: 0; }
.marketing section { display: grid; gap: .7rem; }
.simulation-notice { position: sticky; top: var(--llmall-topbar-height, 0px); z-index: 1; padding: .7rem .95rem; border-left: 4px solid #335d5d; background: #edf5f3; }
.simulation-notice p { margin-top: .3rem; }
.feedback { color: #9a2621; }
.identities { display: grid; grid-template-columns: minmax(6rem, auto) minmax(0, 1fr); gap: .35rem .8rem; }
dt { font-size: .87rem; color: #46595a; }
dd { margin: 0; overflow-wrap: anywhere; }
details > :not(summary) { margin-top: .5rem; }
summary { cursor: pointer; color: #265959; }
.evidence-row, .proposal { display: grid; gap: .55rem; border: 1px solid #dae6e3; border-radius: .65rem; padding: .9rem; min-width: 0; }
.model-review { padding: .7rem; border-left: 3px solid #73a49d; background: #f2f6f5; }
.proposal-heading { display: flex; justify-content: space-between; gap: .55rem; flex-wrap: wrap; align-items: center; }
.state { border-radius: .35rem; background: #eef4f3; color: #234b4a; padding: .15rem .45rem; }
.budget-grid, .summary-grid { display: grid; gap: .55rem; grid-template-columns: repeat(auto-fit, minmax(min(8rem, 100%), 1fr)); }
.budget-grid > div { background: #f2f6f5; border-radius: .4rem; padding: .65rem; }
.actions { display: flex; flex-wrap: wrap; gap: .55rem; }
button { justify-self: start; border-radius: .4rem; border: 1px solid #496c6b; background: white; color: #204443; padding: .38rem .75rem; cursor: pointer; }
.primary { color: #fff; background: #285856; }
button:disabled { opacity: .55; cursor: default; }
.decision { display: grid; gap: .55rem; padding: .8rem; border: 1px solid #73a49d; border-radius: .45rem; }
.reason { display: grid; gap: .3rem; }
.reason input { width: 100%; padding: .4rem; border: 1px solid #8ea6a4; border-radius: .35rem; }
.confirm { display: flex; gap: .42rem; align-items: baseline; }
.timeline { display: grid; gap: .55rem; padding-inline-start: 1.3rem; }
pre { max-height: 20rem; max-width: 100%; overflow: auto; padding: .7rem; background: #f5f7f7; font-size: .8rem; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
