/** LLM 分析查询（application 层；查询键 ['analysis', taskId, scope, caseId]）。 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { isAnalysisInProgress, type AnalysisRecord, type AnalysisScope } from '@/domain/models/aiAnalysis'
import { fetchAnalysis, retryAnalysis, runAnalysis } from '@/infrastructure/api/ai-analysis-api'
import { analysisListFromDto } from '@/infrastructure/adapters/aiAnalysisAdapter'

interface UseAnalysisOptions {
  scope?: string
  testCaseId?: string
  enabled?: boolean
}

export function useTaskAnalysis(taskId: number, options?: UseAnalysisOptions) {
  const enabled = (options?.enabled ?? true) && taskId > 0
  return useQuery({
    queryKey: ['analysis', taskId, options?.scope ?? 'all', options?.testCaseId ?? ''],
    queryFn: async (): Promise<AnalysisRecord[]> =>
      analysisListFromDto(
        await fetchAnalysis({
          taskId,
          scope: options?.scope,
          testCaseId: options?.testCaseId,
        })
      ),
    enabled,
    staleTime: 10_000,
    // 关闭重开/切回页面必须重新取数：分析结果可能在别的入口（任务详情、手动触发）刚更新
    refetchOnMount: 'always',
    // 有 pending/running 的记录时 5s 轮询，完成即停（Socket 事件仅作辅助）
    refetchInterval: (query) => {
      const data = query.state.data as AnalysisRecord[] | undefined
      return data?.some(isAnalysisInProgress) ? 5_000 : false
    },
  })
}

export function useRetryAnalysis(taskId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (analysisId: number) => retryAnalysis(analysisId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['analysis', taskId] })
    },
  })
}

/** 手动触发一次分析（「立即灵犀分析」；忽略任务勾选，force 执行） */
export function useRunAnalysis(taskId: number) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (payload: { scope: AnalysisScope; caseId?: string }) =>
      runAnalysis({ taskId, scope: payload.scope, testCaseId: payload.caseId }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ['analysis', taskId] })
    },
  })
}
