import type { MarketingStoreEvidence } from '@/api/merchantAgent'

type Period = 'previous' | 'current'
type Unit = 'count' | 'cents' | 'bps'
export interface ReviewFact { label: string; previous: string; current: string; change: string }

const format = (value: number, unit: Unit) => unit === 'bps' ? (value / 100).toFixed(2) + '%'
  : unit === 'cents' ? '¥' + (value / 100).toFixed(2) : String(value)

function pair(label: string, a: unknown, b: unknown, unit: Unit = 'count'): ReviewFact {
  const available = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
  const change = available(a) && available(b) ? b - a : null
  return {
    label, previous: available(a) ? format(a,unit) : '—', current: available(b) ? format(b,unit) : '—',
    change: change === null ? '—' : (change > 0 ? '+' : '') +
      (unit === 'bps' ? (change / 100).toFixed(2) + ' 个百分点' : format(change,unit)),
  }
}

export function reviewFacts(row: MarketingStoreEvidence, code: string): ReviewFact[] {
  const signals = row.businessSignal
  const periods = row.wp10Metrics?.periods as Partial<Record<Period,Record<string,{value: unknown}>>> | undefined
  const metric = (period: Period, field: string) => periods?.[period]?.[field]?.value
  const metricPair = (label: string, field: string, unit: Unit = 'count') =>
    pair(label,metric('previous',field),metric('current',field),unit)
  const basisPoints = (period: Period, field: string) =>
    (metric(period,field) as { basisPointsFloor?: number } | null)?.basisPointsFloor
  switch (code) {
    case 'PAYMENT_CONVERSION_DECLINE': return [
      pair('支付转化率',signals?.comparisons?.paymentConversionBps[0],signals?.comparisons?.paymentConversionBps[1],'bps'),
      metricPair('创建订单','createdOrderCount'), metricPair('成功支付订单','paidOrderCount'),
    ]
    case 'OLD_CUSTOMER_REPEAT_DECLINE': {
      const cohort = signals?.cohort?.proof
      return [pair('固定历史老客队列',cohort?.knownOldCustomerCount,cohort?.knownOldCustomerCount),
        pair('活跃老客',cohort?.windows.previous.activeOldCustomers,cohort?.windows.current.activeOldCustomers),
        pair('同窗至少两次支付的老客',cohort?.windows.previous.repeatOldCustomers,cohort?.windows.current.repeatOldCustomers),
        pair('全体买家同窗复购率',basisPoints('previous','repeatPurchaseRate'),basisPoints('current','repeatPurchaseRate'),'bps')]
    }
    case 'EXCESSIVE_DISCOUNT_COST': return [
      pair('优惠暴露占比',signals?.comparisons?.paidDiscountExposureBps[0],signals?.comparisons?.paidDiscountExposureBps[1],'bps'),
      metricPair('优惠暴露金额','discountExposureCents','cents'),
    ]
    case 'TRAFFIC_UP_NET_RECEIPTS_DOWN': return [
      metricPair('页面访问量 PV','pv'), metricPair('净收款','netReceiptsCents','cents'),
      metricPair('退款','refundAmountCents','cents'), metricPair('优惠暴露金额','discountExposureCents','cents'),
    ]
    case 'STABLE_OPERATIONS': return [
      metricPair('成功支付订单','paidOrderCount'), metricPair('页面访问量 PV','pv'), metricPair('净收款','netReceiptsCents','cents'),
    ]
    case 'INSUFFICIENT_EVIDENCE': return [metricPair('成功支付订单','paidOrderCount')]
    default: return []
  }
}

export const reviewExplanations: Record<string,{title: string; type: string; basis: string; advice: string; uncertainty: string}> = {
  PAYMENT_CONVERSION_DECLINE: {title:'支付转化下降',type:'支付漏斗',
    basis:'比较两窗内同口径的已支付订单数与创建订单数。',
    advice:'先检查下单到支付的漏斗，定位需要核实的环节。',uncertainty:'转化变化可由多种因素造成，现有证据无法确定原因。'},
  OLD_CUSTOMER_REPEAT_DECLINE: {title:'历史老客复购下降',type:'客户复购',
    basis:'固定队列取上期开始前有成功支付记录的买家。活跃与重复支付分别计数，全体买家同窗复购率单独列出。',
    advice:'复核老客回访与复购，重点核对固定队列。',uncertainty:'本期未支付无法据此认定客户已流失。'},
  EXCESSIVE_DISCOUNT_COST: {title:'优惠成本异常',type:'优惠成本',
    basis:'优惠暴露金额按同窗已付商品总额计算占比，并比较变化。',
    advice:'复核优惠成本，暂停扩大优惠。',uncertainty:'当前比例不足以确认单个活动的净收益。'},
  TRAFFIC_UP_NET_RECEIPTS_DOWN: {title:'客流上升、净收款下降',type:'流量与收入',
    basis:'两窗 PV 与净收款方向背离。并列核对退款与优惠暴露，不跨源推断因果。',
    advice:'复核净收款、退款和优惠明细。',uncertainty:'现有证据无法确定流量质量或变化的因果关系。'},
  STABLE_OPERATIONS: {title:'经营稳定',type:'无提案',
    basis:'关键指标未达到动作阈值，报告中没有待处置的高风险信号。',
    advice:'当前证据没有支持额外营销行动的必要性。',uncertainty:'后续仍以新窗口的经营事实为准。'},
  INSUFFICIENT_EVIDENCE: {title:'证据不足',type:'待收集证据',
    basis:'正常双窗口分析要求每个窗口至少有 30 笔成功支付订单及完整数据覆盖。',
    advice:'补充经营数据，再复核当前结论。',uncertainty:'现有样本不足以支持可靠的风险判断。'},
}
