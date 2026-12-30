/**
 * 任务域统计 query（application 层）：图表区数据源 + 概览卡 sparkline 派生。
 * granularity 进 queryKey（04_控制台.md §3.7：粒度切换即重查）。
 */
import { useQuery } from '@tanstack/react-query'
import { useMemo } from 'react'

import type { TaskDomainStats, TrendPoint } from '@/domain/models/stats'
import { fetchTaskDomainStats } from '@/infrastructure/api/tasks-api'
import { usePermissions } from '@/application/hooks/use-permissions'

export type TrendGranularity = TaskDomainStats['granularity']

const SPARKLINE_BUCKETS = 12

/**
 * trend 按时间均分 12 桶计数（buildSummarySparklines 等价平移，04_控制台.md §3.5）。
 */
export function buildSummarySparklines(trend: TrendPoint[]): number[] {
  const buckets = Array.from({ length: SPARKLINE_BUCKETS }, () => 0)
  for (const [index, point] of trend.entries()) {
    const bucket = Math.min(
      SPARKLINE_BUCKETS - 1,
      Math.floor((index / Math.max(trend.length, 1)) * SPARKLINE_BUCKETS)
    )
    buckets[bucket] += point.count
  }
  return buckets
}

export interface TaskDomainStatsOptions {
  /** 覆盖默认门控（默认 = task:read 权限判定；INT-1289：无权限不发 /tasks/stats 请求） */
  enabled?: boolean
}

export function useTaskDomainStats(
  granularity: TrendGranularity,
  options?: TaskDomainStatsOptions
) {
  const { hasPermission } = usePermissions()
  const canRead = options?.enabled ?? hasPermission('task:read')
  const query = useQuery({
    queryKey: ['tasks', 'domain-stats', granularity],
    queryFn: ({ signal }) => fetchTaskDomainStats(granularity, { signal }),
    staleTime: 30_000,
    // INT-1289：/tasks/stats 属 task:read 接口——无权限置 disabled，消费侧降级空 sparkline / 整行隐藏
    enabled: canRead,
  })

  const taskTrendSparkline = useMemo(
    () => buildSummarySparklines(query.data?.trend ?? []),
    [query.data?.trend]
  )

  return { ...query, taskTrendSparkline }
}
