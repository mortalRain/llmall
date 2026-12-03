import { get, post } from '@/api/http'
import type { MarketingProposal, Report, SyntheticCampaign, SyntheticCampaignReport } from '@/api/merchantAgent'

export interface CopilotSummary {
  conversationId: string
  title: string
  updatedAt: string
  shopIds: string[]
}
export type CopilotAction = 'CONFIRM' | 'APPROVE' | 'REJECT' | 'RESUME' | 'REFRESH'
export type CopilotBinding = { taskId: string; draftRevision: number }
  | { proposalId: string; proposalVersion: number; proposalContentHash: string }
export type CopilotCommand =
  | { messageId: string; text: string }
  | { messageId: string; action: CopilotAction; reason?: string; binding?: CopilotBinding }

export interface CopilotDraft {
  shopId?: string
  goal?: string
  revision?: number
  budgetCents?: number
  discountCents?: number
  quantity?: number
  costCents?: number
  payValueCents?: number
  faceValueCents?: number
  durationDays?: number
  evidenceRefs?: string[]
  validation?: string
  provenance?: string
  riskCodes?: string[]
  previousTerms?: { budgetCents: number; discountCents: number; costCents: number }
}

export interface CopilotTaskCards {
  taskId?: string | null
  taskState?: string | null
  threadId?: string | null
  stage?: string | null
  isolatedPublicationAvailable?: boolean
  report?: Report | null
  draft?: CopilotDraft | null
  proposal?: (MarketingProposal & { proposalContentHash: string }) | null
  campaign?: SyntheticCampaign | null
  review?: SyntheticCampaignReport | null
  goal?: string | null
}

export interface CopilotView extends CopilotSummary, CopilotTaskCards {
  messages: { messageId: string; role: 'user' | 'assistant'; text: string;
    modelUsage?: { status: string; provenance: string; model: string; stage: string; requestKey: string; evidenceRefs: string[] } }[]
  archivedTasks?: CopilotTaskCards[]
  error?: string | null
  pendingMessageId?: string | null
  pendingAction?: string | null
}

const base = '/merchant-agent/copilot/conversations'
const detail = (id: string) => base + '/' + encodeURIComponent(id)

export const merchantCopilot = {
  list: (expectedUserId: string) => get<CopilotSummary[]>(base, { expectedUserId }),
  create: (shopIds: string[], expectedUserId: string) => post<CopilotView>(base, { shopIds }, { expectedUserId }),
  read: (id: string, expectedUserId: string) => get<CopilotView>(detail(id), { expectedUserId }),
  send: (id: string, command: CopilotCommand, expectedUserId: string) =>
    post<CopilotView>(detail(id) + ('text' in command ? '/messages' : '/actions'), command, {
      expectedUserId,
      timeout: 90000,
    }),
}
