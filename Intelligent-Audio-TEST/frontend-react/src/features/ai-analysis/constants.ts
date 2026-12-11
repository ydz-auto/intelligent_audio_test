/**
 * 灵犀分析「追问」文案（interfaces 层 features/ai-analysis）。
 * 分析结论可并入灵犀Agent 主对话上下文继续追问：上下文消息 + 预填指令
 * （URL 契约 /ai-chat?analysisTask={id}&analysisCase={caseId}，与灵犀复核「展开到 /ai-chat」同语言）。
 */
import {
  ANALYSIS_SCOPE_LABELS,
  ANALYSIS_SEVERITY_LABELS,
  ANALYSIS_STATUS_LABELS,
  ANALYSIS_VERDICT_LABELS,
  type AnalysisRecord,
} from '@/domain/models/aiAnalysis'

/** 上下文消息里单组条目的上限（根因/建议各取前几条，避免刷屏） */
const CONTEXT_MAX_ITEMS = 3

/** 分析记录 → 摘要行（分析项 / 状态 / 判定 / 级别） */
function analysisHeadline(record: AnalysisRecord): string {
  return [
    ANALYSIS_SCOPE_LABELS[record.scope],
    ANALYSIS_STATUS_LABELS[record.status],
    record.verdict ? ANALYSIS_VERDICT_LABELS[record.verdict] : null,
    record.severity ? `级别：${ANALYSIS_SEVERITY_LABELS[record.severity]}` : null,
  ]
    .filter(Boolean)
    .join(' / ')
}

/** 根因 / 建议摘要（首几条；无内容返回空数组） */
function pickItems(items: Array<string | undefined>): string[] {
  return items
    .map((item) => item?.trim())
    .filter((item): item is string => !!item)
    .slice(0, CONTEXT_MAX_ITEMS)
}

/**
 * 分析记录 → 追问上下文消息（markdown，作为 assistant 消息并入主对话）。
 * 复核/追问都以平台数据为准，故把结论、根因、建议一并带出。
 */
export function buildAnalysisContextMessage(args: {
  taskId: number
  caseId?: string
  record: AnalysisRecord
}): string {
  const record = args.record
  const scope = args.caseId ? `任务 #${args.taskId} ｜ 用例 ${args.caseId}` : `任务 #${args.taskId}`
  const rootCauses = pickItems(
    (record.findings?.rootCauses ?? []).map((item) => item.summary)
  )
  const suggestions = pickItems(
    (record.findings?.suggestions ?? []).map((item) => item.action)
  )
  const lines = [
    `**灵犀分析结论**（${scope}）`,
    `- 分析项：${analysisHeadline(record)}`,
    record.conclusion ? `- 结论：${record.conclusion.trim()}` : null,
    rootCauses.length > 0 ? `- 根因：${rootCauses.join('；')}` : null,
    suggestions.length > 0 ? `- 建议：${suggestions.join('；')}` : null,
  ].filter((line): line is string => !!line)
  return lines.join('\n')
}

/** 追问入口预填指令（/ai-chat?analysisTask={id}&analysisCase={caseId}） */
export function buildAnalysisExpandPrompt(taskId: number, caseId?: string): string {
  const scope = caseId ? `任务 #${taskId} 用例 ${caseId}` : `任务 #${taskId}`
  return `请基于上面的灵犀分析结论（${scope}）继续深挖：结论是否成立？根因是否有遗漏？下一步该做什么？`
}
