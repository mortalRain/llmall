<script setup lang="ts">
import { ref, watch } from 'vue'
import { merchantReview, type DiscountStrategy, type DiscountShadowDecision } from '@/api/merchantAgent'

const props=defineProps<{ taskId:string; shopId:string; userId:string
  reportHash?:string; checkpointId?:string; reviewId?:string }>()
const result=ref<DiscountStrategy>()
const shadow=ref<DiscountShadowDecision[]>([])
const shadowCodes: Record<string,string> = {
  STOCK_LIMITED_VOUCHER_PLAN:'新增优惠券', EXPAND_VOUCHER_AUDIENCE:'扩大优惠范围',
  LOWER_VOUCHER_THRESHOLD:'降低优惠门槛', EXISTING_VOUCHER_REDEMPTION:'已发券核销',
  CONTENT_OPERATIONS:'内容经营建议', REFUND_RECONCILIATION:'退款核对', COLLECT_EVIDENCE:'补充证据',
}
const shadowStates: Record<string,string> = {
  WOULD_BLOCK_DISCOUNT_ISSUANCE:'影子拦截新增优惠',
  WOULD_REQUIRE_REFUND_RECONCILIATION:'影子要求先核对退款',
  WOULD_REQUIRE_EVIDENCE:'影子要求先补充证据',
  WOULD_BLOCK_BY_REVIEW_STATE:'影子复核阻断',
  WOULD_PASS_TO_EXISTING_GATES:'继续原有门禁',
  OUT_OF_SCOPE_NON_DISCOUNT:'沿用非优惠流程',
}
const labels: Record<string,string> = {
  DESIGN_ELIGIBLE:'可提交策略质量验证', REVIEW_REQUIRED:'等待当前 OWNER 确认',
  REFUND_RECONCILIATION_FIRST:'优先核对退款', NEEDS_EVIDENCE:'需补充证据',
  NO_ACTION:'无需额外处理', NOT_APPLICABLE:'不适用', DEFERRED:'已暂缓',
  PAUSE_NEW_ISSUANCE:'研究建议：暂缓新增发放，保留已发优惠权益',
  HOLD_CURRENT_POLICY:'保持现有优惠政策', COLLECT_EVIDENCE:'补齐双窗口支付与优惠账本',
  NARROW_ELIGIBILITY:'缩小优惠适用范围', REDUCE_DISCOUNT_CAP:'降低单次优惠上限',
  VERIFIED_SEGMENT_SCOPE_AND_COVERAGE:'需要核验客群范围与覆盖',
  VALIDATED_ACTION_LEVEL_COUNTERFACTUAL:'需要针对该动作的反事实验证',
  REFUND_OR_LEDGER_UNRESOLVED:'退款或账本仍待对账',
  DUAL_WINDOW_SOURCE_OR_SAMPLE_INCOMPLETE:'双窗口账本应完整，每窗至少 30 笔成功支付',
  LATEST_OWNER_CONFIRMATION_REQUIRED:'需要此报告的最新 OWNER 确认',
  VERIFIED_SYNTHETIC_OBSERVATION:'合成账本已核验', INCOMPLETE:'证据不完整',
  REVIEWED_NO_TRIGGER:'已对账，未触发退款优先', UNRESOLVED:'尚待处理', UNKNOWN:'待核验',
  paidOrderCount:'支付订单量', actualDiscountCents:'实际优惠', paidAmountCents:'实付',
  refundAmountCents:'退款', netReceiptsCents:'净收款', discountCostShareBps:'优惠成本占比',
  avgDiscountPerPaidOrderCentsFloor:'单笔平均优惠',
}
const label = (key?: string) => key ? labels[key] ?? key : '—'
watch(() => [props.taskId,props.shopId,props.userId,props.reportHash,props.checkpointId,props.reviewId],async (_, _old, cleanup) => {
  result.value=undefined
  shadow.value=[]
  let active=true
  cleanup(() => { active=false })
  if (!props.reportHash || !props.checkpointId) return
  const {taskId,shopId,userId,reportHash,checkpointId,reviewId}=props
  try {
    const data=await merchantReview.discountStrategy(taskId,shopId,userId)
    const pin=data.binding
    if (active && pin?.taskId===taskId && pin.shopId===shopId && pin.reportHash===reportHash &&
        pin.checkpointId===checkpointId && pin.reviewId===(reviewId??null) &&
        (data.support!=='INCOMPLETE' || data.eligibility?.reviewState==='DEFERRED' || data.refundRisk==='UNRESOLVED')) result.value=data
    const audit=await merchantReview.discountShadow(taskId,shopId,userId)
    if (active && audit.status==='SHADOW_ONLY' && audit.decisions.every(pin => pin.taskId===taskId &&
        pin.shopId===shopId && pin.reportHash===reportHash && pin.checkpointId===checkpointId &&
        pin.reviewId===(reviewId??null))) shadow.value=audit.decisions
  } catch {
    // Original report data remains visible if research verification fails.
  }
},{immediate:true})
</script>

<template>
  <section v-if="result?.eligibility" class="strategy-design" aria-label="优惠暴露控制策略设计">
    <h4>优惠暴露控制策略设计</h4>
    <p>策略设计候选 · 尚未注册正式策略 · 尚未验证真实经营效果 · 不自动执行</p>
    <p>研究状态：{{ label(result.eligibility.reviewState==='DEFERRED'?'DEFERRED':result.eligibility.status) }}</p>
    <p>{{ label(result.recommendedAction) }}</p>
    <p>适用条件：双窗口账本对账、每窗至少 30 笔成功支付、当前 OWNER 确认、退款风险已处理。</p>
    <p>证据支持：{{ label(result.support) }}。退款风险：{{ label(result.refundRisk) }}。</p>
    <ul v-if="result.eligibility.unmetConditions.length">
      <li v-for="reason in result.eligibility.unmetConditions" :key="reason">{{ label(reason) }}</li>
    </ul>
    <ul v-if="result.designOptions?.length">
      <li v-for="option in result.designOptions" :key="option.action">{{ label(option.action) }} · {{ option.missing.map(label).join('、') }}</li>
    </ul>
    <p>影响指标：{{ result.impactMetrics?.map(label).join('、') }}。这里展示观察指标与守门条件，尚无效果预测。</p>
    <p>商品成本数据：未核验。利润证据：{{ result.profitabilityEvidenceStatus }}。Holdout：仅预注册设计。</p>
    <section v-if="shadow.length" aria-label="优惠护栏影子判断">
      <h5>优惠护栏影子判断</h5>
      <p>仅供对照。原策略仍需独立校验，页面不预留预算或执行操作。</p>
      <ul>
        <li v-for="row in shadow.filter(item => item.strategyCode in shadowCodes)" :key="row.strategyCode">
          {{ shadowCodes[row.strategyCode] }} · {{ shadowStates[row.guardrailDecision] ?? row.guardrailDecision }}
        </li>
      </ul>
    </section>
    <details><summary>决策摘要</summary><code>{{ result.decisionHash }}</code></details>
  </section>
</template>

<style scoped>
.strategy-design { border: 1px solid #ccdbe5; background: #f5f9fc; border-radius: 12px; padding: 16px; overflow-wrap:anywhere; }
.strategy-design ul { padding-left: 20px; }
</style>
