<script setup lang="ts">
import { ref, watch } from 'vue'
import { merchantReview, type DiscountResearch } from '@/api/merchantAgent'

const props = defineProps<{
  taskId: string; shopId: string; userId: string
  reportHash?: string; checkpointId?: string; reviewId?: string
}>()
const result = ref<DiscountResearch>()
const states: Record<string, string> = {
  READY_FOR_WP9_DESIGN: '可进入 WP9 候选设计',
  BLOCKED_BY_REVIEW_STATE: '待 OWNER 确认或复核暂缓',
  NEEDS_RECONCILIATION: '需核对退款或账本',
  NEEDS_EVIDENCE: '需补充证据',
  NOT_APPLICABLE: '不适用',
  COST_PRESSURE_REVIEW: '优惠成本异常',
  REFUND_RECONCILIATION_REQUIRED: '退款增长，需优先核对',
  NORMAL_COST_RANGE: '成本范围正常',
  COLLECT_EVIDENCE: '有效支付样本不足',
  NO_ACTION: '无需处理',
}
const rows = [
  ['issuedCount','发放数量'], ['claimedCount','领取数量'], ['redemptionCount','核销数量'],
  ['paidOrderCount','有效支付订单'], ['actualDiscountCents','实际优惠（分）'],
  ['grossBeforeDiscountCents','优惠前金额（分）'], ['paidAmountCents','实付（分）'],
  ['legacyFullRefundCents','已关联全额退款（分）'], ['researchPartialRefundCents','已关联部分退款（分）'],
  ['netReceiptsCents','净收款（分）'], ['discountCostShareBps','优惠成本占比（基点）'],
  ['refundShareBps','退款占比（基点）'],
]
const label = (status: string) => states[status] ?? status
watch(() => [props.taskId,props.shopId,props.userId,props.reportHash,props.checkpointId,props.reviewId], async (_, _old, cleanup) => {
  result.value=undefined
  let active=true
  cleanup(() => { active=false })
  const { taskId, shopId, userId, reportHash, checkpointId, reviewId } = props
  try {
    const data=await merchantReview.discountResearch(taskId,shopId,userId)
    if (active && data.taskId===taskId && data.shopId===shopId && data.reportHash===reportHash &&
        data.checkpointId===checkpointId && (data.reviewId??null)===(reviewId??null) &&
        (data.ledger || data.status==='BLOCKED_BY_REVIEW_STATE')) result.value=data
  } catch {
    // The workbench can continue to show the original report.
  }
}, { immediate:true })
</script>

<template>
  <section v-if="result?.assessment" class="discount-research" aria-label="优惠成本研究预览">
    <h4>优惠成本研究预览</h4>
    <p>研究候选 · 模拟评估 · 非正式营销提案 · 不自动执行</p>
    <p v-if="!result.ledger && result.qualification?.reviewState==='DEFERRED'">已暂缓</p>
    <template v-else>
      <p>成本状态：{{ label(result.assessment.status) }} · 资格：{{ label(result.status) }}</p>
      <p>效果证据：{{ result.assessment.effectEvidenceStatus }} · 每窗口最低有效支付 {{ result.assessment.minimumPaidPerWindow }} 笔</p>
      <p v-if="result.ledger">账本：{{ result.ledger.reconciliationStatus==='RECONCILED'?'已对账':'待对账' }}</p>
      <table v-if="result.assessment.metrics && result.ledger">
        <caption>优惠、支付与退款（起日包含，止日排除）</caption>
        <thead><tr><th scope="col">指标</th><th scope="col">{{ result.ledger.previousWindow.join(' 至 ') }}</th>
          <th scope="col">{{ result.ledger.currentWindow.join(' 至 ') }}</th></tr></thead>
        <tbody><tr v-for="[metric,text] in rows" :key="metric"><th scope="row">{{ text }}</th>
          <td>{{ result.assessment.metrics.previous?.[metric] ?? '—' }}</td>
          <td>{{ result.assessment.metrics.current?.[metric] ?? '—' }}</td></tr></tbody>
      </table>
      <ul v-if="result.assessment.issues.length">
        <li v-for="issue in result.assessment.issues" :key="issue">{{ issue }}</li>
      </ul>
      <p v-for="risk in result.assessment.uncertainties" :key="risk">{{ risk }}</p>
      <details v-if="result.ledger"><summary>账本与资格摘要</summary>
        <p>账本 <code>{{ result.ledger.ledgerHash }}</code></p>
        <p>资格 <code>{{ result.qualification?.qualificationHash }}</code></p>
      </details>
    </template>
  </section>
</template>

<style scoped>
.discount-research { border: 1px solid #d4dfd9; background: #f7faf8; border-radius: 12px; padding: 16px; overflow-wrap: anywhere; }
table { width: 100%; border-collapse: collapse; text-align: right; font-variant-numeric: tabular-nums; }
caption, th[scope='row'] { text-align: left; }
th, td { padding: 6px; border-bottom: 1px solid #d4dfd9; }
</style>
