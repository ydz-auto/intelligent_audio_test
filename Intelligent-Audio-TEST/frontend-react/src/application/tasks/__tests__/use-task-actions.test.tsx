/**
 * 任务批量操作 toast 计数口径（评审 P3）：
 * 按后端实际变更数（updated_count / restored_count / purged_count）展示，
 * 不再用所选任务数；0 值提示无变更，计数缺失回退所选数。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { toast } from 'sonner'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const batchTagTasks = vi.hoisted(() => vi.fn())
const batchRestoreTasks = vi.hoisted(() => vi.fn())
const batchPurgeTasks = vi.hoisted(() => vi.fn())
const batchDeleteTasks = vi.hoisted(() => vi.fn())

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), info: vi.fn(), error: vi.fn() },
}))
vi.mock('@/infrastructure/api/tasks-actions-api', () => ({
  batchTagTasks,
  batchRestoreTasks,
  batchPurgeTasks,
  batchDeleteTasks,
  deleteTask: vi.fn(),
  favoriteTask: vi.fn(),
  purgeTask: vi.fn(),
  removeTaskCase: vi.fn(),
  restoreTask: vi.fn(),
  unfavoriteTask: vi.fn(),
  updateTask: vi.fn(),
}))
vi.mock('@/infrastructure/api/tasks-control-api', () => ({
  controlTask: vi.fn(),
  stopTask: vi.fn(),
}))

const { useTaskActions } = await import('../use-task-actions')

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  const { result } = renderHook(() => useTaskActions(), { wrapper })
  return result
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('useTaskActions 批量标签 toast 按后端 updated_count 展示', () => {
  it('添加标签：所选 2 个但后端仅新增 1 条关联 → 提示实际 1 条，不按所选数', async () => {
    const result = setup()
    batchTagTasks.mockResolvedValueOnce({ updatedCount: 1 })

    await act(async () => {
      await result.current.batchTag.mutateAsync({
        action: 'add_tags',
        taskIds: [11, 12],
        tags: ['夜间'],
      })
    })

    expect(toast.success).toHaveBeenCalledWith('已添加 1 条任务标签关联')
    expect(toast.success).not.toHaveBeenCalledWith('已为 2 个任务添加标签')
    expect(toast.info).not.toHaveBeenCalled()
  })

  it('移除标签：多标签多任务的实际关联删除数（3）原样展示', async () => {
    const result = setup()
    batchTagTasks.mockResolvedValueOnce({ updatedCount: 3 })

    await act(async () => {
      await result.current.batchTag.mutateAsync({
        action: 'remove_tags',
        taskIds: [11, 12],
        tags: ['夜间', '车载'],
      })
    })

    expect(toast.success).toHaveBeenCalledWith('已移除 3 条任务标签关联')
  })

  it('添加标签 updated_count=0 → info 提示所选任务已全部包含，不报成功', async () => {
    const result = setup()
    batchTagTasks.mockResolvedValueOnce({ updatedCount: 0 })

    await act(async () => {
      await result.current.batchTag.mutateAsync({
        action: 'add_tags',
        taskIds: [11, 12],
        tags: ['夜间'],
      })
    })

    expect(toast.info).toHaveBeenCalledWith('所选任务已全部包含所选标签，未发生变更')
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('移除标签 updated_count=0 → info 提示所选任务均不含标签，不报成功', async () => {
    const result = setup()
    batchTagTasks.mockResolvedValueOnce({ updatedCount: 0 })

    await act(async () => {
      await result.current.batchTag.mutateAsync({
        action: 'remove_tags',
        taskIds: [11, 12],
        tags: ['夜间'],
      })
    })

    expect(toast.info).toHaveBeenCalledWith('所选任务均不含所选标签，未发生变更')
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('响应缺 updated_count（null）→ 回退按所选任务数提示', async () => {
    const result = setup()
    batchTagTasks.mockResolvedValueOnce({ updatedCount: null })

    await act(async () => {
      await result.current.batchTag.mutateAsync({
        action: 'add_tags',
        taskIds: [11, 12],
        tags: ['夜间'],
      })
    })

    expect(toast.success).toHaveBeenCalledWith('已为 2 个任务添加标签')
  })
})

describe('useTaskActions 批量恢复/彻底删除 toast 按后端计数展示', () => {
  it('批量恢复：所选 2 个但后端仅恢复 1 个 → 提示实际 1 个', async () => {
    const result = setup()
    batchRestoreTasks.mockResolvedValueOnce({ restoredCount: 1 })

    await act(async () => {
      await result.current.batchRestore.mutateAsync([11, 12])
    })

    expect(toast.success).toHaveBeenCalledWith('已批量恢复 1 个')
  })

  it('批量恢复 restored_count=0 → info 提示未恢复任何任务', async () => {
    const result = setup()
    batchRestoreTasks.mockResolvedValueOnce({ restoredCount: 0 })

    await act(async () => {
      await result.current.batchRestore.mutateAsync([11, 12])
    })

    expect(toast.info).toHaveBeenCalledWith('未恢复任何任务：所选任务可能已恢复或无权限')
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('批量彻底删除：所选 3 个但后端仅删除 2 个 → 提示实际 2 个', async () => {
    const result = setup()
    batchPurgeTasks.mockResolvedValueOnce({ purgedCount: 2 })

    await act(async () => {
      await result.current.batchPurge.mutateAsync([11, 12, 13])
    })

    expect(toast.success).toHaveBeenCalledWith('已批量彻底删除 2 个')
  })

  it('批量彻底删除 purged_count=0 → info 提示未彻底删除任何任务', async () => {
    const result = setup()
    batchPurgeTasks.mockResolvedValueOnce({ purgedCount: 0 })

    await act(async () => {
      await result.current.batchPurge.mutateAsync([11, 12])
    })

    expect(toast.info).toHaveBeenCalledWith('未彻底删除任何任务：所选任务可能已删除或无权限')
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('恢复/彻底删除计数缺失（null）→ 回退按所选任务数提示', async () => {
    const result = setup()
    batchRestoreTasks.mockResolvedValueOnce({ restoredCount: null })
    batchPurgeTasks.mockResolvedValueOnce({ purgedCount: null })

    await act(async () => {
      await result.current.batchRestore.mutateAsync([11, 12])
      await result.current.batchPurge.mutateAsync([11, 12])
    })

    expect(toast.success).toHaveBeenCalledWith('已批量恢复 2 个')
    expect(toast.success).toHaveBeenCalledWith('已批量彻底删除 2 个')
  })
})

describe('useTaskActions 批量删除 toast 按后端 deleted_count/skipped_count 展示', () => {
  it('所选 3 个但后端删除 2 个、跳过 1 个 → 提示实际 2 个并补充跳过数', async () => {
    const result = setup()
    batchDeleteTasks.mockResolvedValueOnce({ deletedCount: 2, skippedCount: 1 })

    await act(async () => {
      await result.current.batchRemove.mutateAsync([11, 12, 13])
    })

    expect(toast.success).toHaveBeenCalledWith('已批量移入回收站 2 个（跳过 1 个）')
    expect(toast.success).not.toHaveBeenCalledWith('已批量移入回收站 3 个')
    expect(toast.info).not.toHaveBeenCalled()
  })

  it('deleted_count>0 且 skipped_count=0 → 只提示实际删除数', async () => {
    const result = setup()
    batchDeleteTasks.mockResolvedValueOnce({ deletedCount: 1, skippedCount: 0 })

    await act(async () => {
      await result.current.batchRemove.mutateAsync([11, 12])
    })

    expect(toast.success).toHaveBeenCalledWith('已批量移入回收站 1 个')
  })

  it('deleted_count=0 且 skipped_count=2 → info 提示未删除任何任务并说明跳过数', async () => {
    const result = setup()
    batchDeleteTasks.mockResolvedValueOnce({ deletedCount: 0, skippedCount: 2 })

    await act(async () => {
      await result.current.batchRemove.mutateAsync([11, 12])
    })

    expect(toast.info).toHaveBeenCalledWith(
      '未删除任何任务：2 个任务已跳过（可能不存在、已删除或无权限）'
    )
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('deleted_count=0 且 skipped_count=0 → info 提示未删除任何任务', async () => {
    const result = setup()
    batchDeleteTasks.mockResolvedValueOnce({ deletedCount: 0, skippedCount: 0 })

    await act(async () => {
      await result.current.batchRemove.mutateAsync([11])
    })

    expect(toast.info).toHaveBeenCalledWith(
      '未删除任何任务：所选任务可能不存在、已删除或无权限'
    )
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('响应缺 deleted_count（null）→ 回退按所选任务数提示', async () => {
    const result = setup()
    batchDeleteTasks.mockResolvedValueOnce({
      deletedCount: null,
      skippedCount: null,
    })

    await act(async () => {
      await result.current.batchRemove.mutateAsync([11, 12])
    })

    expect(toast.success).toHaveBeenCalledWith('已批量移入回收站 2 个')
  })
})
