<script setup lang="ts">
import { ref, watch } from 'vue'
import { merchantReview } from '@/api/merchantAgent'
import type { ActionPlanOutcome, MerchantReviewRecord } from '@/api/merchantAgent'

const props=defineProps<{taskId: string; shopId: string; signalCode: string; signalHash: string;
  reportHash?: string; checkpointId?: string; current?: MerchantReviewRecord; historical: MerchantReviewRecord | null;
  userId: string; pending: boolean}>()
const emit=defineEmits<{ current: [] }>()
const outcome=ref<ActionPlanOutcome>()
const loading=ref(false)
const failed=ref(false)
let sequence=0

const states: Record<string,string>={
  OWNER_CONFIRMED:'OWNER 已确认', DISPUTED:'存在异议 · 需要核查', EVIDENCE_PENDING:'待补充证据',
  DEFERRED:'已暂缓', REVIEW_PENDING:'待 OWNER 复核', COLLECT_EVIDENCE:'证据不足', NO_ACTION:'无需额外行动',
}
const metricNames: Record<string,string>={
  createdOrderCount:'创建订单',paidOrderCount:'成功支付订单',repeatPurchaseRate:'全体买家同窗复购率',
  pv:'页面访问量 PV',refundAmountCents:'退款',discountExposureCents:'优惠暴露金额',
  succeededPaymentCents:'成功支付金额',netReceiptsCents:'净收款',averagePaidOrderValue:'已支付订单客单价',
}

function display(metric: string,value: unknown) {
  if (typeof value==='number') return metric.endsWith('Cents') ? '¥'+(value/100).toFixed(2) : String(value)
  if (value && typeof value==='object') {
    if ('floorCents' in value && typeof value.floorCents==='number') return '¥'+(value.floorCents/100).toFixed(2)
    if ('basisPointsFloor' in value && typeof value.basisPointsFloor==='number') return (value.basisPointsFloor/100).toFixed(2)+'%'
  }
  return '—'
}

async function load() {
  const request=++sequence
  outcome.value=undefined
  failed.value=false
  loading.value=false
  if (!props.reportHash || !props.checkpointId || props.pending) return
  const historical=props.historical
  const record=historical ?? props.current
  const report=props.reportHash
  const signal=historical?.signalCode ?? props.signalCode
  loading.value=true
  try {
    const result=await merchantReview.actionPlans(props.taskId,props.shopId,props.userId,historical
      ? {signalCode:signal,reviewVersion:historical.reviewVersion} : undefined)
    if (request!==sequence) return
    if (result.contractVersion!=='merchant-action-plan.v1' || result.taskId!==props.taskId
        || result.shopId!==props.shopId || result.view!==(historical?'HISTORICAL_REVIEW':'CURRENT_REVIEW'))
      throw new Error('ACTION_PLAN_SCOPE')
    const entry=result.outcomes.find(item=>item.signalCode===signal)
    if (!entry || entry.reportHash!==report || entry.checkpointId!==props.checkpointId ||
        entry.signalHash!==props.signalHash || entry.reviewId!==(record?.reviewId ?? null)
        || entry.reviewVersion!==(record?.reviewVersion ?? null)) throw new Error('ACTION_PLAN_BINDING')
    if (entry.plan && (entry.plan.budgetImpact!=='ZERO_SPEND' || entry.plan.executionMode!=='MANUAL_REVIEW_ONLY'))
      throw new Error('ACTION_PLAN_BOUNDARY')
    outcome.value=entry
  } catch {
    if (request===sequence) failed.value=true
  } finally {
    if (request===sequence) loading.value=false
  }
}
watch(() => [props.taskId,props.shopId,props.signalCode,props.signalHash,props.reportHash,props.checkpointId,
  props.current?.reviewId,props.historical?.reviewId,props.pending], () => void load(), {immediate:true})
</script>

<template>
  <section class="action-plan" aria-labelledby="merchant-action-plan">
    <header>
      <h4 id="merchant-action-plan">经营行动方案</h4>
      <p>人工经营辅助方案 · 非正式营销提案 · 不自动执行</p>
    </header>
    <p v-if="historical" class="history">历史复核第 {{ historical.reviewVersion }} 版
      <button type="button" @click="emit('current')">返回当前方案</button>
    </p>
    <p v-if="pending" role="status">复核尚待确认。</p>
    <p v-else-if="loading" role="status">正在核对报告和复核版本…</p>
    <p v-else-if="failed" role="status">无法核验当前方案。 <button type="button" @click="load">重试读取</button></p>
    <template v-else-if="outcome">
      <p><strong>{{ states[outcome.status] ?? outcome.status }}</strong> · {{ states[outcome.decisionState] ?? outcome.decisionState }}</p>
      <p v-if="!outcome.plan">{{ outcome.explanation }}</p>
      <article v-else :data-action-type="outcome.plan.actionType">
        <h5>{{ outcome.plan.actionTitle }}</h5>
        <p>{{ outcome.plan.businessProblem }}</p>
        <p>预算影响 <strong>零支出</strong> · 复核版本 {{ outcome.reviewVersion ?? '待复核' }}</p>
        <p v-if="outcome.plan.sampleGate">
          当前成功支付 {{ outcome.plan.sampleGate.currentPaid ?? '未知' }} 笔 · 每窗门槛 {{ outcome.plan.sampleGate.minimumPerWindow }} 笔
        </p>
        <table v-if="outcome.plan.observations.length">
          <thead><tr><th scope="col">已发布指标</th><th scope="col">上期</th><th scope="col">本期</th></tr></thead>
          <tbody><tr v-for="fact in outcome.plan.observations" :key="fact.metric">
            <th scope="row">{{ metricNames[fact.metric] ?? fact.metric }}</th>
            <td>{{ display(fact.metric,fact.previous.value) }}</td><td>{{ display(fact.metric,fact.current.value) }}</td>
          </tr></tbody>
        </table>
        <h5>人工核查步骤</h5>
        <ol><li v-for="step in outcome.plan.actionSteps" :key="step">{{ step }}</li></ol>
        <p><strong>预期观察</strong> {{ outcome.plan.expectedObservation }}</p>
        <details>
          <summary>证据、材料与停止条件</summary>
          <h5>需核对或补充的材料</h5><ul><li v-for="item in outcome.plan.requiredEvidence" :key="item">{{ item }}</li></ul>
          <h5>风险与不确定性</h5><ul><li v-for="item in outcome.plan.riskReasons" :key="item">{{ item }}</li></ul>
          <h5>停止条件</h5><ul><li v-for="item in outcome.plan.stopConditions" :key="item">{{ item }}</li></ul>
          <dl>
            <dt>报告</dt><dd><code>{{ outcome.plan.reportHash }}</code></dd>
            <dt>Checkpoint</dt><dd><code>{{ outcome.plan.checkpointId }}</code></dd>
            <dt>信号</dt><dd><code>{{ outcome.plan.signalHash }}</code></dd>
            <dt>方案摘要</dt><dd><code>{{ outcome.plan.planHash }}</code></dd>
            <dt>目录与规则</dt><dd>{{ outcome.plan.catalogVersion }} · {{ outcome.plan.ruleVersion }}</dd>
          </dl>
          <ul class="evidence"><li v-for="item in outcome.plan.evidenceRefs" :key="item"><code>{{ item }}</code></li></ul>
        </details>
      </article>
    </template>
  </section>
</template>

<style scoped>
.action-plan { border:1px solid #cbd9e2; border-radius:8px; padding:.85rem; margin:.9rem 0; overflow-wrap:anywhere; }
header { padding-left:.65rem; border-left:3px solid #12615d; }
h4,h5,p { margin:0 0 .45rem; }
h5 { font-size:1rem; }
table { width:100%; text-align:left; border-collapse:collapse; margin:.6rem 0; }
th,td { border-bottom:1px solid #e0e8ee; padding:.38rem; }
ol,ul { padding-left:1.5rem; }
.evidence { max-height:12rem; overflow:auto; }
dd { margin:0 0 .35rem; }
.history { color:#486173; }
</style>
