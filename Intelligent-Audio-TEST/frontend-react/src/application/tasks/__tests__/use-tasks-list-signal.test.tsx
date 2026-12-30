/**
 * 任务列表 Tab 快速切换：queryFn 必须把 React Query signal 传给列表请求，
 * 旧 Tab 查询失去订阅时 abort；旧请求晚到也不得覆盖最终 Tab 的数据。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  useTasksList,
  type TaskListFilters,
} from '@/application/tasks/use-tasks-list'
import type { TasksTabKey } from '@/features/tasks/constants'

const apiMocks = vi.hoisted(() => ({
  fetchTaskList: vi.fn(),
  fetchPublishedTaskList: vi.fn(),
}))

vi.mock('@/infrastructure/api/tasks-list-api', async (importOriginal) => {
  const actual =
    await importOriginal<
      typeof import('@/infrastructure/api/tasks-list-api')
    >()
  return {
    ...actual,
    fetchTaskList: apiMocks.fetchTaskList,
    fetchPublishedTaskList: apiMocks.fetchPublishedTaskList,
  }
})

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

const EMPTY_FILTERS: TaskListFilters = {}

describe('useTasksList 快速切换 Tab 取消旧请求', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('daily → published：旧 Tab 请求 signal 被 abort，晚到的旧结果不覆盖最终态', async () => {
    const daily = deferred<{ items: never[]; total: number }>()
    const published = deferred<{ items: never[]; total: number }>()
    let dailySignal: AbortSignal | undefined
    let publishedSignal: AbortSignal | undefined

    apiMocks.fetchTaskList.mockImplementation(
      (query: { signal?: AbortSignal }) => {
        dailySignal = query.signal
        return daily.promise
      }
    )
    apiMocks.fetchPublishedTaskList.mockImplementation(
      (query: { signal?: AbortSignal }) => {
        publishedSignal = query.signal
        return published.promise
      }
    )

    const { result, rerender } = renderHook(
      (props: { tab: TasksTabKey }) => useTasksList(props.tab, EMPTY_FILTERS),
      { initialProps: { tab: 'daily' as TasksTabKey }, wrapper: createWrapper() }
    )

    await waitFor(() =>
      expect(apiMocks.fetchTaskList).toHaveBeenCalledTimes(1)
    )
    expect(dailySignal).toBeDefined()
    expect(dailySignal?.aborted).toBe(false)

    rerender({ tab: 'published' })
    await waitFor(() =>
      expect(apiMocks.fetchPublishedTaskList).toHaveBeenCalledTimes(1)
    )

    expect(dailySignal?.aborted).toBe(true)
    expect(publishedSignal).toBeDefined()
    expect(publishedSignal?.aborted).toBe(false)

    await act(async () => {
      published.resolve({ items: [], total: 1 })
    })
    await waitFor(() => expect(result.current.data?.total).toBe(1))

    // 旧请求即使晚到也不能覆盖当前 published Tab 的最终态
    await act(async () => {
      daily.resolve({ items: [], total: 99 })
    })
    await waitFor(() => expect(result.current.data?.total).toBe(1))
  })
})
