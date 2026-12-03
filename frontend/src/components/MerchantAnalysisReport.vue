<script setup lang="ts">
import type { Report } from '@/api/merchantAgent'

withDefaults(defineProps<{ report: Report; evidencePrefix?: string }>(), { evidencePrefix: 'evidence-' })

const fields: Record<string, string> = {
  pv_7d: '七天 PV', uv_daily_sum: '每日 UV 估算合计', uv_period: '七天去重 UV',
  orders_created: '创建订单数', trade_paid_orders: '交易确认支付订单数',
  trade_confirmed_cents: '交易确认金额', exact_paid_orders: '支付网关成功订单数', verified_vouchers: '核销单数',
  coupon_claimed: '领券次数', coupon_used: '用券次数', active_coupon_types: '可用券种',
  unavailable_search: '门店搜索流量', review_count: '评价数', review_samples: '评价反馈',
}
function metricLabel(metric: string) {
  if (metric.startsWith('pv_20')) return metric.slice(3) + ' PV'
  if (metric.startsWith('uv_20')) return metric.slice(3) + ' UV 估算'
  return fields[metric] ?? metric
}
</script>

<template>
  <section v-if="report.plan && report.intent">
    <h3>分析意图与计划</h3>
    <p>{{ report.question }}</p>
    <p>{{ report.intent.store_count }} 家授权门店 · 最近七个完整自然日</p>
    <ul><li v-for="step in report.plan.summary" :key="step">{{ step }}</li></ul>
    <small v-if="report.model_usage">
      {{ report.model_usage.source === 'MOCK_ESTIMATE' ? '离线演示模型' : report.model_usage.model }}
      · {{ report.model_usage.requests }} 次{{ report.model_usage.source === 'MOCK_ESTIMATE' ? '模拟调用' : '模型请求' }}
    </small>
  </section>
  <p>{{ report.start }} 至 {{ report.end }}（结束日不计）</p>
  <h3>关键指标与证据</h3>
  <div v-for="shop in report.shops" :key="shop.shop_id" class="merchant-shop">
    <h3>{{ shop.shop_name }}</h3>
    <dl>
      <div v-for="item in shop.items" :id="evidencePrefix + item.id" :key="item.id">
        <dt>{{ metricLabel(item.metric) }}</dt>
        <dd>{{ item.unit === 'TEXT' && item.status !== 'UNAVAILABLE' ? item.note : item.value ?? '不可用' }}{{ item.unit === 'CNY_FEN' && item.value !== null ? ' 分' : '' }}
          <span v-if="item.status === 'PARTIAL'"> · 数据不完整</span>
          <span v-if="item.status === 'AVAILABLE'"> · 来源已报告</span>
          <small>{{ item.source }}<template v-if="item.unit !== 'TEXT' || item.status === 'UNAVAILABLE'"> · {{ item.note }}</template></small></dd>
      </div>
    </dl>
  </div>
  <h3>经营发现与建议</h3>
  <p v-if="!report.findings.length">现有证据未支持所问范围内的经营发现。</p>
  <article v-for="(finding, index) in report.findings" :key="index" class="merchant-finding">
    <h4>{{ report.shops.find(shop => shop.shop_id === finding.shop_id)?.shop_name }}<template v-if="finding.comparison_shop_id">
      / {{ report.shops.find(shop => shop.shop_id === finding.comparison_shop_id)?.shop_name }}</template> · {{ finding.issue }}</h4>
    <p><b>待复核原因</b> {{ finding.possible_cause }}</p>
    <p><b>建议核查</b> {{ finding.action }}</p>
    <a v-for="(id, position) in finding.evidence_ids" :key="id" :href="'#' + evidencePrefix + id">证据 {{ position + 1 }}</a>
  </article>
  <section v-if="report.coverage_warnings?.length" aria-label="数据覆盖提醒">
    <h3>数据覆盖提醒</h3>
    <ul>
      <li v-for="warning in report.coverage_warnings" :key="warning.evidence_id">
        {{ report.shops.find(shop => shop.shop_id === warning.shop_id)?.shop_name }}
        · <a :href="'#' + evidencePrefix + warning.evidence_id">{{ metricLabel(warning.metric) }}</a>
        · {{ warning.status === 'UNAVAILABLE' ? '不可用' : '数据不完整' }}
      </li>
    </ul>
  </section>
  <p><b>已执行经营动作</b> 无。任务仅完成数据读取与报告生成。</p>
  <h3>分析局限</h3><ul><li v-for="item in report.limitations" :key="item">{{ item }}</li></ul>
</template>

<style scoped>
h3, h4 { margin: 0 0 .6rem; }
p { margin: .35rem 0 .75rem; }
dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(14rem, 100%), 1fr)); gap: .55rem; }
dl > div, .merchant-finding { padding: .65rem; border: 1px solid #d9e2eb; border-radius: .5rem; }
dd { margin: .25rem 0 0; }
small { display: block; color: #445663; }
.merchant-finding { margin-bottom: .55rem; }
.merchant-finding a { margin-right: .75rem; }
a { color: var(--brand-700); text-decoration: underline; text-underline-offset: .15rem; }
</style>
