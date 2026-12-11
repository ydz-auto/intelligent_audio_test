/**
 * AI 对话会话状态（interfaces 层 hooks；08_AI对话页.md §3.1B/§3.7）。
 * 缺省绑定整页主对话（useAiChatSession，localStorage 持久化）；浮窗侧边会话传
 * useWorkbenchAiChatSession（内存态旁路线程，关窗即弃），两者独立、互不覆写。
 * config/messages 由 store 持有并订阅持久化；URL 上下文只作用于主对话。
 * URL 契约：/ai-chat?report={id} / /ai-chat?task={id} 绑定上下文并预填指令（§3.7）。
 */
import { useEffect, useState } from 'react'

import {
  useAiChatSession,
  type AiChatInitialContext,
  type AiChatSessionStore,
} from '@/infrastructure/stores/aiChatSessionStore'
import { buildAnalysisExpandPrompt } from '@/features/ai-analysis/constants'
import { buildReviewExpandPrompt } from '@/features/ai-review/constants'

type InitialContext = AiChatInitialContext

/**
 * URL 入口预填指令（§3.7）：/ai-chat?report={id} 进入即预填「帮我把报告 #{id} 的测试结果
 * 生成一份可交付报告」；/ai-chat?task={id} 预填「帮我把任务 #{id} 的测试结果生成一份报告」；
 * /ai-chat?reviewTask={id}&reviewCase={caseId}（AI 复核「展开到 /ai-chat」进入态）预填
 * 「请复核任务 #{id} 用例 {caseId} 的评估结果…」；
 * /ai-chat?analysisTask={id}&analysisCase={caseId}（灵犀分析「追问」进入态）预填
 * 「请基于上面的灵犀分析结论继续深挖…」。
 */
function buildInitialPrompt(context?: InitialContext): string | undefined {
  const report = context?.report
  const reportId = Number(report)
  if (report && Number.isFinite(reportId)) {
    return `帮我把报告 #${reportId} 的测试结果生成一份可交付报告`
  }
  const task = context?.task
  const taskId = Number(task)
  if (task && Number.isFinite(taskId)) {
    return `帮我把任务 #${taskId} 的测试结果生成一份报告`
  }
  const reviewTask = context?.reviewTask
  const reviewTaskId = Number(reviewTask)
  const reviewCase = context?.reviewCase
  if (reviewTask && Number.isFinite(reviewTaskId) && reviewCase) {
    return buildReviewExpandPrompt(reviewTaskId, reviewCase)
  }
  const analysisTask = context?.analysisTask
  const analysisTaskId = Number(analysisTask)
  if (analysisTask && Number.isFinite(analysisTaskId)) {
    return buildAnalysisExpandPrompt(analysisTaskId, context?.analysisCase)
  }
  return undefined
}

export function useChatState(
  context?: InitialContext,
  store: AiChatSessionStore = useAiChatSession
) {
  const config = store((s) => s.config)
  const messages = store((s) => s.messages)
  const contextStatus = store((s) => s.contextStatus)
  /** 本地会话快照（IndexedDB）载入中：页面显示骨架，避免先闪空态 */
  const conversationLoading = store((s) => s.conversationLoading)
  const updateMessages = store((s) => s.updateMessages)
  const updateConfig = store((s) => s.updateConfig)
  const clearMessages = store((s) => s.clearMessages)
  const applyInitialContext = store((s) => s.applyInitialContext)

  // URL 契约（§3.7）：挂载时绑定 report/task 上下文（store 内做已存 config 优先/同上下文保持）
  useEffect(() => {
    applyInitialContext(context)
  }, [applyInitialContext, context])

  // 预填指令（页面级草稿，不入共享会话：浮窗无 URL 上下文，仅 /ai-chat 整页使用）
  const [initialPrompt] = useState(() => buildInitialPrompt(context))
  const [isLoadingMessages] = useState(false)

  return {
    config,
    messages,
    /** URL 上下文名称解析状态（INT-1936：页面据 failed 标降级名失败态） */
    contextStatus,
    initialPrompt,
    isLoadingMessages,
    /** 本地会话快照载入中（与 run store 的历史回填合并给骨架态） */
    conversationLoading,
    updateMessages,
    updateConfig,
    clearMessages,
  }
}
