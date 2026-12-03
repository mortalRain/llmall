<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { isAxiosError } from 'axios'
import { MARKETING_FIXTURE, merchantAgent, newIdempotencyKey } from '@/api/merchantAgent'
import type { MerchantShop, MerchantTask } from '@/api/merchantAgent'
import { analysisFingerprint, clearPendingAnalysis, getStoredUser, readPendingAnalysis, rememberAnalysis } from '@/utils/session'
import MerchantAnalysisReport from '@/components/MerchantAnalysisReport.vue'
import MerchantMarketing from '@/components/MerchantMarketing.vue'
import MerchantContributionWorkbench from '@/components/MerchantContributionWorkbench.vue'

const route = useRoute()
const router = useRouter()
const shops = ref<MerchantShop[]>([])
const selection = ref<string[]>([])
const question = ref('')
const marketingEnabled = import.meta.env.VITE_MERCHANT_MARKETING === 'true'
const contributionEnabled = import.meta.env.VITE_MERCHANT_CONTRIBUTION_SYNTHETIC === 'true'
const fixtureSelected = ref(false)
const tasks = ref<MerchantTask[]>([])
const detail = ref<MerchantTask | null>(null)
const error = ref('')
const busy = ref(false)
const loading = ref(true)
const historyLoaded = ref(false)
const cancellationPending = ref(false)
const listError = ref('')
const detailError = ref('')
const selectedTaskId = computed(() => typeof route.query.task === 'string' ? route.query.task : '')
const financialWorkbench = computed(() => {
  const task = detail.value
  const report = task?.report
  const evidence = report?.financialEvidence
  if (!contributionEnabled || !task || !report || task.state !== 'SUCCEEDED' || task.taskId !== selectedTaskId.value ||
      evidence?.contractVersion !== 'wp15-financial-bundle.v1' || evidence.scope !== 'SYNTHETIC_ONLY' ||
      evidence.taskId !== task.taskId || !/^[a-f0-9]{64}$/.test(evidence.financialEvidenceBundleHash)) return null
  const ids = report.shops.map(shop => shop.shop_id)
  if (ids.length !== 6 || new Set(ids).size !== ids.length ||
      !Array.isArray(evidence.shopIds) || evidence.shopIds.length !== ids.length ||
      !ids.every((id, index) => id === evidence.shopIds[index])) return null
  return { taskId: task.taskId, shops: report.shops }
})

const lookup = ref(typeof route.query.proposalTask === 'string' ? route.query.proposalTask : '')
const taskIdPattern = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i
const readOnlyTask = computed(() => typeof route.query.proposalTask === 'string' && taskIdPattern.test(route.query.proposalTask) ? route.query.proposalTask : '')
const user = getStoredUser()?.userId
let active = true
let polling = false
let detailRequest = 0
let timer: ReturnType<typeof setInterval> | undefined
const pending = ref(user === undefined ? null : readPendingAnalysis(user))
const labels: Record<string, string> = {
  QUEUED: '排队中', RUNNING: '分析中', SUCCEEDED: '报告已生成', FAILED: '失败',
  CANCEL_REQUESTED: '待取消', CANCELLED: '已取消', UNKNOWN: '执行状态待核查',
  RESULT_VERIFICATION_REQUIRED: '报告待核验',
}
const label = (state: string) => labels[state] ?? state
const shanghaiTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Shanghai' })
const canCancel = computed(() => detail.value && ['QUEUED', 'RUNNING'].includes(detail.value.state))
const authenticated = () => active && user !== undefined && getStoredUser()?.userId === user

async function refresh() {
  if (polling || !authenticated()) return
  polling = true
  try {
    const loaded = await merchantAgent.list()
    if (!authenticated()) return
    tasks.value = loaded
    historyLoaded.value = true
    listError.value = ''
    const selected = loaded.find(task => task.taskId === selectedTaskId.value)
    const displayed = detail.value
    if (selectedTaskId.value && (!selected || !displayed || displayed.state !== selected.state)) {
      await readDetail(selectedTaskId.value)
    }
  } catch {
    if (authenticated()) {
      tasks.value = []
      detail.value = null
      listError.value = '暂时无法读取历史任务，将自动重新连接。'
    }
  } finally {
    polling = false
  }
}
async function readDetail(taskId: string) {
  if (!authenticated() || !taskId) return
  const request = ++detailRequest
  const current = () => authenticated() && request === detailRequest && selectedTaskId.value === taskId
  try {
    const task = await merchantAgent.task(taskId)
    if (current()) {
      detail.value = task
      detailError.value = ''
    }
  } catch (failure) {
    if (current()) {
      detail.value = null
      const status = isAxiosError(failure) ? failure.response?.status : undefined
      detailError.value = status === 404 || status === 403
        ? '任务不可用或门店访问权限已变更。'
        : '暂时无法读取任务详情，请稍后重试。'
    }
  }
}
function select(task: MerchantTask) {
  if (authenticated()) void router.replace({ query: { ...route.query, task: task.taskId, proposalTask: undefined } })
}
function readExistingProposals() {
  const taskId = lookup.value.trim()
  if (marketingEnabled && authenticated() && taskIdPattern.test(taskId)) {
    void router.replace({ query: { ...route.query, task: undefined, proposalTask: taskId } })
  }
}
watch(selectedTaskId, taskId => {
  detailRequest++
  detail.value = null
  detailError.value = ''
  void readDetail(taskId)
})

async function submit() {
  const input = question.value.trim()
  if (!input || selection.value.length < 1 || selection.value.length > 3 || busy.value || !authenticated()) return
  const ids = [...selection.value]
  const fixture = marketingEnabled && fixtureSelected.value ? MARKETING_FIXTURE : undefined
  if (fixture && ids.length < 2) return
  if (user === undefined) return
  busy.value = true
  error.value = ''
  try {
    const fingerprint = await analysisFingerprint(ids, input, fixture)
    if (!authenticated()) return
    if (pending.value && pending.value.fingerprint !== fingerprint) {
      error.value = '已有待确认请求。请重选原门店并输入原问题，或明确开始新请求。'
      return
    }
    const submission = pending.value ?? { userId: user, key: newIdempotencyKey(), fingerprint }
    try {
      rememberAnalysis(submission)
    } catch {
      error.value = '浏览器无法保存请求编号。请启用会话存储后再提交。'
      return
    }
    pending.value = submission
    const task = await merchantAgent.submit(ids, input, submission.key, user, fixture)
    if (authenticated()) {
      clearPendingAnalysis()
      pending.value = null
      await router.replace({ query: { ...route.query, task: task.taskId, proposalTask: undefined } })
      await refresh()
    }
  } catch (failure) {
    if (authenticated()) {
      const status = isAxiosError(failure) ? failure.response?.status : undefined
      if (status === 403 || status === 404) {
        error.value = '门店访问权限已变更，请重新选择门店。'
        await loadShops()
      } else if (status === 400 || status === 409) {
        error.value = status === 400 ? '提交被拒绝，请检查门店和经营问题。' : '提交与已有请求冲突，请查看历史任务。'
      } else {
        error.value = '提交结果未确认。选择相同门店并使用同一问题重试，将沿用本次请求编号。'
      }
    }
  } finally { busy.value = false }
}
function startNewRequest() {
  clearPendingAnalysis()
  pending.value = null
  error.value = ''
}

async function cancel() {
  if (!detail.value || cancellationPending.value || !authenticated()) return
  cancellationPending.value = true
  error.value = ''
  try {
    await merchantAgent.cancel(detail.value.taskId)
    await refresh()
  } catch {
    if (authenticated()) error.value = '取消未确认，请查看任务状态。'
  } finally {
    cancellationPending.value = false
  }
}
async function loadShops() {
  try {
    const allowed = await merchantAgent.shops()
    if (authenticated()) {
      shops.value = allowed
      selection.value = selection.value.filter(id => allowed.some(shop => shop.shopId === id))
    }
  } catch {
    if (authenticated()) error.value = '暂时无法核对门店授权，请刷新页面重试。'
  } finally {
    loading.value = false
  }
}
onMounted(async () => {
  await Promise.all([loadShops(), refresh()])
  if (authenticated()) timer = setInterval(() => {
    if (!authenticated()) { tasks.value = []; detail.value = null; shops.value = []; return }
    void refresh()
  }, 2500)
})
onUnmounted(() => { active = false; if (timer) clearInterval(timer) })
</script>

<template>
  <main class="merchant-console">
    <header class="merchant-heading">
      <div><h1>AI 门店经营分析</h1><p>查看最近七个完整自然日（上海时区）的流量、订单、优惠券和评价。</p></div>
      <RouterLink class="merchant-primary copilot-link" :to="{ name: 'merchant-copilot' }">打开 AI 经营助手</RouterLink>
    </header>
    <p v-if="error" class="merchant-error" role="alert">{{ error }}</p>
    <section class="merchant-card" aria-labelledby="merchant-create">
      <h2 id="merchant-create">新建分析</h2>
      <p v-if="loading">正在核对门店授权…</p>
      <p v-else-if="!shops.length">当前没有可分析的门店。</p>
      <form v-else @submit.prevent="submit">
        <p v-if="pending" role="status">有一笔待确认请求。重选原门店并输入原问题可用原编号重试。<template v-if="marketingEnabled">请保持模拟选项与首次提交一致。</template></p>
        <button v-if="pending" type="button" :disabled="busy" @click="startNewRequest">明确开始新请求</button>
        <fieldset><legend>选择 1–3 家门店</legend>
          <label v-for="shop in shops" :key="shop.shopId">
            <input v-model="selection" type="checkbox" :value="shop.shopId"
              :disabled="selection.length === 3 && !selection.includes(shop.shopId)"> {{ shop.name }}
          </label>
        </fieldset>
        <label class="merchant-question">经营问题
          <input v-model="question" required maxlength="400" placeholder="例如，最近七天的流量和确认支付订单有哪些变化？" />
        </label>
        <label v-if="marketingEnabled" class="merchant-fixture">
          <input v-model="fixtureSelected" type="checkbox" /> 使用双窗口合成营销数据（2–3 家门店）
        </label>
        <p v-if="fixtureSelected">SYNTHETIC / ISOLATED / SIMULATION_ONLY</p>
        <button class="merchant-primary" type="submit" :disabled="busy || !selection.length || !question.trim() || (fixtureSelected && selection.length < 2)">{{ busy ? '提交中…' : '开始分析' }}</button>
      </form>
    </section>
    <section class="merchant-card" aria-labelledby="merchant-history">
      <h2 id="merchant-history">分析历史</h2>
      <p v-if="listError" class="merchant-error" role="alert">{{ listError }}</p>
      <p v-else-if="!historyLoaded">正在读取历史任务…</p>
      <p v-else-if="!tasks.length">暂无分析任务。</p>
      <ul v-else class="merchant-history">
        <li v-for="task in tasks" :key="task.taskId">
          <button type="button" :aria-pressed="task.taskId === selectedTaskId" @click="select(task)">{{ shanghaiTime.format(new Date(task.createdAt)) }} · {{ label(task.state) }}</button>
        </li>
      </ul>
      <form v-if="marketingEnabled" class="proposal-lookup" @submit.prevent="readExistingProposals">
        <label class="merchant-question">共享分析任务编号
          <input v-model="lookup" maxlength="36" autocomplete="off" placeholder="输入任务 UUID" />
        </label>
        <button type="submit" :disabled="!taskIdPattern.test(lookup.trim())">只读查看已生成提案</button>
      </form>
    </section>
    <section v-if="selectedTaskId" class="merchant-card" aria-labelledby="merchant-report">
      <h2 id="merchant-report">分析报告</h2>
      <p v-if="detailError" class="merchant-error" role="alert">{{ detailError }}</p>
      <p v-else-if="!detail" role="status">正在读取任务详情…</p>
      <template v-if="detail">
      <p role="status">{{ label(detail.state) }}</p>
      <p v-if="detail.state === 'RUNNING'">正在规划、收集证据并核验分析。</p>
      <p v-if="detail.state === 'UNKNOWN'">未收到可核验的执行结果。模型、取证或执行中断时会保留该状态，任务不会自动重跑。</p>
      <p v-if="detail.state === 'FAILED'">分析已终结，暂无可查看的报告。</p>
      <button v-if="canCancel" type="button" :disabled="cancellationPending" @click="cancel">取消任务</button>
      <MerchantAnalysisReport v-if="detail.report" :report="detail.report" />
      </template>
    </section>
    <MerchantMarketing v-if="marketingEnabled && readOnlyTask && user" :key="'view-' + readOnlyTask"
      :task-id="readOnlyTask" :user-id="user" read-only />
    <MerchantContributionWorkbench v-else-if="financialWorkbench && user" :key="financialWorkbench.taskId"
      :task-id="financialWorkbench.taskId" :shops="financialWorkbench.shops" :user-id="user" />
    <MerchantMarketing v-else-if="marketingEnabled && detail?.state === 'SUCCEEDED' && detail.report && !detail.report.financialEvidence && user && detail.taskId === selectedTaskId"
      :key="detail.taskId" :task-id="detail.taskId" :report="detail.report" :user-id="user" />
  </main>
</template>

<style scoped>
.merchant-console { max-width: 68rem; margin: 0 auto; display: grid; gap: 1rem; padding: 1rem; }
h1, h2 { margin: 0 0 .6rem; }
p { margin: .35rem 0 .75rem; }
.merchant-card { border: 1px solid var(--el-border-color-light, #d9e2eb); border-radius: .85rem; padding: 1rem 1.2rem; background: var(--el-bg-color, white); }
.merchant-error { padding: .8rem; border-radius: .6rem; background: #fff0ed; color: #7e271b; }
fieldset { border: 0; margin: 0 0 .7rem; padding: 0; display: flex; flex-wrap: wrap; gap: .9rem; }
legend { margin-bottom: .65rem; }
.merchant-question { display: grid; gap: .4rem; margin: .8rem 0; }
.merchant-question input { padding: .55rem .65rem; font: inherit; border: 1px solid #bacbd8; border-radius: .35rem; }
.merchant-fixture { display: flex; align-items: baseline; gap: .4rem; margin: .8rem 0; }
.proposal-lookup { display: flex; flex-wrap: wrap; gap: .6rem; align-items: end; }
.proposal-lookup label { margin: 0; width: min(23rem, 100%); }
button { border: 1px solid #bacbd8; border-radius: .45rem; padding: .6rem .8rem; background: white; color: #243e52; }
.merchant-primary { background: #0f5d54; border-color: #0f5d54; color: white; }
button[aria-pressed='true'] { border-color: #0f5d54; background: #e6f4f1; }
button:disabled { opacity: .55; }
.merchant-history { list-style: none; padding: 0; display: flex; flex-wrap: wrap; gap: .5rem; }
.merchant-heading { display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; gap: .8rem; }
.copilot-link { display: inline-block; padding: .6rem .9rem; border-radius: .45rem; }
.copilot-link:hover { background: #124b45; }
</style>
