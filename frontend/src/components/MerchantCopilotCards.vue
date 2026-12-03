<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { CopilotTaskCards } from '@/api/merchantCopilot'
import type { MarketingStoreEvidence } from '@/api/merchantAgent'
import MerchantAnalysisReport from '@/components/MerchantAnalysisReport.vue'
import { formatDateTime, formatMoney } from '@/utils/format'
import { copilotProposalStatus } from '@/utils/merchantCopilot'
import { readPublishedMarketingEvidence } from '@/utils/marketingEvidence'

const props = defineProps<{ conversation: CopilotTaskCards; shopName: (shopId: string) => string }>()
const draft = computed(() => props.conversation.draft)
const proposal = computed(() => props.conversation.proposal)
const campaign = computed(() => props.conversation.campaign)
const review = computed(() => props.conversation.review)
const published = computed(() => campaign.value ?? review.value)
const storeEvidence = ref<MarketingStoreEvidence[]>([])
watch(() => props.conversation.report?.marketingEvidence, async (extension, _, cleanup) => {
  let current = true
  cleanup(() => { current = false })
  storeEvidence.value = []
  if (!extension) return
  try {
    const evidence = await readPublishedMarketingEvidence(extension)
    if (current) storeEvidence.value = evidence
  } catch {
    // The original Java report remains available if the optional extension cannot be verified.
  }
}, { immediate: true })
const observationLabels: Record<string, string> = { pv_7d: '访问量', trade_paid_orders: '交易确认支付', coupon_claimed: '领券数' }
const storeObservations = computed(() => props.conversation.report?.shops.map(shop => {
  const evidence = storeEvidence.value.find(row => row.shopId === shop.shop_id)
  const discountCost = evidence?.businessSignal?.signals.find(signal => signal.signalCode === 'EXCESSIVE_DISCOUNT_COST')
  return {
    id: shop.shop_id,
    notes: discountCost ? '优惠成本偏高，先复核券成本' : evidence?.status === 'ELIGIBLE'
      ? '可按当前证据评估限量券草案' : evidence?.status === 'NO_PROPOSAL' ? '当前证据未触发营销提案' : '',
    facts: shop.items.filter(fact => observationLabels[fact.metric] && fact.status === 'AVAILABLE'
      && typeof fact.value === 'number' && Number.isSafeInteger(fact.value)),
    references: discountCost?.evidenceRefs.slice(0, 4) ?? [],
  }
}) ?? [])
const reviewMetricLabels: Record<string, string> = {
  claims: '领券数',
  orders: '关联订单',
  payments: '确认支付',
  redemptions: '核销订单',
  refunds: '完成退款',
  restored: '退还后仍可用的券',
}
const riskLabels: Record<string, string> = {
  HIGH_REFUND_RATE: '退款率偏高',
  REFUND_RATE_INCREASE: '退款率上升',
  INSUFFICIENT_DATA: '数据样本不足',
  SMALL_SAMPLE: '数据样本较少',
  NOT_VERIFIED: '投放效果待核验',
}
const reviewMetric = (metric: string) => reviewMetricLabels[metric] ?? '观察指标'
const money = (value?: number) => value === undefined || value === null ? '待确认' : formatMoney(value)
</script>

<template>
  <section v-if="conversation.report" class="business-card" data-testid="copilot-diagnosis">
    <h3>经营诊断与证据</h3>
    <p>{{ conversation.report.shops.map(shop => shop.shop_name).join('、') }} · {{ conversation.report.start }} 至 {{ conversation.report.end }}（结束日不计）</p>
    <ul class="findings" data-testid="copilot-store-observations">
      <li v-for="store in storeObservations" :key="store.id" :data-shop-id="store.id">
        <strong>{{ shopName(store.id) }}</strong>
        <span v-if="store.notes"> · {{ store.notes }}</span>
        <p v-if="store.facts.length">{{ store.facts.map(fact => `${observationLabels[fact.metric]} ${fact.value}`).join(' · ') }}</p>
        <details v-if="store.references.length">
          <summary>优惠成本信号证据</summary>
          <ul><li v-for="reference in store.references" :key="reference"><code>{{ reference }}</code></li></ul>
        </details>
      </li>
    </ul>
    <ul v-if="conversation.report.findings.length" class="findings">
      <li v-for="(finding, index) in conversation.report.findings" :key="index">
        <strong>{{ shopName(finding.shop_id) }}</strong> · {{ finding.issue }}
      </li>
    </ul>
    <details>
      <summary>查看经营指标、建议与证据引用</summary>
      <div class="disclosure">
        <MerchantAnalysisReport :report="conversation.report" :evidence-prefix="`copilot-${conversation.taskId}-evidence-`" />
      </div>
    </details>
  </section>

  <section v-if="draft" class="business-card" data-testid="copilot-draft">
    <header><h3>营销方案草案</h3><span v-if="draft.revision">第 {{ draft.revision }} 版</span></header>
    <p v-if="draft.goal">{{ draft.goal }}</p>
    <p v-if="draft.shopId">{{ shopName(draft.shopId) }}</p>
    <p v-if="draft.provenance === 'REPLAY'">离线回放建议 · 隔离合成活动</p>
    <dl class="metrics">
      <div><dt>每张优惠</dt><dd>{{ money(draft.discountCents) }}</dd></div>
      <div><dt>发放数量</dt><dd>{{ draft.quantity ?? '待确认' }}</dd></div>
      <div><dt>最高优惠成本</dt><dd>{{ money(draft.costCents) }}</dd></div>
      <div><dt>预算上限</dt><dd>{{ money(draft.budgetCents) }}</dd></div>
      <div><dt>活动周期</dt><dd>{{ draft.durationDays ? draft.durationDays + ' 天' : '待确认' }}</dd></div>
    </dl>
    <details>
      <summary>查看用券条件与风险</summary>
      <div class="disclosure">
        <p v-if="draft.faceValueCents != null || draft.payValueCents != null">券面价值 {{ money(draft.faceValueCents) }} · 消费者实付 {{ money(draft.payValueCents) }}</p>
        <p v-if="draft.validation === 'PASS'">预算等约束已通过校验，活动效果仍待观察。</p>
        <p v-else>提交前须核对预算、发放数量与适用门店，活动效果仍待观察。</p>
        <p v-if="draft.riskCodes?.length">
          需关注 {{ draft.riskCodes.map(code => riskLabels[code] ?? '数据与活动条件需复核').join('、') }}
        </p>
        <dl v-if="draft.previousTerms" class="metrics">
          <div><dt>上一版每张优惠</dt><dd>{{ money(draft.previousTerms.discountCents) }}</dd></div>
          <div><dt>上一版最高优惠成本</dt><dd>{{ money(draft.previousTerms.costCents) }}</dd></div>
          <div><dt>上一版预算上限</dt><dd>{{ money(draft.previousTerms.budgetCents) }}</dd></div>
        </dl>
        <template v-if="draft.evidenceRefs?.length">
          <h4>引用证据</h4>
          <ul>
            <li v-for="reference in draft.evidenceRefs" :key="reference"><code>{{ reference }}</code></li>
          </ul>
        </template>
      </div>
    </details>
  </section>

  <section v-if="proposal" class="business-card" data-testid="copilot-proposal">
    <header>
      <h3>营销提案与隔离审批</h3>
      <el-tag effect="plain" type="info">{{ copilotProposalStatus(proposal.status) }}</el-tag>
    </header>
    <dl class="metrics">
      <div><dt>适用门店</dt><dd>{{ shopName(proposal.shopId) }}</dd></div>
      <div><dt>提案版本</dt><dd>{{ proposal.version }}</dd></div>
      <div><dt>预算预留上限</dt><dd>{{ money(proposal.amountCents) }}</dd></div>
    </dl>
    <p v-if="conversation.stage === 'OWNER_APPROVAL_INTERRUPT'">
      {{ proposal.canDecide ? '请核对当前版本后，使用下方的 OWNER 审批操作。' : '等待具备权限的门店 OWNER 审批。' }}
    </p>
  </section>

  <section v-if="published" class="business-card" data-testid="copilot-campaign">
    <header><h3>隔离活动券已发布</h3><el-tag effect="plain" type="success">隔离活动券</el-tag></header>
    <p>{{ formatDateTime(published.startsAt) }} 至 {{ formatDateTime(published.endsAt) }}</p>
    <details>
      <summary>查看发布记录</summary>
      <dl class="metrics disclosure">
        <div v-if="published.campaignId"><dt>活动编号</dt><dd>{{ published.campaignId }}</dd></div>
        <div><dt>券编号</dt><dd>{{ published.voucherId }}</dd></div>
      </dl>
    </details>
  </section>

  <section v-if="review" class="business-card" data-testid="copilot-review">
    <header><h3>活动复盘</h3><el-tag effect="plain" type="info">观察结果</el-tag></header>
    <p v-if="review.observedAt">数据截至 {{ formatDateTime(review.observedAt) }}</p>
    <dl v-if="review.evidence?.length" class="metrics">
      <div v-for="fact in review.evidence" :key="fact.id">
        <dt>{{ reviewMetric(fact.metric) }}</dt><dd>{{ fact.value }}</dd>
      </div>
    </dl>
    <ul v-if="review.findings?.length" class="findings">
      <li v-for="finding in review.findings" :key="finding.statement">{{ finding.statement }}</li>
    </ul>
    <details>
      <summary>查看交易证据与观察范围</summary>
      <div class="disclosure">
        <ul>
          <li v-for="fact in review.evidence" :key="fact.id">
            {{ reviewMetric(fact.metric) }} · {{ fact.value }} · {{ fact.source }} · <code>{{ fact.id }}</code>
          </li>
        </ul>
        <p v-for="limitation in review.limitations" :key="limitation">{{ limitation }}</p>
      </div>
    </details>
  </section>
</template>

<style scoped>
.business-card { min-width: 0; padding: 1rem; border: 1px solid var(--line-strong); border-radius: var(--radius); background: var(--surface-soft); color: var(--ink-2); }
header { display: flex; align-items: start; justify-content: space-between; flex-wrap: wrap; gap: .5rem; }
h3 { margin: 0; color: var(--ink); font-size: 1rem; }
h4 { margin: .6rem 0; color: var(--ink); }
p { margin: .5rem 0; }
.findings { display: grid; gap: .35rem; margin: .6rem 0; padding-left: 1.25rem; }
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(8.5rem, 100%), 1fr)); gap: .5rem; margin: .75rem 0; }
.metrics div { padding: .55rem .65rem; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-sm); }
dt { color: var(--muted); font-size: .78rem; }
dd { margin: .12rem 0 0; color: var(--ink); font-weight: 650; overflow-wrap: anywhere; }
summary { cursor: pointer; color: var(--brand-700); font-weight: 600; }
.disclosure { padding-top: .65rem; }
code { overflow-wrap: anywhere; }
</style>
