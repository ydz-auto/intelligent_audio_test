/** LLM 分析 API（infrastructure/api 层；snake_case 只出现在 query/dto）。 */
import type { AnalysisListDto, AnalysisRecordDto } from '@/infrastructure/dto/aiAnalysis.dto'
import { request } from '@/infrastructure/api/client'

export interface AnalysisQuery {
  taskId: number
  scope?: string
  testCaseId?: string
}

export async function fetchAnalysis(query: AnalysisQuery): Promise<AnalysisRecordDto[]> {
  const params: Record<string, unknown> = { task_id: query.taskId }
  if (query.scope) params.scope = query.scope
  if (query.testCaseId) params.test_case_id = query.testCaseId
  const dto = await request<AnalysisListDto>('GET', '/analysis', undefined, { params })
  return dto?.items ?? []
}

/** 手动触发一次分析（POST /analysis/run；忽略任务勾选与仅异常过滤 = force） */
export async function runAnalysis(payload: {
  taskId: number
  scope: string
  testCaseId?: string
}): Promise<void> {
  await request<unknown>('POST', '/analysis/run', {
    scope: payload.scope,
    task_id: payload.taskId,
    test_case_id: payload.testCaseId,
  })
}

export async function retryAnalysis(id: number): Promise<void> {
  await request<unknown>('POST', `/analysis/${id}/retry`)
}
