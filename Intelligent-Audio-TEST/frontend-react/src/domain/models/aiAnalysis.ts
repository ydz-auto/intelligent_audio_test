/**
 * LLM 分析领域模型（domain 层，零依赖）。
 * 契约来源：analysis_service /api/v1/analysis（snake_case 由 infrastructure/dto 转换）。
 */

/** 分析项（任务启动时勾选；与后端 AnalysisItem 同值） */
export type AnalysisItemKey = 'caseExecution' | 'caseEvaluation' | 'taskSummary'

/** 分析作用域（与后端 AnalysisScope 同值） */
export type AnalysisScope = 'case_execution' | 'case_evaluation' | 'task'

/** 分析状态（与后端 AnalysisStatus 同值） */
export type AnalysisStatus = 'pending' | 'running' | 'completed' | 'failed' | 'skipped'

export type AnalysisSeverity = 'info' | 'warning' | 'critical'

export type AnalysisVerdict = 'accept' | 'accept_with_risk' | 'reject' | 'insufficient_data'

/** 任务启动时的分析选择（落 Task.config.analysis） */
export interface AnalysisSelection {
  enabled: boolean
  items: Record<AnalysisItemKey, boolean>
  onlyAbnormalCases: boolean
}

export const ANALYSIS_ITEM_LABELS: Record<AnalysisItemKey, string> = {
  caseExecution: '用例执行分析（执行完成即触发）',
  caseEvaluation: '用例评估分析（评估完成触发）',
  taskSummary: '任务总结分析（评估收敛后触发）',
}

/** 任务启动时的分析默认值（负责人设定：默认开启、三项全选、不限制异常用例） */
export const DEFAULT_ANALYSIS_SELECTION: AnalysisSelection = {
  enabled: true,
  items: { caseExecution: true, caseEvaluation: true, taskSummary: true },
  onlyAbnormalCases: false,
}

export const ANALYSIS_SCOPE_LABELS: Record<AnalysisScope, string> = {
  case_execution: '执行分析',
  case_evaluation: '评估分析',
  task: '任务总结',
}

export const ANALYSIS_STATUS_LABELS: Record<AnalysisStatus, string> = {
  pending: '排队中',
  running: '分析中',
  completed: '已完成',
  failed: '失败',
  skipped: '已跳过',
}

export const ANALYSIS_SEVERITY_LABELS: Record<AnalysisSeverity, string> = {
  info: '提示',
  warning: '注意',
  critical: '严重',
}

export const ANALYSIS_VERDICT_LABELS: Record<AnalysisVerdict, string> = {
  accept: '可验收',
  accept_with_risk: '有条件验收',
  reject: '不可验收',
  insufficient_data: '数据不足',
}

export interface AnalysisFinding {
  rootCauses?: Array<{ category?: string; summary?: string; evidence?: string[] }>
  anomalies?: Array<{
    type?: string
    subject?: string
    observed?: string
    baseline?: string
    evidence?: string
  }>
  suggestions?: Array<{ action?: string; reason?: string; priority?: string }>
  confidence?: number
  facts?: Record<string, unknown>
}

export interface AnalysisRecord {
  id: number
  scope: AnalysisScope
  status: AnalysisStatus
  taskId: number
  testCaseId: string
  algorithmType?: string | null
  severity?: AnalysisSeverity | null
  verdict?: AnalysisVerdict | null
  conclusion?: string | null
  findings?: AnalysisFinding | null
  model?: string | null
  skillName?: string | null
  skillVersion?: string | null
  errorCode?: string | null
  errorMessage?: string | null
  createdAt?: string | null
  updatedAt?: string | null
  completedAt?: string | null
}

export function isAnalysisInProgress(record: AnalysisRecord): boolean {
  return record.status === 'pending' || record.status === 'running'
}
