/** LLM 分析查询（application 层；查询键 ['analysis', taskId, scope, caseId]）。 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { isAnalysisInProgress, type AnalysisRecord } from '@/domain/models/aiAnalysis'
import { fetchAnalysis, retryAnalysis } from '@/infrastructure/api/ai-analysis-api'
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
