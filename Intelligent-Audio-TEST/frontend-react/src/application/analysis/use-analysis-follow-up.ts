/**
 * 灵犀分析「追问」编排（application/analysis）。
 * 把分析结论作为上下文消息并入灵犀Agent 主对话（同灵犀复核 expandToAiChat 口径：
 * 结论摘要先进主会话，再导航到 /ai-chat 由 URL 契约预填追问指令），
 * 主会话里可基于该结论继续追问，分析记录 id 作幂等键不重复注入。
 */
import { useNavigate } from '@tanstack/react-router'

import type { AnalysisRecord } from '@/domain/models/aiAnalysis'
import { buildAnalysisContextMessage } from '@/features/ai-analysis/constants'
import { useAiChatSession } from '@/infrastructure/stores/aiChatSessionStore'

export interface AnalysisFollowUpArgs {
  taskId: number
  /** 用例级分析传用例 id（任务级总结不传） */
  caseId?: string
  record: AnalysisRecord
}

export function useAnalysisFollowUp() {
  const navigate = useNavigate()

  return (args: AnalysisFollowUpArgs) => {
    const now = Date.now()
    // 同一条分析记录只注入一次（重复点「追问灵犀」不重复堆上下文消息）
    const messageKey = `analysis-context-${args.record.id}`
    useAiChatSession.getState().updateMessages((prev) => {
      if (prev.some((message) => message.key === messageKey)) return prev
      return [
        {
          key: messageKey,
          from: 'assistant' as const,
          versions: [
            {
              id: `${messageKey}-v1`,
              content: buildAnalysisContextMessage(args),
            },
          ],
          createdAt: now,
          status: 'complete' as const,
        },
        ...prev,
      ]
    })
    void navigate({
      to: '/ai-chat',
      search: {
        analysisTask: String(args.taskId),
        analysisCase: args.caseId,
      },
    })
  }
}
