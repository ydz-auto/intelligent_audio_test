/**
 * 工作台查询取消：dashboard details/summary 卸载时 abort 在途请求；
 * 图表粒度快速切换时旧粒度请求被 abort，晚到旧结果不覆盖最终粒度。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useDashboardStats } from '@/application/dashboard/use-dashboard-stats'
import { useDashboardSummary } from '@/application/dashboard/use-dashboard-summary'
import { useTaskDomainStats } from '@/application/dashboard/use-task-domain-stats'

const apiMocks = vi.hoisted(() => ({
  fetchHomeStatsDetails: vi.fn(),
  fetchHomeStatsSummary: vi.fn(),
  fetchTaskDomainStats: vi.fn(),
}))

vi.mock('@/infrastructure/api/home', () => ({
  fetchHomeStatsDetails: apiMocks.fetchHomeStatsDetails,
}))
vi.mock('@/infrastructure/api/home-api', () => ({
  fetchHomeStatsSummary: apiMocks.fetchHomeStatsSummary,
}))
vi.mock('@/infrastructure/api/tasks-api', () => ({
  fetchTaskDomainStats: apiMocks.fetchTaskDomainStats,
}))
vi.mock('@/application/hooks/use-permissions', () => ({
  usePermissions: () => ({
    user: null,
    roleCode: 'admin',
    hasPermission: () => true,
    hasAnyPermission: () => true,
    hasRole: () => true,
  }),
}))

interface Deferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
}

function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
}

const DETAILS = {
  testCases: { total: 0, groups: 0 },
  tasks: { total: 0, completed: 0, running: 0, failed: 0 },
  devices: { online: 0, offline: 0, total: 0 },
  audioFiles: { total: 0, dry: 0, noise: 0, prompt: 0 },
  playbackDevices: 0,
  apis: { online: 0, offline: 0, total: 1 },
  reports: 0,
  dimensions: { total: 0, withEndpoints: 0, endpoints: 0 },
  updatedAt: null,
}

const SUMMARY = {
  recentTasks: [],
  topGroups: [],
  deviceStatus: { online: 0, offline: 0 },
}

function domainStats(granularity: 'day' | 'week') {
  return {
    total: 0,
    deleted_total: 0,
    status_counts: {},
    type_counts: { api: 0, e2e: 0, mixed: 0 },
    trend: [],
    granularity,
  }
}

describe('工作台查询 signal 透传与取消', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('details/summary 请求收到 signal，卸载时信号被 abort', async () => {
    const details = deferred<typeof DETAILS>()
    const summary = deferred<typeof SUMMARY>()
    let detailsSignal: AbortSignal | undefined
    let summarySignal: AbortSignal | undefined

    apiMocks.fetchHomeStatsDetails.mockImplementation(
      (options: { signal?: AbortSignal }) => {
        detailsSignal = options.signal
        return details.promise
      }
    )
    apiMocks.fetchHomeStatsSummary.mockImplementation(
      (options: { signal?: AbortSignal }) => {
        summarySignal = options.signal
        return summary.promise
      }
    )

    const { unmount } = renderHook(
      () => ({
        details: useDashboardStats(),
        summary: useDashboardSummary(),
      }),
      { wrapper: createWrapper() }
    )

    await waitFor(() => {
      expect(apiMocks.fetchHomeStatsDetails).toHaveBeenCalledTimes(1)
      expect(apiMocks.fetchHomeStatsSummary).toHaveBeenCalledTimes(1)
    })
    expect(detailsSignal).toBeDefined()
    expect(summarySignal).toBeDefined()
    expect(detailsSignal?.aborted).toBe(false)
    expect(summarySignal?.aborted).toBe(false)

    unmount()

    expect(detailsSignal?.aborted).toBe(true)
    expect(summarySignal?.aborted).toBe(true)
  })

  it('粒度快速切换：旧粒度请求被 abort，晚到旧结果不覆盖最终粒度', async () => {
    const day = deferred<ReturnType<typeof domainStats>>()
    const week = deferred<ReturnType<typeof domainStats>>()
    const signals: Record<string, AbortSignal | undefined> = {}

    apiMocks.fetchTaskDomainStats.mockImplementation(
      (granularity: 'day' | 'week', options: { signal?: AbortSignal }) => {
        signals[granularity] = options?.signal
        return granularity === 'day' ? day.promise : week.promise
      }
    )

    const { result, rerender } = renderHook(
      (props: { granularity: 'day' | 'week' }) =>
        useTaskDomainStats(props.granularity),
      {
        initialProps: { granularity: 'day' } as {
          granularity: 'day' | 'week'
        },
        wrapper: createWrapper(),
      }
    )

    await waitFor(() =>
      expect(apiMocks.fetchTaskDomainStats).toHaveBeenCalledWith(
        'day',
        expect.any(Object)
      )
    )
    expect(signals.day?.aborted).toBe(false)

    rerender({ granularity: 'week' })
    await waitFor(() =>
      expect(apiMocks.fetchTaskDomainStats).toHaveBeenCalledWith(
        'week',
        expect.any(Object)
      )
    )
    expect(signals.day?.aborted).toBe(true)

    await act(async () => {
      week.resolve(domainStats('week'))
    })
    await waitFor(() => expect(result.current.data?.granularity).toBe('week'))

    await act(async () => {
      day.resolve(domainStats('day'))
    })
    await waitFor(() => expect(result.current.data?.granularity).toBe('week'))
  })
})
