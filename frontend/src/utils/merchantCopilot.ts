import type { CopilotAction, CopilotTaskCards } from '@/api/merchantCopilot'

const proposalLabels: Record<string, string> = {
  WAITING_SIMULATED_REVIEW: '等待门店 OWNER 模拟审批',
  SIMULATED_APPROVED: '隔离模拟审批已通过，尚未发布真实营销活动',
  SIMULATED_REJECTED: '隔离模拟审批已驳回',
  SIMULATED_EXECUTION_RECORDED: '隔离模拟审批已通过，尚未发布真实营销活动',
  SUPERSEDED: '已有更新版本',
}

export function copilotProposalStatus(status: string) {
  return proposalLabels[status] ?? '请核对审批状态'
}

export function copilotOwnerActions(view: CopilotTaskCards): CopilotAction[] {
  const { proposal, stage, isolatedPublicationAvailable } = view
  if (proposal?.canDecide !== true) return []
  if (stage === 'OWNER_APPROVAL_INTERRUPT' && proposal.status === 'WAITING_SIMULATED_REVIEW') return ['APPROVE', 'REJECT']
  if (isolatedPublicationAvailable === true && (stage === 'REVALIDATE' || stage === 'RESUME_OWNER_DECISION')
      && (proposal.status === 'SIMULATED_APPROVED' || proposal.status === 'SIMULATED_EXECUTION_RECORDED')) return ['RESUME']
  return []
}

export function copilotProgress(state?: string | null) {
  const messages: Record<string, string> = {
    QUEUED: '分析任务已排队',
    RUNNING: '正在读取经营数据并核验分析',
    SUCCEEDED: '经营分析已完成',
    FAILED: '经营分析失败，请检查输入后重试',
    CANCEL_REQUESTED: '正在处理取消请求',
    CANCELLED: '经营分析已取消',
    UNKNOWN: '经营分析结果待核查',
    RESULT_VERIFICATION_REQUIRED: '经营分析报告待核验',
  }
  return {
    text: state ? messages[state] ?? '经营分析状态待核查' : '',
    polling: state === 'QUEUED' || state === 'RUNNING' || state === 'CANCEL_REQUESTED',
    canContinue: state === 'SUCCEEDED',
  }
}

export function copilotCommandFailure(status?: number) {
  if (status === 401 || status === 403 || status === 404) {
    return { text: '当前会话不可用或门店权限已变化，请重新读取会话。', retrySame: false }
  }
  if (status === 409) {
    return { text: '会话状态已变化，请重新读取后再操作。', retrySame: false }
  }
  if (status === 400 || status === 422) {
    return { text: '请求未通过业务校验，请检查输入和当前会话状态。', retrySame: false }
  }
  return { text: '未能确认操作结果。重试会使用同一个请求编号。', retrySame: true }
}
