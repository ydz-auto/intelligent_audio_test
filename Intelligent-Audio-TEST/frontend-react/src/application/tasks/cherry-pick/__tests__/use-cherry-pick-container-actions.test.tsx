/**
 * 挑选合并容器批量删除 toast 计数口径：
 * 与任务列表 batchRemove 同源，按后端 deleted_count/skipped_count 展示；
 * 计数缺失回退所选容器数，0 用 info 提示无变更。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const batchDeleteTasks = vi.hoisted(() => vi.fn())
const favoriteTask = vi.hoisted(() => vi.fn())

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), info: vi.fn(), error: vi.fn() },
}))
vi.mock('@/infrastructure/api/tasks-actions-api', () => ({
  batchDeleteTasks,
  favoriteTask,
}))

const { useCherryPickContainerActions } = await import(
  '../use-cherry-pick-container-actions'
)

function setup() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  const { result } = renderHook(() => useCherryPickContainerActions(), { wrapper })
  return result
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('useCherryPickContainerActions 批量删除 toast 按后端计数展示', () => {
  it('所选 2 个但后端删除 1 个、跳过 1 个 → 提示实际 1 个并补充跳过数', async () => {
    const result = setup()
    batchDeleteTasks.mockResolvedValueOnce({ deletedCount: 1, skippedCount: 1 })

    await act(async () => {
      await result.current.batchRemove.mutateAsync([601, 602])
    })

    expect(toast.success).toHaveBeenCalledWith('已批量移入回收站 1 个（跳过 1 个）')
    expect(toast.success).not.toHaveBeenCalledWith('已批量移入回收站 2 个')
  })

  it('deleted_count=0 且 skipped_count=2 → info 提示未删除任何容器', async () => {
    const result = setup()
    batchDeleteTasks.mockResolvedValueOnce({ deletedCount: 0, skippedCount: 2 })

    await act(async () => {
      await result.current.batchRemove.mutateAsync([601, 602])
    })

    expect(toast.info).toHaveBeenCalledWith(
      '未删除任何容器：2 个容器已跳过（可能不存在、已删除或无权限）'
    )
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('计数缺失（null）→ 回退按所选容器数提示', async () => {
    const result = setup()
    batchDeleteTasks.mockResolvedValueOnce({
      deletedCount: null,
      skippedCount: null,
    })

    await act(async () => {
      await result.current.batchRemove.mutateAsync([601, 602])
    })

    expect(toast.success).toHaveBeenCalledWith('已批量移入回收站 2 个')
  })
})
