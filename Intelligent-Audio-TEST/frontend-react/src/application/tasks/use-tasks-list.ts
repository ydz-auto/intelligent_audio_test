/**
 * 任务域列表 query（application 层，09_任务域.md §3.2 URL 态 → queryKey）。
 * 日常/已发布共用同一 useQuery 骨架：tab + search + 各页签专属筛选 + 分页 进 queryKey。
 * 「挑选合并」页签列表由 features/tasks/cherry-pick/index.tsx 自持
 * （统一容器列表 merged ∪ cherry_pick，§11-1；本 hook 不再承载）。
 * mock 桩见 infrastructure/api/tasks-list-api.ts（接线后仅替换桩实现）。
 */
import { useQuery } from '@tanstack/react-query'

import {
  fetchPublishedTaskList,
  fetchTaskList,
} from '@/infrastructure/api/tasks-list-api'
import type { TasksTabKey } from '@/features/tasks/constants'

export interface TaskListFilters {
  search?: string
  executionStatus?: string | null
  evaluationStatus?: string | null
  tags?: string[]
  timeRange?: string
  ptStatus?: string | null
  mergeStatus?: string | null
  favorite?: boolean
  trash?: boolean
  algorithmType?: string | null
  /** 自定义时间范围（YYYY-MM-DD；含首尾自然日） */
  startDate?: string
  endDate?: string
  /** 被测设备 ID（OR） */
  deviceIds?: string[]
  /** 被测用例 ID（OR） */
  caseIds?: string[]
  /** 分页（§3.11 URL 化分页：page/pageSize 进 search，接线后随 useTableUrlState） */
  page?: number
  pageSize?: number
}

function parseYmd(ymd: string): [number, number, number] | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(ymd.trim())
  if (!m) return null
  return [Number(m[1]), Number(m[2]), Number(m[3])]
}

function localStartIso(ymd: string): string | undefined {
  const parts = parseYmd(ymd)
  if (!parts) return undefined
  const [y, m, d] = parts
  return new Date(y, m - 1, d, 0, 0, 0, 0).toISOString()
}

function localEndIso(ymd: string): string | undefined {
  const parts = parseYmd(ymd)
  if (!parts) return undefined
  const [y, m, d] = parts
  return new Date(y, m - 1, d, 23, 59, 59, 999).toISOString()
}

/** 时间范围 → 后端 start_date/end_date（今日/昨日/近7天/近30天/自定义；本地自然日边界） */
export function timeRangeToDateBounds(
  timeRange: string | undefined,
  customStart?: string,
  customEnd?: string
): { startDate?: string; endDate?: string } {
  if (!timeRange || timeRange === 'all') return {}
  const now = new Date()
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  switch (timeRange) {
    case 'today':
      return { startDate: today.toISOString() }
    case 'yesterday': {
      const yesterday = new Date(today.getTime() - 24 * 60 * 60 * 1000)
      return { startDate: yesterday.toISOString(), endDate: today.toISOString() }
    }
    case 'week':
      return { startDate: new Date(today.getTime() - 7 * 24 * 60 * 60 * 1000).toISOString() }
    case 'month':
      return { startDate: new Date(today.getTime() - 30 * 24 * 60 * 60 * 1000).toISOString() }
    case 'custom': {
      const startDate = customStart ? localStartIso(customStart) : undefined
      const endDate = customEnd ? localEndIso(customEnd) : undefined
      return { startDate, endDate }
    }
    default:
      return {}
  }
}

function formatLocalWallClock(ymd: string, suffix: string): string | undefined {
  const parts = parseYmd(ymd)
  if (!parts) return undefined
  const [y, m, d] = parts
  return `${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')} ${suffix}`
}

function toYmd(date: Date): string {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

/**
 * 已发布任务时间边界：published_tasks.published_at 列按东八区墙钟存储
 * （utc8now 写入口径），故下发本地墙钟 naive 串（YYYY-MM-DD HH:MM:SS）。
 */
export function timeRangeToPublishedDateBounds(
  timeRange: string | undefined,
  customStart?: string,
  customEnd?: string
): { startDate?: string; endDate?: string } {
  if (!timeRange || timeRange === 'all') return {}
  const now = new Date()
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  switch (timeRange) {
    case 'today':
      return { startDate: formatLocalWallClock(toYmd(today), '00:00:00') }
    case 'yesterday': {
      const yesterday = new Date(today.getTime() - 24 * 60 * 60 * 1000)
      return {
        startDate: formatLocalWallClock(toYmd(yesterday), '00:00:00'),
        endDate: formatLocalWallClock(toYmd(yesterday), '23:59:59.999999'),
      }
    }
    case 'week':
      return {
        startDate: formatLocalWallClock(
          toYmd(new Date(today.getTime() - 7 * 24 * 60 * 60 * 1000)),
          '00:00:00'
        ),
      }
    case 'month':
      return {
        startDate: formatLocalWallClock(
          toYmd(new Date(today.getTime() - 30 * 24 * 60 * 60 * 1000)),
          '00:00:00'
        ),
      }
    case 'custom':
      return {
        startDate: customStart ? formatLocalWallClock(customStart, '00:00:00') : undefined,
        endDate: customEnd ? formatLocalWallClock(customEnd, '23:59:59.999999') : undefined,
      }
    default:
      return {}
  }
}

/** 全局算法联动（INT-344 Zustand；非空时请求自动附 algorithm_type） */
export function useTasksList(tab: TasksTabKey, filters: TaskListFilters) {
  const queryKey = ['tasks', tab, filters] as const

  return useQuery({
    queryKey,
    queryFn: async ({ signal }) => {
      switch (tab) {
        case 'published': {
          const bounds = timeRangeToPublishedDateBounds(
            filters.timeRange,
            filters.startDate,
            filters.endDate
          )
          return fetchPublishedTaskList({
            page: filters.page,
            perPage: filters.pageSize,
            search: filters.search,
            ptStatus: filters.ptStatus,
            algorithmType: filters.algorithmType,
            ...bounds,
            signal,
          })
        }
        case 'cherry-picks':
          // 统一容器列表由 CherryPickTab 自持（§11-1 客户端双查询合并）
          return { items: [], total: 0 }
        case 'daily':
        default:
          return fetchTaskList({
            page: filters.page,
            perPage: filters.pageSize,
            search: filters.search,
            executionStatus: filters.executionStatus,
            evaluationStatus: filters.evaluationStatus,
            tags: filters.tags,
            favorite: filters.favorite,
            trash: filters.trash,
            algorithmType: filters.algorithmType,
            deviceIds: filters.deviceIds,
            caseIds: filters.caseIds,
            ...timeRangeToDateBounds(
              filters.timeRange,
              filters.startDate,
              filters.endDate
            ),
            signal,
          })
      }
    },
    staleTime: 15_000,
  })
}
