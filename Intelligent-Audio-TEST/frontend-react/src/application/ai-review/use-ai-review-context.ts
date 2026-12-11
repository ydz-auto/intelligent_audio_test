/**
 * 复核上下文装配 hook（application/ai-review，19 规范 §5.3，INT-1064）。
 * 打开复核会话时聚合现有端点构造 AiReviewContext（无新后端，08 §3.8「可先行」）：
 *   GET /tasks/{id}/cases/{id}/results   → 设备×结果列表（result_id/复核标注/评语）
 *   GET /tasks/{id}/cases/{id}/detail    → 设备×维度表（低分维度识别，默认复核维度）
 *   GET /analysis?task_id&test_case_id   → 灵犀分析结论（复核判定的依据）
 *   GET /tasks/results/{task_id}/ai-review-history → 已有 ai_reviews 结论（按 testCaseId 过滤，幂等复用）
 *   INT-1626：历史按结果归属任务查（容器行引用源任务结果，按容器 id 查恒空），
 *   task_id 取结果行 source_task_id（普通任务即自身）。
 * 装配结果作为灵犀Agent 复核会话系统提示 + 首条 assistant 摘要卡输入（§5.2/§5.3）。
 */
import { useQuery } from '@tanstack/react-query'

import { useTaskAnalysis } from '@/application/analysis/use-analysis'
import type { AiReviewContext } from '@/domain/models/review'
import { fetchAiReviewHistory, fetchCaseResults } from '@/infrastructure/api/reviewApi'
import { fetchCaseExecutionDetail } from '@/infrastructure/api/test-execution-api'
import type { CaseMetricPoint } from '@/domain/models/testExecution'

/** 维度 key（@round:{n}/@overall 后缀剥离）→ 维度名 */
function stripRoundSuffix(key: string): string {
  return key.replace(/@(round:\d+|overall)$/i, '')
}

/** 设备×维度表 → 维度名 → 聚合分（多设备/多轮平均；非数值维度跳过，null 无数值） */
function aggregateDimensionScores(
  devices: Array<{ metrics: CaseMetricPoint[] }>
): Array<{ name: string; score: number | null }> {
  const dimMap: Record<string, { sum: number; count: number }> = {}
  for (const device of devices) {
    for (const metric of device.metrics ?? []) {
      const name = stripRoundSuffix(metric.dimension)
      if (!name) continue
      // 维度值为字符串（CaseMetricPoint.value: string）；可解析为数值才参与聚合
      const parsed = Number(metric.value)
      if (!Number.isFinite(parsed)) continue
      dimMap[name] ??= { sum: 0, count: 0 }
      dimMap[name].sum += parsed
      dimMap[name].count += 1
    }
  }
  return Object.entries(dimMap)
    .map(([name, { sum, count }]) => ({
      name,
      score: count > 0 ? sum / count : null,
    }))
    .sort((a, b) => (a.score ?? Infinity) - (b.score ?? Infinity))
}

/**
 * 复核上下文装配（enabled=false 时惰性不请求；消费侧 = 复核会话 Dialog 打开时）。
 * 返回 { context, isLoading, isError, refetch }。
 */
export function useAiReviewContext(
  taskId: number,
  caseId: string,
  enabled: boolean
) {
  const resultsQuery = useQuery({
    queryKey: ['tasks', 'cases', taskId, caseId, 'results'],
    queryFn: () => fetchCaseResults(taskId, caseId),
    enabled,
    staleTime: 15_000,
  })
  const detailQuery = useQuery({
    queryKey: ['test-execution', 'case-detail', taskId, caseId],
    queryFn: () => fetchCaseExecutionDetail(taskId, caseId),
    enabled,
    staleTime: 30_000,
  })
  // INT-1626：AI 复核记录按结果归属任务落库（ai_reviews.task_id = test_results.task_id）。
  // 挑选合并容器行引用源任务结果，按容器 id 查历史恒空 → 用结果行的 sourceTaskId 集合查。
  const sourceTaskIds = [
    ...new Set(
      (resultsQuery.data?.results ?? [])
        .map((r) => r.sourceTaskId)
        .filter((id): id is number => typeof id === 'number' && id > 0)
    ),
  ].sort((a, b) => a - b)
  const historyQuery = useQuery({
    // 普通任务 key 与 useAiReview 轮询历史同源（单结果归属=页面任务），共享缓存与失效；
    // 容器任务（多来源）用来源任务串单独成键
    queryKey: [
      'tasks',
      'ai-reviews',
      'history',
      sourceTaskIds.length === 1 ? sourceTaskIds[0] : sourceTaskIds.join(','),
    ],
    queryFn: async () => {
      const lists = await Promise.all(
        sourceTaskIds.map((id) => fetchAiReviewHistory(id))
      )
      return lists.flat()
    },
    enabled: enabled && sourceTaskIds.length > 0,
    staleTime: 15_000,
  })

  const results = resultsQuery.data
  const detail = detailQuery.data
  const history = historyQuery.data ?? []

  // 灵犀分析记录按「结果归属任务 + 用例」取（容器行归属源任务；普通任务即页面任务）
  const analysisTaskId = results?.results[0]?.sourceTaskId ?? taskId
  const analysisQuery = useTaskAnalysis(analysisTaskId, {
    testCaseId: caseId,
    enabled: enabled && !!caseId,
  })
  const analysisRecords = analysisQuery.data ?? []

  // 无执行结果的用例不开放复核（§5.2 可发起对象：评估已完成/失败且存在执行结果）
  const hasResults = (results?.results.length ?? 0) > 0

  const context: AiReviewContext | null =
    results && detail && enabled
      ? {
          taskId,
          caseId,
          caseName: results.caseName || detail.name || '用例',
          evaluationStatus: detail.evaluationStatus ?? null,
          deviceResults: results.results,
          dimensionScores: aggregateDimensionScores(detail.devices),
          // 现有复核/评语（results 行 lastReviewComment 首条非空）
          reasoning:
            results.results.find((r) => r.lastReviewComment)?.lastReviewComment ??
            null,
          // 已有 ai_reviews 结论（按 testCaseId 过滤，幂等复用；任务历史可能含其他用例记录）
          existingReviews: history.filter((r) => r.testCaseId === caseId),
          // 灵犀分析结论（执行/评估分析；无记录 = 空数组，复核仍可发起）
          analysisRecords,
        }
      : null

  return {
    context,
    hasResults,
    isLoading:
      resultsQuery.isLoading ||
      detailQuery.isLoading ||
      historyQuery.isLoading ||
      analysisQuery.isLoading,
    isError:
      resultsQuery.isError ||
      detailQuery.isError ||
      historyQuery.isError ||
      analysisQuery.isError,
    refetch: () => {
      void resultsQuery.refetch()
      void detailQuery.refetch()
      void historyQuery.refetch()
      void analysisQuery.refetch()
    },
  }
}
