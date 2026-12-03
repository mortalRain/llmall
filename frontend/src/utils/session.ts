import type { CopilotCommand } from '@/api/merchantCopilot'
import type { UserProfile } from '@/api/types'

const ACCESS_TOKEN_KEY = 'llmall.accessToken'
const REFRESH_TOKEN_KEY = 'llmall.refreshToken'
const USER_KEY = 'llmall.user'

function read(key: string): string {
  try {
    return window.localStorage.getItem(key) ?? ''
  } catch {
    return ''
  }
}

function write(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // 隐私模式下 localStorage 可能不可写：登录态仍保存在 Pinia 内存中
  }
}

function remove(key: string): void {
  try {
    window.localStorage.removeItem(key)
  } catch {
    // ignore
  }
}

export function getAccessToken(): string {
  return read(ACCESS_TOKEN_KEY)
}

export function getRefreshToken(): string {
  return read(REFRESH_TOKEN_KEY)
}

export function getStoredUser(): UserProfile | null {
  const raw = read(USER_KEY)
  if (!raw) return null
  try {
    return JSON.parse(raw) as UserProfile
  } catch {
    return null
  }
}

/** 只更新令牌；不传 refreshToken 时保留原值（网关无感刷新只会回新 access）。 */
export function saveTokens(accessToken: string, refreshToken?: string): void {
  write(ACCESS_TOKEN_KEY, accessToken)
  if (refreshToken) {
    write(REFRESH_TOKEN_KEY, refreshToken)
  }
}

export function saveUser(user: UserProfile): void {
  if (getStoredUser()?.userId !== user.userId) {
    clearPendingAnalysis()
    clearMarketingCommand()
    clearCopilotCommands()
  }
  write(USER_KEY, JSON.stringify(user))
}

export function saveSession(accessToken: string, refreshToken: string, user: UserProfile): void {
  saveTokens(accessToken, refreshToken)
  saveUser(user)
}

export function clearSession(): void {
  clearPendingAnalysis()
  clearMarketingCommand()
  clearCopilotCommands()
  remove(ACCESS_TOKEN_KEY)
  remove(REFRESH_TOKEN_KEY)
  remove(USER_KEY)
}

const STORAGE_KEY = 'llmall.merchant.pending-analysis'

export interface PendingAnalysis {
  userId: string
  key: string
  fingerprint: string
}

export function readPendingAnalysis(userId: string): PendingAnalysis | null {
  try {
    const saved: unknown = JSON.parse(sessionStorage.getItem(STORAGE_KEY) ?? 'null')
    if (!saved || typeof saved !== 'object') return null
    const item = saved as Partial<PendingAnalysis>
    if (item.userId !== userId || typeof item.key !== 'string' || !item.key
        || typeof item.fingerprint !== 'string' || !/^[a-f0-9]{64}$/.test(item.fingerprint)) {
      clearPendingAnalysis()
      return null
    }
    return item as PendingAnalysis
  } catch {
    return null
  }
}

export function rememberAnalysis(value: PendingAnalysis): void {
  sessionStorage.setItem(STORAGE_KEY, JSON.stringify(value))
}

export function clearPendingAnalysis(): void {
  try {
    sessionStorage.removeItem(STORAGE_KEY)
  } catch {
    // Browser storage can be disabled.
  }
}

async function fingerprintOf(value: unknown): Promise<string> {
  const request = new TextEncoder().encode(JSON.stringify(value))
  const fingerprint = await crypto.subtle.digest('SHA-256', request)
  return Array.from(new Uint8Array(fingerprint), value => value.toString(16).padStart(2, '0')).join('')
}

export function analysisFingerprint(shopIds: string[], question: string, marketingFixture?: string): Promise<string> {
  return fingerprintOf({ shopIds, question, marketingFixture })
}

const MARKETING_STORAGE_KEY = 'llmall.merchant.pending-marketing'

export interface MarketingCommandScope {
  taskId: string
  target: string
  action: 'GENERATE' | 'APPROVE' | 'REJECT' | 'SIMULATE'
  version?: number
}

export interface PendingMarketingCommand extends MarketingCommandScope {
  userId: string
  key: string
  fingerprint: string
  rejectionReason?: string
}

const validRejectionReason = (value: unknown): value is string => typeof value === 'string'
  && value.trim() === value && value.length >= 1 && value.length <= 400 && !/[\u0000-\u001f\u007f-\u009f]/.test(value)

function savedMarketingCommand(userId: string): PendingMarketingCommand | null {
  const raw = sessionStorage.getItem(MARKETING_STORAGE_KEY)
  if (!raw) return null
  const item = JSON.parse(raw) as PendingMarketingCommand | null
  if (!item || typeof item.userId !== 'string' || typeof item.taskId !== 'string' || typeof item.target !== 'string'
      || !['GENERATE', 'APPROVE', 'REJECT', 'SIMULATE'].includes(item.action)
      || (item.action === 'GENERATE' ? item.version !== undefined : !Number.isSafeInteger(item.version))
      || typeof item.key !== 'string' || !/^[a-f0-9]{8}-[a-f0-9]{4}-7[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(item.key)
      || (item.rejectionReason !== undefined && (item.action !== 'REJECT' || !validRejectionReason(item.rejectionReason)))
      || typeof item.fingerprint !== 'string' || !/^[a-f0-9]{64}$/.test(item.fingerprint)) {
    throw new Error('MARKETING_STORAGE_UNAVAILABLE')
  }
  return item.userId === userId ? item : null
}

export function readMarketingCommand(userId: string): PendingMarketingCommand | null {
  try {
    return savedMarketingCommand(userId)
  } catch {
    return null
  }
}

export async function prepareMarketingCommand(
  userId: string, scope: MarketingCommandScope, body: unknown, newKey: () => string,
): Promise<PendingMarketingCommand> {
  const { action, taskId, target, version } = scope
  const rejectionReason = action === 'REJECT' && body && typeof body === 'object' && 'reason' in body ? body.reason : undefined
  if (action === 'REJECT' && !validRejectionReason(rejectionReason)) throw new Error('INVALID_SIMULATION_REJECTION_REASON')
  const fingerprint = await fingerprintOf({ taskId, target, action, version, body })
  if (getStoredUser()?.userId !== userId) throw new Error('MARKETING_SESSION_CHANGED')
  try {
    const pending = savedMarketingCommand(userId)
    if (pending && pending.fingerprint !== fingerprint) throw new Error('PENDING_MARKETING_COMMAND')
    const command = { ...(pending ?? { taskId, target, action, version, userId, key: newKey(), fingerprint }),
      ...(validRejectionReason(rejectionReason) ? { rejectionReason } : {}) }
    sessionStorage.setItem(MARKETING_STORAGE_KEY, JSON.stringify(command))
    if (savedMarketingCommand(userId)?.key !== command.key) throw new Error('MARKETING_STORAGE_UNAVAILABLE')
    return command
  } catch (error) {
    if (error instanceof Error && error.message === 'PENDING_MARKETING_COMMAND') throw error
    throw new Error('MARKETING_STORAGE_UNAVAILABLE')
  }
}

export function finishMarketingCommand(command: PendingMarketingCommand): void {
  const saved = readMarketingCommand(command.userId)
  if (saved?.key === command.key && saved.fingerprint === command.fingerprint) clearMarketingCommand()
}

function clearMarketingCommand(): void {
  try {
    sessionStorage.removeItem(MARKETING_STORAGE_KEY)
  } catch {
    // A disabled store cannot accept new commands.
  }
}

const COPILOT_STORAGE_KEY = 'llmall.merchant.pending-copilot'
const copilotActions = ['CONFIRM', 'APPROVE', 'REJECT', 'RESUME', 'REFRESH']
const copilotMessageId = /^[a-f0-9]{8}-[a-f0-9]{4}-7[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/

interface CopilotPending {
  userId: string
  commands: Record<string, CopilotCommand>
}

function copilotPayload(command: CopilotCommand): CopilotCommand {
  const { messageId } = command
  const validText = (text: unknown, limit: number) => typeof text === 'string'
    && text.trim() === text && text.length > 0 && text.length <= limit
    && !/[\u0000-\u0009\u000b-\u001f\u007f-\u009f]/u.test(text)
  if (!copilotMessageId.test(messageId)) throw new Error('COPILOT_MESSAGE_ID_INVALID')
  if ('text' in command && validText(command.text, 400)) return { messageId, text: command.text }
  if ('action' in command && copilotActions.includes(command.action)) {
    const { action, binding, reason } = command
    if (action === 'REFRESH' && !binding) return { messageId, action }
    if (action === 'CONFIRM' && binding && 'taskId' in binding) {
      const { taskId, draftRevision } = binding
      if (/^[0-9a-f-]{36}$/.test(taskId) && Number.isInteger(draftRevision) && draftRevision > 0) {
        return { messageId, action, binding: { taskId, draftRevision } }
      }
    }
    if (['APPROVE', 'REJECT', 'RESUME'].includes(action) && binding && 'proposalId' in binding) {
      const { proposalId, proposalVersion, proposalContentHash } = binding
      if (/^[0-9a-f-]{36}$/.test(proposalId) && Number.isInteger(proposalVersion) && proposalVersion > 0
        && /^[0-9a-f]{64}$/.test(proposalContentHash) && (action !== 'REJECT' || validText(reason, 200))) {
        return { messageId, action, binding: { proposalId, proposalVersion, proposalContentHash },
          ...(action === 'REJECT' ? { reason } : {}) }
      }
    }
  }
  throw new Error('COPILOT_PAYLOAD_INVALID')
}

function savedCopilotCommands(userId: string): CopilotPending {
  const pending = JSON.parse(sessionStorage.getItem(COPILOT_STORAGE_KEY) ?? 'null') as CopilotPending | null
  if (pending?.userId === userId && pending.commands && typeof pending.commands === 'object') return pending
  return { userId, commands: {} }
}

function ownCopilotCommand(commands: CopilotPending['commands'], conversation: string): CopilotCommand | undefined {
  return Object.prototype.hasOwnProperty.call(commands, conversation) ? commands[conversation] : undefined
}

export function readCopilotCommand(userId: string, conversation: string): CopilotCommand | null {
  try {
    const command = ownCopilotCommand(savedCopilotCommands(userId).commands, conversation)
    return command ? copilotPayload(command) : null
  } catch {
    return null
  }
}

export function rememberCopilotCommand(userId: string, conversation: string, command: CopilotCommand): void {
  if (getStoredUser()?.userId !== userId) throw new Error('COPILOT_SESSION_CHANGED')
  const payload = copilotPayload(command)
  const pending = savedCopilotCommands(userId)
  const previous = ownCopilotCommand(pending.commands, conversation)
  if (previous && JSON.stringify(copilotPayload(previous)) !== JSON.stringify(payload)) throw new Error('COPILOT_COMMAND_PENDING')
  pending.commands = { ...pending.commands, [conversation]: payload }
  sessionStorage.setItem(COPILOT_STORAGE_KEY, JSON.stringify(pending))
  if (readCopilotCommand(userId, conversation)?.messageId !== payload.messageId) throw new Error('COPILOT_STORAGE_UNAVAILABLE')
}

export function finishCopilotCommand(userId: string, conversation: string, messageId: string): void {
  try {
    const pending = savedCopilotCommands(userId)
    if (ownCopilotCommand(pending.commands, conversation)?.messageId === messageId) {
      delete pending.commands[conversation]
      sessionStorage.setItem(COPILOT_STORAGE_KEY, JSON.stringify(pending))
    }
  } catch {
    // A recovered command keeps its original UUID and can be safely submitted again.
  }
}

function clearCopilotCommands(): void {
  try {
    sessionStorage.removeItem(COPILOT_STORAGE_KEY)
  } catch {
    // Browser storage can be disabled.
  }
}
