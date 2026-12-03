<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { isAxiosError } from 'axios'
import { merchantReview, type ContributionRatio, type MerchantContributionReadModel } from '@/api/merchantAgent'

const props = defineProps<{taskId:string; shopId:string; userId:string; reviewReceipt?:unknown}>()
const report = ref<MerchantContributionReadModel>()
const historical = ref(false)
const previous = ref(false)
const state = ref('')
const evidenceReason = ref('')
let revision = 0
const windowData = computed(() => previous.value ? report.value?.previousWindow : report.value?.currentWindow)
const groups = [
  { label:'经营收入', fields:[['totalGrossMerchandise','商品原始销售金额'],['totalCustomerPaid','客户实付'],
    ['totalMerchantDiscount','商家承担优惠'],['totalPlatformSubsidy','平台补贴'],['totalRefund','退款'],
    ['totalPlatformSubsidyReversal','补贴冲回'],['totalNetSales','净销售收入']] },
  { label:'贡献毛利', fields:[['totalCOGS','商品成本'],['totalInventoryRecovery','库存回收'],
    ['totalPlatformCommission','平台佣金'],['totalPaymentFee','支付手续费'],['totalFulfillmentCost','履约变动成本'],
    ['totalOtherVariableCost','其他变动成本'],['totalContribution','贡献毛利']] },
]
const notices:Record<string,string> = {
  OWNER_REVOKED:'OWNER_REVOKED · 当前 OWNER 权限无效',
  STALE_REPORT:'STALE_REPORT · 此报告已归档或版本失效',
  STALE_REVIEW:'STALE_REPORT · 当前复核版本已变化',
  UNAVAILABLE:'当前报告暂无法读取合成经营账本',
  CONTRIBUTION_PENDING:'CONTRIBUTION_PENDING · 等待报告提交后的账本处理',
  CONTRIBUTION_BUILDING:'CONTRIBUTION_BUILDING · 正在生成合成账本',
  CONTRIBUTION_NEEDS_EVIDENCE:'CONTRIBUTION_NEEDS_EVIDENCE · 证据不足，暂不生成账本',
  CONTRIBUTION_RETRYABLE_FAILURE:'CONTRIBUTION_RETRYABLE_FAILURE · 协调器将重试',
  CONTRIBUTION_FAILED_FINAL:'CONTRIBUTION_FAILED_FINAL · 账本生成失败',
  LOADING:'正在读取合成经营账本',
}
const insights:Record<string,string> = {
  '707':'模拟场景 · 暂停新增优惠后，订单减少 16 笔，净销售收入减少 52,983 分，贡献毛利减少 17,435 分。',
  '708':'模拟场景 · 维持现行策略。',
  '709':'REFUND_RECONCILIATION_FIRST · 优先核对退款。',
  '717':'NEEDS_EVIDENCE · 29 笔有效支付，当前样本不足。',
  '718':'模拟资金承担方对照 · 相同客户实付下，全部商家承担时合成贡献毛利为 90,169 分，全部平台承担时为 124,414 分。',
  '719':'REFUND_RECONCILIATION_FIRST · 优惠与退款共同变化时优先核对退款。',
  '303':'DEFERRED · 历史兼容克隆，复核暂缓。',
}

function cents(value:unknown):string {
  if (typeof value!=='number' || !Number.isSafeInteger(value)) return '— 缺失'
  const digits=String(Math.abs(value)).padStart(3,'0')
  return (value<0?'−':'')+'¥'+digits.slice(0,-2).replace(/\B(?=(\d{3})+(?!\d))/g,',')+'.'+digits.slice(-2)
}

function percentage(ratio:ContributionRatio):string {
  if (ratio.status!=='COMPUTABLE' || ratio.numerator===null || ratio.denominator<=0) return 'NOT_COMPUTABLE · 无法计算'
  const numerator=BigInt(ratio.numerator)
  const denominator=BigInt(ratio.denominator)
  const absolute=numerator<BigInt(0)?-numerator:numerator
  const basis=(absolute*BigInt(10000)+denominator/BigInt(2))/denominator
  const digits=basis.toString().padStart(3,'0')
  return (numerator<BigInt(0)?'−':'')+digits.slice(0,-2)+'.'+digits.slice(-2)+'%'
}

async function refresh() {
  const identity={task:props.taskId,shop:props.shopId,actor:props.userId,old:historical.value}
  const request=++revision
  report.value=undefined
  evidenceReason.value=''
  if (!identity.shop) return
  state.value='LOADING'
  try {
    const response=await merchantReview.contribution(identity.task,identity.shop,identity.actor,identity.old)
    if (request!==revision) return
    if (response.contractVersion!=='merchant-contribution-read-model.v1' || response.scope!=='SYNTHETIC_ONLY'
        || response.taskId!==identity.task || response.shopId!==identity.shop || response.historical!==identity.old)
      throw new Error('CONTRIBUTION_BINDING')
    if (response.contributionStatus && response.contributionStatus!=='CONTRIBUTION_PUBLISHED') {
      state.value=response.contributionStatus
      evidenceReason.value=response.reason ?? ''
      return
    }
    report.value=response
    state.value=''
  } catch (failure) {
    if (request!==revision) return
    const status=isAxiosError(failure)?failure.response?.status:undefined
    const detail=isAxiosError(failure)?failure.response?.data?.message ?? failure.response?.data?.msg:undefined
    state.value=status===401||status===403?'OWNER_REVOKED':
      status===409?(detail==='STALE_REVIEW'?'STALE_REVIEW':'STALE_REPORT'):'UNAVAILABLE'
  }
}

watch(() => [props.taskId,props.shopId,props.userId],() => {
  previous.value=false
  historical.value=false
  void refresh()
},{immediate:true})
watch(() => props.reviewReceipt,() => { if (!historical.value) void refresh() })
function readHistorical() { historical.value=true; void refresh() }
onMounted(() => window.addEventListener('focus',refresh))
onUnmounted(() => { revision++; window.removeEventListener('focus',refresh) })
</script>

<template>
  <section class="contribution" aria-label="商家经营经济分析">
    <h4>商家经营经济分析</h4>
    <p class="notice"><strong>SYNTHETIC ONLY</strong> · 合成经营数据，仅供研究。真实盈利证据尚未建立。贡献毛利不等于净利润。</p>
    <p v-if="state" role="status">{{ notices[state] }}
      <span v-if="evidenceReason==='COGS_MISSING'"> · COGS 缺失，等待商品成本。</span>
      <span v-else-if="evidenceReason==='PAID_SAMPLE_LT_30'"> · 某一统计窗口有效支付不足 30 笔。</span>
      <button v-if="state==='STALE_REPORT' && !historical" type="button" @click="readHistorical">读取历史账本</button>
    </p>
    <template v-if="report && windowData">
      <p v-if="report.historical" data-testid="contribution-history">HISTORICAL · 历史账本</p>
      <div class="window-select" aria-label="统计窗口">
        <button type="button" :aria-pressed="!previous" @click="previous=false">当前窗口</button>
        <button type="button" :aria-pressed="previous" @click="previous=true">上期窗口</button>
        <span>{{ windowData.dates.join(' 至 ') }}（截止日不含）</span>
      </div>
      <div class="figures">
        <div v-for="group in groups" :key="group.label">
          <h5>{{ group.label }}</h5>
          <dl>
            <template v-for="[field,label] in group.fields" :key="field">
              <dt>{{ label }}</dt><dd :data-testid="field">{{ cents(windowData[field]) }}</dd>
            </template>
            <template v-if="group.label==='贡献毛利'">
              <dt>贡献毛利率</dt><dd data-testid="marginRate">{{ percentage(windowData.contributionMarginRate) }}</dd>
              <dt>退款率</dt><dd>{{ percentage(windowData.refundRate) }}</dd>
            </template>
          </dl>
        </div>
      </div>
      <h5>证据质量</h5>
      <p>成功支付 {{ windowData.paidOrderCount }} 笔 · {{ windowData.sampleStatus==='ADEQUATE'?'样本充分':'NEEDS_EVIDENCE · 样本不足' }}</p>
      <p>{{ windowData.cogsCoverageStatus==='COGS_MISSING'?'COGS_MISSING · 缺商品成本，贡献毛利无法计算':'COGS 完整' }} · 退款账本已对账</p>
      <p>来源状态 {{ windowData.evidenceStatus }} · 报告版本 {{ report.reportVersion }} · 复核版本 {{ report.reviewVersion }}</p>
      <p v-if="!report.financialEvidenceBundleHash && insights[report.insight]" class="notice">{{ insights[report.insight] }}</p>
      <details>
        <summary>报告与账本证据</summary>
        <dl>
          <dt>报告摘要</dt><dd>{{ report.reportHash }}</dd>
          <dt>Checkpoint</dt><dd>{{ report.checkpointId }}</dd>
          <dt>账本摘要</dt><dd>{{ report.ledgerHash }}</dd>
          <dt>原始账本报告</dt><dd>{{ report.sourceLedgerReportHash }}</dd>
          <dt>原始账本 Checkpoint</dt><dd>{{ report.sourceLedgerCheckpointId }}</dd>
          <dt>贡献毛利率原始值</dt><dd>{{ windowData.contributionMarginRate.numerator ?? '缺失' }} / {{ windowData.contributionMarginRate.denominator }}</dd>
        </dl>
        <p>金额按整数分转为元并保留两位小数。百分比四舍五入到两位小数。</p>
      </details>
    </template>
  </section>
</template>

<style scoped>
.contribution { margin-block: 1rem; padding: 1rem; border: 1px solid #c6d8da; border-radius: .65rem; background: #f3f9f9; }
h4, h5 { margin: 0 0 .6rem; font-size: 1rem; }
.notice { padding: .6rem .8rem; background: #fff5db; border-left: 3px solid #ac7520; color: #443518; }
.figures { display: grid; grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr)); gap: 1rem; margin-block: 1rem; }
.figures > div { background: #fff; padding: .8rem; border-radius: .45rem; }
dl { display: grid; grid-template-columns: 1fr auto; gap: .3rem .5rem; margin: 0; }
dd { margin: 0; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.window-select { display: flex; align-items: center; flex-wrap: wrap; gap: .45rem; }
button[aria-pressed='true'] { background: #275550; color: white; }
details { margin-top: .75rem; overflow-wrap: anywhere; }
details dl { grid-template-columns: minmax(6rem, auto) minmax(0, 1fr); }
</style>
