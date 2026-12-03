<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { isAxiosError } from 'axios'
import { ArrowRight, ChatDotRound, Plus, Reading, Shop, TrendCharts } from '@element-plus/icons-vue'
import { merchantAgent, newIdempotencyKey, type MerchantShop } from '@/api/merchantAgent'
import { merchantCopilot, type CopilotAction, type CopilotBinding, type CopilotCommand, type CopilotSummary, type CopilotView } from '@/api/merchantCopilot'
import MerchantCopilotCards from '@/components/MerchantCopilotCards.vue'
import { useAuthStore } from '@/stores/auth'
import { formatDateTime } from '@/utils/format'
import { finishCopilotCommand, readCopilotCommand, rememberCopilotCommand } from '@/utils/session'
import { copilotCommandFailure, copilotOwnerActions, copilotProgress } from '@/utils/merchantCopilot'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const userId = auth.user?.userId
const conversationId = computed(() => typeof route.query.conversation === 'string' ? route.query.conversation : '')
const shops = ref<MerchantShop[]>([])
const selectedShops = ref<string[]>([])
const history = ref<CopilotSummary[]>([])
const view = ref<CopilotView | null>(null)
const composer = ref('')
const loading = ref(true)
const detailLoading = ref(false)
const historyError = ref('')
const detailError = ref('')
const operationError = ref('')
const busy = ref(false)
const commands = ref<Record<string, CopilotCommand>>({})
const pending = computed(() => commands.value[conversationId.value])
const timeline = ref<HTMLElement | null>(null)
const approval = ref<'APPROVE' | 'REJECT' | null>(null)
const approvalBinding = ref<{ conversationId: string; binding: CopilotBinding } | null>(null)
const approvalOpen = ref(false)
const reason = ref('')
const progress = computed(() => copilotProgress(view.value?.taskState))
const canCreate = computed(() => !loading.value && !busy.value && selectedShops.value.length >= 1 && selectedShops.value.length <= 3)
const awaitingAnalysis = computed(() => ['EXECUTE_TOOLS', 'ANALYSIS_PENDING'].includes(view.value?.stage ?? ''))
const canOperate = computed(() => !busy.value && !pending.value && !view.value?.pendingMessageId && !detailLoading.value && !detailError.value)
const canSend = computed(() => canOperate.value && (view.value
  ? !awaitingAnalysis.value || (!progress.value.polling && !progress.value.canContinue)
  : canCreate.value))
const stageLabels: Record<string, string> = {
  GENERATE_OR_REVISE_DRAFT: '可继续询问或制定营销方案',
  WAIT_USER_CONFIRMATION: '草案待确认',
  OWNER_APPROVAL_INTERRUPT: '待门店 OWNER 审批',
  REVALIDATE: '隔离审批结果已记录',
  RESUME_OWNER_DECISION: '隔离审批结果已记录',
  WAIT_REVIEW: '隔离活动券已发布，可进行复盘',
  FINISH: '本次营销流程已结束',
  REJECTED: '方案已驳回',
}
const actionLabels: Record<CopilotAction, string> = {
  CONFIRM: '确认草案并提交审批',
  APPROVE: 'OWNER 模拟批准',
  REJECT: 'OWNER 驳回',
  RESUME: '继续发布隔离活动券',
  REFRESH: '继续并查看分析结论',
}

const suggestions = [
  { text: '帮我分析最近一周门店经营情况。', icon: TrendCharts },
  { text: '哪家门店需要优先改善？', icon: Shop },
  { text: '帮我制定一个预算有限的营销方案。', icon: ChatDotRound },
  { text: '帮我复盘最近的营销活动。', icon: Reading },
]
const actions = computed<CopilotAction[]>(() => {
  const current = view.value
  if (!current) return []
  if (awaitingAnalysis.value && progress.value.canContinue) return ['REFRESH']
  if (current.stage === 'WAIT_USER_CONFIRMATION' && current.draft) return ['CONFIRM']
  return copilotOwnerActions(current)
})
const shopName = (shopId: string) => shops.value.find(shop => shop.shopId === shopId)?.name
  ?? view.value?.report?.shops.find(shop => shop.shop_id === shopId)?.shop_name ?? '门店 ' + shopId
const shopNames = computed(() => (view.value?.shopIds ?? selectedShops.value).map(shopName).join('、'))

let mounted = true
let readSequence = 0
let polling = false
let timer: ReturnType<typeof setInterval> | undefined

function isCurrentUser() {
  return mounted && Boolean(userId) && auth.user?.userId === userId && auth.isLoggedIn
}

function applyView(value: CopilotView) {
  view.value = value
  const pending = commands.value[value.conversationId]
  if (userId && pending && !value.pendingMessageId && value.messages.some(message => message.messageId === pending.messageId)) {
    finishCopilotCommand(userId, value.conversationId, pending.messageId)
    delete commands.value[value.conversationId]
  }
  const { conversationId, title, updatedAt, shopIds } = value
  history.value = [{ conversationId, title, updatedAt, shopIds }, ...history.value.filter(item => item.conversationId !== conversationId)]
    .sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt))
}
async function loadHistory() {
  if (!userId || !isCurrentUser()) return
  historyError.value = ''
  try {
    const rows = await merchantCopilot.list(userId)
    if (isCurrentUser()) history.value = rows
  } catch {
    if (isCurrentUser()) historyError.value = '暂时无法读取历史会话。'
  }
}
async function loadShops() {
  try {
    const values = await merchantAgent.shops()
    if (isCurrentUser()) shops.value = values
  } catch {
    if (isCurrentUser()) operationError.value = '暂时无法核对门店授权，请刷新页面。'
  } finally {
    loading.value = false
  }
}
async function readConversation(id: string, background = false) {
  if (!userId || !id || !isCurrentUser()) return
  const sequence = ++readSequence
  const applies = () => isCurrentUser() && sequence === readSequence && conversationId.value === id
  if (!background) detailLoading.value = true
  try {
    const value = await merchantCopilot.read(id, userId)
    if (applies()) {
      applyView(value)
      detailError.value = ''
    }
  } catch (failure) {
    if (!applies()) return
    const status = isAxiosError(failure) ? failure.response?.status : undefined
    if (status === 403 || status === 404) {
      view.value = null
      history.value = history.value.filter(item => item.conversationId !== id)
    }
    detailError.value = status === 403 || status === 404
      ? '此会话不可用或门店权限已变化。'
      : '会话暂时无法读取，请重试。'
  } finally {
    if (applies() && !background) detailLoading.value = false
  }
}

watch(conversationId, (id) => {
  readSequence++
  detailLoading.value = false
  detailError.value = ''
  operationError.value = ''
  approvalOpen.value = false
  if (id && userId) {
    const saved = readCopilotCommand(userId, id)
    if (saved) commands.value[id] = saved
  }
  if (view.value?.conversationId === id) return
  view.value = null
  composer.value = ''
  if (id) void readConversation(id)
}, { immediate: true })

watch(() => view.value?.messages.length, async (count, previous) => {
  if (!count || count === previous) return
  await nextTick()
  timeline.value?.scrollTo({ top: timeline.value.scrollHeight })
})
watch(() => auth.user?.userId, (id) => {
  if (id === userId) return
  readSequence++
  view.value = null
  history.value = []
  shops.value = []
  commands.value = {}
  selectedShops.value = []
  composer.value = ''
  approvalOpen.value = false
  reason.value = ''
})

onMounted(() => {
  void Promise.all([loadHistory(), loadShops()])
  timer = setInterval(async () => {
    if (polling || busy.value || detailLoading.value || !progress.value.polling || !view.value) return
    polling = true
    try {
      await readConversation(view.value.conversationId, true)
    } finally {
      polling = false
    }
  }, 2500)
})
onUnmounted(() => {
  mounted = false
  if (timer) clearInterval(timer)
})

async function selectConversation(id?: string) {
  if (busy.value) return
  if (!id) selectedShops.value = []
  if (!id && !conversationId.value) {
    composer.value = ''
    operationError.value = ''
    return
  }
  await router.push({ name: 'merchant-copilot', query: { conversation: id } })
}

async function openConversation() {
  if (!userId || !isCurrentUser()) return null
  const value = await merchantCopilot.create([...selectedShops.value], userId)
  if (!isCurrentUser()) return null
  applyView(value)
  await router.push({ name: 'merchant-copilot', query: { conversation: value.conversationId } })
  return value.conversationId
}

async function createConversation() {
  if (!canCreate.value || conversationId.value) return
  busy.value = true
  operationError.value = ''
  try {
    await openConversation()
  } catch {
    if (isCurrentUser()) operationError.value = '未能确认会话是否已创建。请查看聊天历史后重试。'
    void loadHistory()
  } finally {
    busy.value = false
  }
}

async function sendCommand(id: string, command: CopilotCommand) {
  if (!userId || !isCurrentUser()) return
  try {
    rememberCopilotCommand(userId, id, command)
  } catch {
    operationError.value = '无法保存本次请求编号。请检查浏览器的会话存储和输入内容。'
    return
  }
  readSequence++
  commands.value[id] = command
  try {
    const value = await merchantCopilot.send(id, command, userId)
    if (!isCurrentUser()) return
    finishCopilotCommand(userId, id, command.messageId)
    delete commands.value[id]
    if (conversationId.value !== id) return
    applyView(value)
    if ('text' in command && composer.value.trim() === command.text) composer.value = ''
    operationError.value = value.error ? '助手未能完成这次操作，请查看下方回复和当前状态。' : ''
  } catch (failure) {
    if (!isCurrentUser() || conversationId.value !== id) return
    const status = isAxiosError(failure) ? failure.response?.status : undefined
    const error = copilotCommandFailure(status)
    operationError.value = error.text
    if (!error.retrySame) {
      if (status === 403 || status === 404 || status === 409) await readConversation(id)
      if (view.value?.pendingMessageId !== command.messageId) {
        finishCopilotCommand(userId, id, command.messageId)
        delete commands.value[id]
      } else {
        operationError.value = '服务仍在确认本次操作，可以使用同一个请求编号重试。'
      }
    }
  }
}

async function sendText(value: string) {
  const text = value.trim()
  if (!canSend.value || !text) return
  busy.value = true
  operationError.value = ''
  try {
    const id = view.value?.conversationId ?? await openConversation()
    if (id) await sendCommand(id, { messageId: newIdempotencyKey(), text })
  } catch {
    if (isCurrentUser()) operationError.value = '未能确认会话是否已创建。请查看聊天历史后重试。'
    void loadHistory()
  } finally {
    busy.value = false
  }
}

async function runCommand(command: CopilotCommand) {
  const id = view.value?.conversationId
  if (!id || busy.value) return
  busy.value = true
  operationError.value = ''
  try {
    await sendCommand(id, command)
  } finally {
    busy.value = false
  }
}

function chooseAction(action: CopilotAction) {
  const current = view.value
  if (!canOperate.value || !current) return
  const proposal = current.proposal
  const binding = proposal?.proposalContentHash ? { proposalId: proposal.proposalId,
    proposalVersion: proposal.version, proposalContentHash: proposal.proposalContentHash } : undefined
  if (action === 'APPROVE' || action === 'REJECT') {
    if (!binding) return
    approval.value = action
    approvalBinding.value = { conversationId: current.conversationId, binding }
    approvalOpen.value = true
    reason.value = ''
    return
  }
  if (action === 'REFRESH') void runCommand({ messageId: newIdempotencyKey(), action })
  if (action === 'RESUME' && binding) void runCommand({ messageId: newIdempotencyKey(), action, binding })
  if (action === 'CONFIRM' && current.taskId && current.draft?.revision) {
    void runCommand({ messageId: newIdempotencyKey(), action,
      binding: { taskId: current.taskId, draftRevision: current.draft.revision } })
  }
}
function decide() {
  const action = approval.value
  const locked = approvalBinding.value
  if (!action || !locked || view.value?.conversationId !== locked.conversationId || !actions.value.includes(action)
    || !canOperate.value || (action === 'REJECT' && !reason.value.trim())) return
  approvalOpen.value = false
  void runCommand({ messageId: newIdempotencyKey(), action, binding: locked.binding, reason: reason.value.trim() || undefined })
}
</script>

<template>
  <main class="copilot">
    <aside class="copilot-history" aria-label="聊天历史">
      <el-button type="primary" :icon="Plus" :disabled="busy" data-testid="copilot-new" @click="selectConversation()">新建对话</el-button>
      <h2>聊天历史</h2>
      <p v-if="historyError" class="history-status" role="alert">
        {{ historyError }} <el-button link type="primary" @click="loadHistory">重试</el-button>
      </p>
      <p v-else-if="!history.length" class="history-status">暂无历史会话</p>
      <ul v-else>
        <li v-for="item in history" :key="item.conversationId">
          <button type="button" :disabled="busy" :aria-current="item.conversationId === conversationId ? 'page' : undefined"
            :data-testid="'copilot-history-' + item.conversationId" @click="selectConversation(item.conversationId)">
            <span>{{ item.title || '新对话' }}</span>
            <time :datetime="item.updatedAt">{{ formatDateTime(item.updatedAt) }}</time>
          </button>
        </li>
      </ul>
    </aside>

    <section class="copilot-workspace" aria-labelledby="copilot-title" data-testid="copilot-workspace" :data-stage="view?.stage ?? undefined">
      <header class="workspace-header">
        <div class="heading">
          <div><h1 id="copilot-title">AI 经营助手</h1><p>{{ view?.title || '门店经营工作台' }}</p></div>
          <RouterLink :to="{ name: 'merchant-agent' }">经营总览 <el-icon><ArrowRight /></el-icon></RouterLink>
        </div>
        <div class="scope">
          <span class="period">
            <strong>分析时段</strong>
            <span v-if="view?.report">{{ view.report.start }} 至 {{ view.report.end }}（结束日不计）</span>
            <span v-else>最近七个完整自然日（上海时区）</span>
          </span>
          <template v-if="view">
            <span class="period"><strong>会话门店</strong>{{ shopNames }}</span>
          </template>
          <template v-else-if="!conversationId">
            <div class="scope-picker">
              <fieldset class="shop-options" data-testid="copilot-scope">
                <legend>授权门店 · 选择 1–3 家</legend>
                <span v-if="loading">正在核对授权…</span>
                <span v-else-if="!shops.length">当前没有获授权的门店</span>
                <label v-for="shop in shops" :key="shop.shopId">
                  <input v-model="selectedShops" type="checkbox" :value="shop.shopId"
                    :disabled="busy || (selectedShops.length === 3 && !selectedShops.includes(shop.shopId))"
                    :data-testid="'copilot-shop-' + shop.shopId" />{{ shop.name }}
                </label>
              </fieldset>
              <el-button :disabled="!canCreate" data-testid="copilot-create" @click="createConversation">创建对话</el-button>
            </div>
          </template>
        </div>
      </header>

      <div ref="timeline" class="timeline">
        <p v-if="detailLoading" class="system-status" role="status">正在读取会话…</p>
        <p v-if="detailError" class="system-status error" role="alert">
          {{ detailError }} <el-button link type="primary" :disabled="detailLoading || busy" @click="readConversation(conversationId)">重试读取</el-button>
        </p>
        <template v-if="!detailLoading && (!conversationId || view)">
          <div v-if="!view?.messages.length" class="welcome">
            <div class="welcome-icon"><el-icon :size="29"><ChatDotRound /></el-icon></div>
            <h2>今天想了解什么？</h2>
            <p>{{ !view && !shops.length && !loading ? '当前没有可使用经营助手的授权门店。' : '分析门店经营、商议营销方案，或复盘活动表现。' }}</p>
            <div class="suggestions">
              <button v-for="suggestion in suggestions" :key="suggestion.text" type="button" :disabled="!canSend" @click="sendText(suggestion.text)">
                <el-icon><component :is="suggestion.icon" /></el-icon>
                <span>{{ suggestion.text }}</span>
                <el-icon class="suggestion-arrow"><ArrowRight /></el-icon>
              </button>
            </div>
          </div>
          <template v-if="view">
            <ol v-if="view.messages.length" class="messages" aria-label="对话消息">
              <li v-for="message in view.messages" :key="message.messageId" :class="message.role" :data-message-id="message.messageId">
                <span v-if="message.modelUsage?.status === 'MODEL_LIVE_GENERATED'" data-testid="copilot-live-reply">
                  DeepSeek 实时生成
                </span>
                <span class="message-author">{{ message.role === 'assistant' ? 'AI 经营助手' : '你' }}</span>
                <p>{{ message.text }}</p>
              </li>
            </ol>
            <p v-if="progress.text && (awaitingAnalysis || !progress.canContinue)" class="system-status" role="status">
              <span v-if="progress.polling" class="status-indicator" aria-hidden="true"></span>{{ progress.text }}
            </p>
            <MerchantCopilotCards :conversation="view" :shop-name="shopName" />
            <details v-if="view.archivedTasks?.length" class="system-status">
              <summary>先前的经营任务</summary>
              <details v-for="task in view.archivedTasks" :key="task.taskId ?? task.threadId ?? undefined">
                <summary>{{ task.goal || '经营分析' }} · {{ copilotProgress(task.taskState).text }}</summary>
                <MerchantCopilotCards :conversation="task" :shop-name="shopName" />
              </details>
            </details>
            <div v-if="actions.length || (view.stage && stageLabels[view.stage])" class="workflow">
              <p v-if="view.stage && stageLabels[view.stage]" role="status">{{ stageLabels[view.stage] }}</p>
              <div v-if="actions.length" class="workflow-actions">
                <el-button v-for="action in actions" :key="action" :type="action === 'REJECT' ? 'default' : 'primary'"
                  :disabled="!canOperate" :data-testid="'copilot-action-' + action.toLowerCase()" @click="chooseAction(action)">
                  {{ actionLabels[action] }}
                </el-button>
              </div>
            </div>
          </template>
        </template>
      </div>

      <footer class="composer">
        <p v-if="view?.pendingMessageId && !pending && !busy" class="system-status" role="status">
          有尚未确认的操作。请在原浏览器标签页重试或重新读取会话。
          <el-button link type="primary" @click="readConversation(conversationId)">重新读取</el-button>
        </p>
        <p v-if="operationError" class="system-status error" role="alert">{{ operationError }}</p>
        <div v-if="pending && !busy" class="retry">
          <p>待确认操作 · {{ 'text' in pending ? pending.text : actionLabels[pending.action] }}</p>
          <el-button :disabled="!view || !!detailError" @click="runCommand(pending)">重试原操作</el-button>
        </div>
        <p v-if="busy" class="composer-status" role="status">正在等待本次请求结果…</p>
        <form @submit.prevent="sendText(composer)">
          <textarea v-model="composer" :rows="2" maxlength="400"
            aria-label="经营问题" data-testid="copilot-composer" :disabled="!canSend"
            placeholder="输入经营问题，或说明想调整的营销目标、预算和发券数量"></textarea>
          <div class="composer-actions">
            <el-button type="primary" native-type="submit" :disabled="!canSend || !composer.trim()" data-testid="copilot-send">
              发送 <el-icon class="send-icon"><ArrowRight /></el-icon>
            </el-button>
          </div>
        </form>
      </footer>
    </section>
    <el-dialog v-model="approvalOpen" :title="approval ? actionLabels[approval] : '审批提案'" width="min(90vw, 29rem)">
      <p v-if="view?.proposal">请确认{{ approval === 'APPROVE' ? '批准' : '驳回' }} {{ shopName(view.proposal.shopId) }}的第 {{ view.proposal.version }} 版提案。</p>
      <el-input v-if="approval === 'REJECT'" v-model="reason" type="textarea" :rows="2" maxlength="200"
        aria-label="驳回原因" placeholder="填写驳回原因" data-testid="copilot-rejection-reason" />
      <template #footer>
        <el-button @click="approvalOpen = false">取消</el-button>
        <el-button :type="approval === 'REJECT' ? 'danger' : 'primary'" :disabled="approval === 'REJECT' && !reason.trim()"
          data-testid="copilot-authorize" @click="decide">{{ approval === 'REJECT' ? '确认驳回' : '确认批准' }}</el-button>
      </template>
    </el-dialog>
  </main>
</template>

<style scoped>
.copilot { display: grid; grid-template-columns: 15rem minmax(0, 1fr); gap: 1rem; align-items: start; }
.copilot-history, .copilot-workspace { background: var(--surface); border: 1px solid var(--line-strong); border-radius: var(--radius); box-shadow: var(--shadow-sm); }
.copilot-history { padding: .86rem; }
.copilot-history > .el-button { display: flex; width: 100%; }
.copilot-history h2 { margin: 1.2rem .4rem .4rem; font-size: .82rem; color: var(--muted); }
.copilot-history ul { display: grid; gap: .2rem; list-style: none; padding: 0; margin: 0; max-height: 66vh; overflow: auto; }
.copilot-history li { min-width: 0; }
.copilot-history li button { display: grid; gap: .15rem; width: 100%; text-align: left; background: transparent; color: var(--ink); border: 1px solid transparent; border-radius: var(--radius-sm); padding: .55rem .55rem; cursor: pointer; }
.copilot-history li button[aria-current], .copilot-history li button:hover { background: var(--brand-50); border-color: var(--line); }
.copilot-history li button span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-weight: 600; }
.copilot-history time, .history-status { color: var(--muted); font-size: .76rem; }
.history-status { margin: .35rem .4rem; }
.copilot-workspace { min-width: 0; display: grid; grid-template-rows: auto minmax(19rem, 1fr) auto; min-height: 34rem; }
.workspace-header { display: grid; gap: .85rem; padding: 1rem clamp(1rem, 3vw, 2rem); border-bottom: 1px solid var(--line); }
.heading { display: flex; gap: .75rem; align-items: flex-start; justify-content: space-between; }
.heading h1 { line-height: 1.2; font-size: clamp(1.35rem, 3vw, 1.8rem); margin: 0; color: var(--ink); }
.heading p { margin: .28rem 0 0; color: var(--muted); overflow-wrap: anywhere; }
.heading a { color: var(--brand-700); flex-shrink: 0; align-self: center; display: inline-flex; gap: .25rem; align-items: center; font-weight: 600; }
.scope { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem 1.1rem; color: var(--ink-2); font-size: .82rem; }
.period, .scope-picker { display: inline-flex; gap: .5rem; align-items: center; flex-wrap: wrap; }
.scope-picker label, .period strong { font-weight: 700; color: var(--ink); }
.shop-options { display: flex; flex-wrap: wrap; gap: .3rem .7rem; min-width: 0; max-height: 7rem; overflow: auto; margin: 0; padding: .26rem .5rem .45rem; border: 1px solid var(--line); border-radius: var(--radius-sm); }
.shop-options legend { padding-inline: .25rem; color: var(--ink-muted); }
.shop-options label { display: inline-flex; align-items: center; gap: .22rem; white-space: nowrap; }
.timeline { display: grid; justify-items: stretch; align-content: start; gap: .8rem; padding: 1.2rem clamp(1rem, 5vw, 4rem); max-height: clamp(23rem, 53vh, 50rem); overflow: auto; overscroll-behavior: contain; min-width: 0; }
.welcome { justify-self: center; align-self: start; text-align: center; width: min(38rem, 100%); padding: 1.2rem 0 1rem; }
.welcome-icon { display: inline-grid; place-items: center; width: 3.2rem; height: 3.2rem; border-radius: var(--radius); background: var(--brand-100); color: var(--brand-700); }
.welcome h2 { margin: .65rem 0 .3rem; font-size: clamp(1.25rem, 2.5vw, 1.65rem); }
.welcome p { color: var(--muted); margin: .3rem 0 1.15rem; }
.suggestions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .55rem; }
.suggestions button { display: flex; gap: .45rem; align-items: center; background: var(--surface-soft); border: 1px solid var(--line-strong); border-radius: var(--radius-sm); color: var(--ink-2); padding: .62rem .68rem; text-align: left; cursor: pointer; }
.suggestions button:hover:enabled { background: var(--brand-50); border-color: var(--brand-300); }
.suggestions button:disabled { cursor: default; color: var(--muted); }
.suggestion-arrow { margin-left: auto; flex-shrink: 0; }
.messages { display: grid; gap: .8rem; list-style: none; margin: 0; padding: 0; }
.messages li { min-width: 0; max-width: min(90%, 48rem); }
.messages .user { justify-self: end; text-align: right; }
.messages .assistant { justify-self: start; }
.message-author { color: var(--muted); font-size: .76rem; font-weight: 650; }
.messages p { white-space: pre-wrap; overflow-wrap: anywhere; margin: .22rem 0 0; padding: .55rem .76rem; text-align: left; color: var(--ink); background: var(--surface-soft); border: 1px solid var(--line); border-radius: var(--radius-sm); }
.messages .user p { background: var(--brand-50); }
.system-status { display: flex; gap: .4rem; align-items: center; color: var(--brand-700); background: var(--brand-50); padding: .55rem .7rem; border-radius: var(--radius-sm); margin: 0; }
.system-status.error { background: #fff3f0; color: #8a3424; }
.status-indicator { border-radius: 50%; width: .42rem; height: .42rem; background: var(--brand-600); }
.workflow { display: flex; gap: .5rem 1rem; flex-wrap: wrap; align-items: center; }
.workflow p { margin: 0; color: var(--muted); }
.workflow-actions { display: flex; gap: .5rem; flex-wrap: wrap; }
.workflow-actions > .el-button { margin: 0; }
.composer { display: grid; gap: .55rem; border-top: 1px solid var(--line); padding: .85rem clamp(1rem, 5vw, 4rem); }
.composer form { display: grid; gap: .5rem; }
.composer textarea { width: 100%; box-sizing: border-box; resize: vertical; padding: .65rem .75rem; font: inherit; color: var(--ink); border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface); }
.composer textarea:focus-visible { outline: 2px solid var(--brand-500); outline-offset: 2px; }
.composer-actions { display: flex; justify-content: flex-end; }
.send-icon { margin-left: .3rem; }
.composer-status { color: var(--muted); margin: 0; }
.retry { display: flex; gap: .5rem; align-items: center; justify-content: space-between; }
.retry p { overflow-wrap: anywhere; margin: 0; color: var(--muted); }
@media (max-width: 780px) {
  .copilot { grid-template-columns: minmax(0, 1fr); }
  .copilot-history ul { grid-template-columns: repeat(auto-fit, minmax(min(8rem, 100%), 1fr)); max-height: 9rem; }
  .timeline { max-height: min(56vh, 38rem); }
}
@media (max-width: 480px) {
  .suggestions { grid-template-columns: minmax(0, 1fr); }
  .welcome { padding-top: .25rem; }
  .scope-picker { width: 100%; }
}
</style>
