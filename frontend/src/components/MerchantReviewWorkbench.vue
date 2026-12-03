<script setup lang="ts">
import MerchantContributionPanel from './MerchantContributionPanel.vue'
import MerchantDiscountStrategyPanel from './MerchantDiscountStrategyPanel.vue'
import MerchantDiscountResearchPanel from './MerchantDiscountResearchPanel.vue'
import MerchantActionPlanPanel from './MerchantActionPlanPanel.vue'
import { computed, ref, watch } from 'vue'
import { isAxiosError } from 'axios'
import { merchantReview, newIdempotencyKey } from '@/api/merchantAgent'
import type { MarketingStoreEvidence, MerchantReviewAction, MerchantReviewCommand, MerchantReviewRecord, Report, StrategyFitPreview } from '@/api/merchantAgent'
import { reviewExplanations, reviewFacts } from '@/utils/merchantReviewFacts'

const contributionEnabled = import.meta.env.VITE_MERCHANT_CONTRIBUTION_SYNTHETIC === 'true'
const props = defineProps<{ taskId: string; userId: string; report: Report; stores: MarketingStoreEvidence[] }>()
type ReviewView = Awaited<ReturnType<typeof merchantReview.read>>
type Pending = { key: string; body: MerchantReviewCommand }
const actionText: Record<MerchantReviewAction, string> = {
  CONFIRM_ISSUE:'确认问题', DISPUTE_FINDING:'提出异议', REQUEST_EVIDENCE:'请求补充证据', DEFER_REVIEW:'暂不处理',
}
const severityText: Record<string, string> = { HIGH:'高', REVIEW:'待复核', INFO:'提示', BLOCK:'证据阻断' }
const previewStates: Record<string,string> = {
  REVIEW_PENDING:'待 OWNER 复核', OWNER_CONFIRMED:'OWNER 已确认', DISPUTED:'存在异议',
  EVIDENCE_PENDING:'等待补充证据', DEFERRED:'已暂缓', COLLECT_EVIDENCE:'数据不足',
  NO_ACTION:'无需额外行动', NO_COMPATIBLE_STRATEGY:'没有兼容策略', MANUAL_REVIEW_ONLY:'仅人工复核', MATCHED:'存在兼容策略',
}
const conditions: Record<string,string> = {
  VERIFIED_REPORT_AND_CHECKPOINT:'原报告及 Checkpoint 已验证', BOUND_SIGNAL:'信号与原门店绑定',
  LATEST_OWNER_CONFIRMATION:'最新记录是 OWNER 确认', LATEST_OWNER_CONFIRMATION_REQUIRED:'需要最新 OWNER 确认',
  DUAL_WINDOW_COVERAGE_AND_SAMPLE:'双窗覆盖和样本符合要求', PUBLISHED_SIGNAL_EVIDENCE:'可查验已发布信号证据',
  STRATEGY_COVERAGE_OR_SAMPLE_INADEQUATE:'策略所需覆盖或样本不足', STRATEGY_EVIDENCE_MISSING:'仍缺策略证据',
  STABLE_SIGNAL_REQUIRES_NO_ACTION:'稳定经营不进入策略', INSUFFICIENT_EVIDENCE:'当前证据不足',
  SIGNAL_NOT_SUPPORTED_BY_CATALOG:'当前目录不支持此经营信号', PUBLISHED_WP9_QUALITY_GATE:'WP9 原质量门槛已核对',
  WP9_QUALITY_GATE_UNAVAILABLE:'缺少符合该策略的 WP9 质量记录',
  WP10_BUDGET_QUALIFICATION_UNAVAILABLE:'缺少该策略的 WP10 预算资格',
  NO_COMPATIBLE_WP10_BUDGET_CANDIDATE:'无可支持的 WP10 预算候选', NOT_EVALUATED:'未进入预算评估',
  NO_CAUSAL_OR_UPLIFT_CLAIM:'无法确认因果或增量收益',
}
const condition = (code: string) => conditions[code] ?? code
const stateText: Record<string, string> = { COLLECT_EVIDENCE:'待收集证据', DATA_REPAIR:'待修复数据', NO_PROPOSAL:'无营销提案', ELIGIBLE:'可评估资格' }
const storeId = ref('')
const code = ref('')
const action = ref<MerchantReviewAction>('CONFIRM_ISSUE')
const comment = ref('')
const views = ref<Record<string, ReviewView>>({})
const failed = ref<string[]>([])
const pending = ref<Pending | null>(null)
const historicalPlan=ref<MerchantReviewRecord | null>(null)
const busy = ref(false)
const error = ref('')
const notice = ref('')

const previews = ref<StrategyFitPreview[]>([])
const previewError = ref(false)
const previewLoading = ref(false)
let previewRequest = 0

const available = computed(() => props.stores.filter(row => row.businessSignal))
const selected = computed(() => available.value.find(row => row.shopId===storeId.value))
const chosen = computed(() => selected.value?.businessSignal?.signals.find(signal => signal.signalCode===code.value))
const explanation = computed(() => reviewExplanations[code.value])
const facts = computed(() => selected.value && code.value ? reviewFacts(selected.value,code.value) : [])
const issues = computed(() => {
  const row = selected.value
  return row?.businessSignal?.signals.map(signal => ({ ...signal, metric: reviewFacts(row,signal.signalCode)[0] })) ?? []
})
const receipt = computed(() => views.value[storeId.value])
const source = computed(() => props.report.marketingEvidence?.manifest.source)
const shop = (id: string) => props.report.shops.find(row=> row.shop_id===id)?.shop_name ?? id
const state = (row: MarketingStoreEvidence) =>
  row.businessSignal?.signals.some(signal=>signal.signalCode==='STABLE_OPERATIONS') ? '稳定经营 · 无提案'
    : row.businessSignal?.signals.some(signal=>signal.signalCode==='INSUFFICIENT_EVIDENCE') ? '证据不足 · 待收集证据'
      : row.businessSignal?.signals.length && row.status==='NO_PROPOSAL' ? '需要经营复核' : stateText[row.status] ?? row.status
const latest = (id: string, signal: string) => views.value[id]?.current.find(row => row.signalCode===signal)
const waiting = (row: MarketingStoreEvidence) =>
  views.value[row.shopId] ? row.businessSignal?.signals.filter(item => item.severity!=='INFO' && !latest(row.shopId,item.signalCode)).length ?? 0 : '—'
const timestamp = (value: string | undefined) => value ? new Date(value).toLocaleString('zh-CN',{hour12:false}) : '—'
const storageKey = (id: string) => 'merchant-review:' + props.userId + '/' + props.taskId + '/' + id

const strategy = computed(() => {
  if (pending.value || failed.value.includes(storeId.value) || !chosen.value || !receipt.value) return undefined
  return previews.value.find(preview => preview.signalCode===code.value
    && preview.reportHash===receipt.value?.source.reportHash
    && preview.checkpointId===receipt.value?.source.checkpointId
    && preview.signalHash===selected.value?.businessSignal?.signalSetHash
    && preview.reviewId===(latest(storeId.value,code.value)?.reviewId ?? null)
    && preview.reviewVersion===(latest(storeId.value,code.value)?.reviewVersion ?? null))
})

async function loadPreview(id: string) {
  const request = ++previewRequest
  previews.value = []
  previewError.value = false
  if (!id) return
  previewLoading.value = true
  try {
    const response = await merchantReview.preview(props.taskId,id,props.userId)
    if (request!==previewRequest) return
    if (response.contractVersion!=='strategy-fit-preview.v1' || (response.status==='SIMULATION_ONLY'
      && (response.taskId!==props.taskId || response.shopId!==id))) throw new Error('PREVIEW_BINDING')
    previews.value = response.previews
  } catch {
    if (request===previewRequest) previewError.value = true
  } finally {
    if (request===previewRequest) previewLoading.value = false
  }
}

function selectShop(id: string) {
  if (busy.value || id===storeId.value) return
  const row = available.value.find(value=>value.shopId===id)
  storeId.value = id
  selectSignal(row?.businessSignal?.signals[0]?.signalCode ?? '')
  pending.value = null
  try {
    const saved = sessionStorage.getItem(storageKey(id))
    if (saved) pending.value = JSON.parse(saved) as Pending
  } catch { /* The command form will report unavailable local session storage. */ }
}
function selectSignal(value: string) {
  historicalPlan.value=null
  code.value = value
  comment.value = ''
  action.value = value==='INSUFFICIENT_EVIDENCE' ? 'REQUEST_EVIDENCE' : value==='STABLE_OPERATIONS' ? 'DEFER_REVIEW' : 'CONFIRM_ISSUE'
  error.value = ''
  notice.value = ''
}
async function load(id: string) {
  try {
    views.value[id] = await merchantReview.read(props.taskId,id,props.userId)
    failed.value = failed.value.filter(value => value!==id)
  } catch {
    if (!failed.value.includes(id)) failed.value.push(id)
  }
}
watch(available, rows => {
  if (!rows.length) return
  if (!rows.some(row => row.shopId===storeId.value)) selectShop(rows[0]!.shopId)
  for (const row of rows) if (!views.value[row.shopId]) void load(row.shopId)
}, { immediate:true })

watch(storeId,id => void loadPreview(id))

function applyRecord(view: ReviewView, result: MerchantReviewRecord) {
  if (!view.history.some(row=> row.reviewId===result.reviewId)) view.history.unshift(result)
  const prior = view.current.find(value=> value.signalCode===result.signalCode)
  if (!prior || result.reviewVersion>=prior.reviewVersion) {
    view.current = [result,...view.current.filter(value=> value.signalCode!==result.signalCode)]
  }
}
async function submit() {
  const current = receipt.value
  const row = selected.value
  if (busy.value || !current?.canReview || !row?.businessSignal || (!pending.value && !chosen.value)) return
  const id = row.shopId
  const key = storageKey(id)
  error.value = ''
  notice.value = ''
  const command = pending.value ?? { key:newIdempotencyKey(), body:{
    signalCode:code.value, signalHash:row.businessSignal.signalSetHash, reportHash:current.source.reportHash,
    reviewAction:action.value, reviewComment:comment.value.trim(),
  }}
  try { sessionStorage.setItem(key,JSON.stringify(command)) }
  catch { error.value = '无法保存待确认请求。请启用浏览器会话存储。'; return }
  pending.value = command
  busy.value = true
  try {
    const result = await merchantReview.submit(props.taskId,id,command.body,props.userId,command.key)
    applyRecord(current,result)
    void loadPreview(id)
    sessionStorage.removeItem(key)
    pending.value = null
    comment.value = ''
    notice.value = '复核已记录'
  } catch (failure) {
    const response = isAxiosError(failure) ? failure.response : undefined
    const status = response?.status
    const reason = response?.data?.msg ?? response?.data?.message
    const conflict = status===409 && (reason==='REVIEW_IDEMPOTENCY_CONFLICT' || reason==='REVIEW_REPORT_MISMATCH')
    if (conflict || (status && [400,401,403,404,422].includes(status))) {
      sessionStorage.removeItem(key)
      pending.value = null
      if (status===401 || status===403 || status===404) current.canReview = false
      error.value = status===403 || status===404 ? '当前账号无权提交此复核。' : '无法提交这条复核。请核对当前报告和会话。'
    } else error.value = '复核结果未确认。重试时将使用同一请求编号。'
  } finally { busy.value = false }
}
async function older() {
  const view = receipt.value
  const id = storeId.value
  if (!view?.nextCursor || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const page = await merchantReview.read(props.taskId,id,props.userId,view.nextCursor)
    const seen = new Set(view.history.map(row=>row.reviewId))
    view.history.push(...page.history.filter(row=>!seen.has(row.reviewId)))
    view.nextCursor = page.nextCursor
  } catch { error.value = '无法读取更早的复核记录。' }
  finally { busy.value = false }
}
</script>

<template>
  <section v-if="available.length" class="workbench" aria-labelledby="review-workbench">
    <header class="workbench-header">
      <h3 id="review-workbench">经营诊断与复核</h3>
      <p>报告生成于 {{ timestamp(source?.asOf) }} · 合同 {{ report.marketingEvidence?.manifest.version }}</p>
    </header>

    <nav aria-label="门店经营总览" class="store-list">
      <button v-for="row in available" :key="row.shopId" :data-store-id="row.shopId" type="button"
        :aria-pressed="row.shopId===storeId" :disabled="busy" @click="selectShop(row.shopId)">
        <strong>{{ shop(row.shopId) }}</strong>
        <span>{{ state(row) }}</span>
        <small>{{ row.businessSignal?.signals.length ?? 0 }} 个信号 · 待复核 {{ waiting(row) }}</small>
      </button>
    </nav>

    <template v-if="selected && selected.businessSignal">
      <dl class="overview">
        <div><dt>本期</dt><dd>{{ source?.windowStart }} 至 {{ source?.windowEnd }}</dd></div>
        <div><dt>上期</dt><dd>{{ source?.previousWindowStart }} 至 {{ source?.previousWindowEnd }}</dd></div>
        <div><dt>数据覆盖</dt><dd>{{ selected.businessSignal.dataStatus==='COMPLETE' ? '完整' : '待修复' }}</dd></div>
        <div><dt>报告版本</dt><dd>{{ receipt?.source.generationId ?? '—' }}</dd></div>
      </dl>

      <h4>经营问题</h4>
      <p v-if="!selected.businessSignal.signals.length">此版本无额外经营信号。</p>
      <ul v-else class="issue-list">
        <li v-for="signal in issues" :key="signal.signalCode">
          <button type="button" :aria-pressed="signal.signalCode===code" :disabled="busy" @click="selectSignal(signal.signalCode)">
            <strong>{{ reviewExplanations[signal.signalCode]?.title ?? signal.signalCode }}</strong>
            <span>{{ reviewExplanations[signal.signalCode]?.type }} · {{ severityText[signal.severity] ?? signal.severity }} ·
              {{ selected.businessSignal.dataStatus==='COMPLETE' ? '来源覆盖完整' : '来源需修复' }} · {{ signal.evidenceRefs.length }} 条证据引用 ·
              {{ latest(storeId,signal.signalCode) ? actionText[latest(storeId,signal.signalCode)!.reviewAction] : '待复核' }}</span>
            <span v-if="signal.metric" class="issue-metric">
              {{ signal.metric.label }} · {{ signal.metric.previous }} → {{ signal.metric.current }}（{{ signal.metric.change }}）
            </span>
          </button>
        </li>
      </ul>

      <article v-if="chosen && explanation" class="detail" :data-signal-code="chosen.signalCode">
        <section aria-label="经营事实">
          <h4>经营事实</h4>
          <table><thead><tr><th scope="col">指标</th><th scope="col">上期</th><th scope="col">本期</th><th scope="col">变化</th></tr></thead>
            <tbody><tr v-for="fact in facts" :key="fact.label"><th scope="row">{{ fact.label }}</th>
              <td>{{ fact.previous }}</td><td>{{ fact.current }}</td><td>{{ fact.change }}</td></tr></tbody>
          </table>
        </section>
        <section aria-label="系统诊断">
          <h4>系统诊断</h4>
          <p><strong>{{ explanation.title }}</strong> <code>{{ chosen.signalCode }}</code></p>
          <p>{{ explanation.basis }}</p>
          <p>严重度 {{ severityText[chosen.severity] ?? chosen.severity }} ·
            {{ selected.businessSignal.dataStatus==='COMPLETE' ? '已核验覆盖' : '数据质量待修复' }}</p>
        </section>
        <section aria-label="规则复核建议">
          <h4>规则复核建议</h4>
          <p>{{ explanation.advice }}</p>
          <p class="uncertainty">{{ explanation.uncertainty }}</p>
          <details class="trace">
            <summary>证据引用与原报告绑定</summary>
            <dl>
              <dt>报告 SHA-256</dt><dd><code>{{ receipt?.source.reportHash ?? '—' }}</code></dd>
              <dt>Checkpoint</dt><dd><code>{{ receipt?.source.checkpointId ?? '—' }}</code></dd>
              <dt>信号 SHA-256</dt><dd><code>{{ selected.businessSignal.signalSetHash }}</code></dd>
              <dt>合同及计算版本</dt><dd>{{ selected.businessSignal.binding.contractVersion }} · {{ selected.businessSignal.binding.calculationVersion }}</dd>
            </dl>
            <ul><li v-for="ref in chosen.evidenceRefs" :key="ref"><code>{{ ref }}</code></li></ul>
          </details>
        </section>
      </article>

      <section v-if="chosen" class="strategy-preview" aria-labelledby="strategy-fit-preview">
        <h4 id="strategy-fit-preview">策略适配预览</h4>
        <p v-if="pending" role="status">复核提交尚待确认，确认后再查看最新预览。</p>
        <p v-else-if="previewLoading" role="status">正在核验当前报告和复核版本…</p>
        <template v-else-if="strategy">
          <p><strong>{{ previewStates[strategy.matchStatus] ?? strategy.matchStatus }}</strong> ·
            {{ previewStates[strategy.decisionState] ?? strategy.decisionState }}</p>
          <p>{{ strategy.explanation }}</p>
          <dl>
            <dt>策略评估资格</dt><dd>{{ strategy.mayEvaluateStrategyFit ? '可评估' : '未满足' }}</dd>
            <dt>匹配策略</dt><dd>{{ strategy.strategyCode ?? '无' }}</dd>
            <dt>预算资格</dt><dd>{{ strategy.budgetEligibility.eligible ? '满足' : '未满足' }} · {{ condition(strategy.budgetEligibility.reason) }}</dd>
            <dt>复核版本</dt><dd>{{ strategy.reviewVersion ?? '待复核' }}</dd>
          </dl>
          <details>
            <summary>查看证据、条件与风险</summary>
            <p>已满足条件</p><ul><li v-for="code in strategy.matchedConditions" :key="code">{{ condition(code) }}</li></ul>
            <p>未满足条件</p><ul><li v-for="code in strategy.unmetConditions" :key="code">{{ condition(code) }}</li></ul>
            <p>风险与不确定性</p><ul><li v-for="code in strategy.riskReasons" :key="code">{{ condition(code) }}</li></ul>
            <p>报告 <code>{{ strategy.reportHash }}</code></p>
            <p>Checkpoint <code>{{ strategy.checkpointId }}</code></p>
            <p>信号 <code>{{ strategy.signalHash }}</code></p>
            <p>策略目录 {{ strategy.strategyCatalogVersion }} · {{ strategy.strategyRuleVersion }}</p>
            <ul><li v-for="reference in strategy.evidenceRefs" :key="reference"><code>{{ reference }}</code></li></ul>
          </details>
        </template>
        <p v-else role="status">{{ previewError ? '无法读取当前策略预览。' : '当前复核与预览版本尚未对应。' }}
          <button type="button" @click="loadPreview(storeId)">重新核验</button></p>
      </section>

      <MerchantActionPlanPanel v-if="chosen" :task-id="taskId" :shop-id="storeId"
        :signal-code="code" :signal-hash="selected.businessSignal.signalSetHash"
        :report-hash="receipt?.source.reportHash" :checkpoint-id="receipt?.source.checkpointId"
        :current="latest(storeId,code)" :historical="historicalPlan" :user-id="userId"
        :pending="Boolean(pending)" @current="historicalPlan=null" />

      <MerchantDiscountResearchPanel v-if="receipt?.canReview && !pending"
        :task-id="taskId" :shop-id="storeId" :user-id="userId" :report-hash="receipt.source.reportHash"
        :checkpoint-id="receipt.source.checkpointId" :review-id="latest(storeId,'EXCESSIVE_DISCOUNT_COST')?.reviewId" />

      <MerchantContributionPanel v-if="contributionEnabled" :task-id="taskId" :shop-id="storeId" :user-id="userId"
        :review-receipt="receipt" />

      <MerchantDiscountStrategyPanel v-if="receipt?.canReview && !pending"
        :task-id="taskId" :shop-id="storeId" :user-id="userId" :report-hash="receipt.source.reportHash"
        :checkpoint-id="receipt.source.checkpointId" :review-id="latest(storeId,'EXCESSIVE_DISCOUNT_COST')?.reviewId" />

      <section aria-label="商家复核" class="review-actions">
        <h4>商家复核</h4>
        <p>复核意见将附在此版本报告下，供经营跟进。</p>
        <p v-if="failed.includes(storeId)" role="alert">复核记录暂时无法读取。 <button type="button" @click="load(storeId)">重试读取</button></p>
        <p v-if="receipt && !receipt.canReview">需要门店 OWNER 权限才能提交。</p>
        <p v-if="error" role="alert">{{ error }}</p>
        <p v-if="notice" role="status">{{ notice }}</p>
        <form v-if="receipt?.canReview && chosen && !pending" @submit.prevent="submit">
          <label>复核动作
            <select v-model="action" :disabled="busy">
              <option v-for="(title, value) in actionText" :key="value" :value="value">{{ title }}</option>
            </select>
          </label>
          <label>复核意见<textarea v-model="comment" :disabled="busy" maxlength="800" rows="2" placeholder="选填"></textarea></label>
          <button type="submit" class="primary" :disabled="busy">提交复核</button>
        </form>
        <button v-if="receipt?.canReview && pending" type="button" class="primary" :disabled="busy" @click="submit">重试待确认复核</button>

        <details class="history">
          <summary>历史复核记录</summary>
          <p v-if="!receipt?.history.length">暂无复核记录。</p>
          <ol v-else>
            <li v-for="row in receipt.history" :key="row.reviewId">
              <strong>{{ actionText[row.reviewAction] }}</strong> · {{ reviewExplanations[row.signalCode]?.title ?? row.signalCode }}
              <p>{{ timestamp(row.createdAt) }} · OWNER {{ row.reviewerId }} · 版本 {{ row.reviewVersion }} · 已记录</p>
              <p v-if="row.reviewComment">{{ row.reviewComment }}</p>
              <button v-if="row.signalCode===code" type="button" @click="historicalPlan=row">查看此版本行动方案</button>
              <details class="trace"><summary>审计绑定</summary>
                <div>报告 <code>{{ row.reportHash }}</code></div>
                <div>Checkpoint <code>{{ row.checkpointId }}</code></div>
                <div>信号 <code>{{ row.signalHash }}</code></div>
                <div>幂等键 <code>{{ row.idempotencyKey }}</code></div>
              </details>
            </li>
          </ol>
          <button v-if="receipt?.nextCursor" type="button" :disabled="busy" @click="older">查看更早记录</button>
        </details>
      </section>
    </template>
  </section>
</template>

<style scoped>
.workbench { border: 1px solid #cbd9e2; border-radius: 12px; padding: 1.15rem; margin: 1rem 0; color: #173041; }
.workbench-header p, .uncertainty, .store-list small { color: #486173; }
.store-list { display: grid; grid-template-columns: repeat(auto-fit,minmax(12rem,1fr)); gap:.6rem; margin: .9rem 0; }
.store-list button, .issue-list button { display:grid; gap:.3rem; text-align:left; padding:.65rem .8rem; color: inherit; background:#f5f9fb; border:1px solid #cbd9e2; border-radius:8px; width:100%; cursor:pointer; }
button[aria-pressed=true] { border-color:#12615d; background:#e9f6f1; }
.issue-metric { font-variant-numeric:tabular-nums; color:#38576a; }
.store-list strong { font-size: 1rem; }
.overview { display:grid; grid-template-columns: repeat(auto-fit,minmax(12rem,1fr)); gap:.6rem; padding:.8rem 0; }
dt { font-weight:600; }
dd { margin: .2rem 0 0; overflow-wrap:anywhere; }
.issue-list { list-style:none; margin:0 0 .8rem; padding:0; display:grid; gap:.3rem; }
.detail, .review-actions { display:grid; gap:.75rem; margin:.9rem 0; }
.detail section, .history { padding:.75rem; border:1px solid #d9e3e9; border-radius:8px; }
h4, p { margin:0 0 .4rem; }
table { width:100%; text-align:left; border-collapse:collapse; }
th,td { padding:.45rem; border-bottom:1px solid #e0e8ee; }
tbody td { font-variant-numeric:tabular-nums; }
.trace { overflow-wrap:anywhere; }
.strategy-preview { padding:.8rem; border:1px solid #cbd9e2; border-radius:8px; margin:.9rem 0; overflow-wrap:anywhere; }
.strategy-preview dl { display:grid; grid-template-columns:minmax(7rem,auto) 1fr; gap:.35rem .8rem; }
.strategy-preview dd { margin:0; }
.trace ul { max-height:14rem; overflow:auto; }
form { display:grid; gap:.65rem; max-width:34rem; }
label { display:grid; gap:.3rem; }
select, textarea { padding:.5rem; color:inherit; border:1px solid #a5bac6; border-radius:6px; font:inherit; }
.primary { justify-self:start; color:white; background:#12615d; border:0; padding:.6rem .9rem; border-radius:6px; cursor:pointer; }
.history li { margin:.8rem 0; overflow-wrap:anywhere; }
@media(max-width:620px) { .workbench { padding:.7rem; } th,td { padding:.35rem .18rem; font-size:.85rem; } }
</style>
