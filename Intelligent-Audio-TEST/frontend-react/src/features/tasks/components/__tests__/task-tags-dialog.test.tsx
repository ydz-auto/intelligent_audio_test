/**
 * 任务标签弹窗：单任务覆盖保存标签、多任务批量添加标签。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { TaskListItem } from '@/domain/models/task'
import { TaskTagsDialog } from '../task-tags-dialog'
import { updateTask, batchTagTasks } from '@/infrastructure/api/tasks-actions-api'

vi.mock('@/infrastructure/api/tasks-actions-api', () => ({
  updateTask: vi.fn(),
  batchTagTasks: vi.fn(),
  deleteTask: vi.fn(),
  batchDeleteTasks: vi.fn(),
  batchPurgeTasks: vi.fn(),
  batchRestoreTasks: vi.fn(),
  favoriteTask: vi.fn(),
  purgeTask: vi.fn(),
  removeTaskCase: vi.fn(),
  restoreTask: vi.fn(),
  unfavoriteTask: vi.fn(),
}))
vi.mock('@/infrastructure/api/tasks-control-api', () => ({
  controlTask: vi.fn(),
  stopTask: vi.fn(),
}))
vi.mock('@/infrastructure/api/tags-api', () => ({
  fetchTagsByCategory: vi.fn().mockResolvedValue([]),
}))

function makeTask(id: number, tags: string[] = []): TaskListItem {
  return {
    id,
    name: `任务${id}`,
    description: null,
    status: 'completed',
    executionStatus: 'completed',
    evaluationStatus: 'completed',
    deviceTypes: [],
    config: {},
    algorithmType: null,
    algorithmParams: null,
    startedAt: null,
    completedAt: null,
    totalCases: 0,
    caseCount: 0,
    deviceCount: 0,
    completedCases: 0,
    failedCases: 0,
    apiCount: 0,
    tags,
    createdAt: null,
    updatedAt: null,
    isFavorite: false,
    isCherryPick: false,
    mergeType: null,
    sourceTaskCount: null,
    sourceResultCount: null,
    deleted: false,
    deletedAt: null,
    deletedByUserId: null,
    reports: null,
    devices: [],
    apis: [],
    sourceTasks: [],
  }
}

function renderDialog(tasks: TaskListItem[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  return render(
    <QueryClientProvider client={client}>
      <TaskTagsDialog open tasks={tasks} onOpenChange={vi.fn()} />
    </QueryClientProvider>
  )
}

describe('TaskTagsDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(updateTask).mockResolvedValue(undefined)
    vi.mocked(batchTagTasks).mockResolvedValue({ updatedCount: 2 })
  })

  it('单任务保留原标签并追加新标签后覆盖保存', async () => {
    renderDialog([makeTask(11, ['旧标签'])])
    fireEvent.change(screen.getByLabelText('新增标签'), { target: { value: '新标签' } })
    fireEvent.keyDown(screen.getByLabelText('新增标签'), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: '确定' }))
    await waitFor(() => {
      expect(updateTask).toHaveBeenCalledWith(11, { tags: ['旧标签', '新标签'] })
    })
  })

  it('多任务按添加模式批量提交', async () => {
    renderDialog([makeTask(11), makeTask(12)])
    fireEvent.change(screen.getByLabelText('新增标签'), { target: { value: '夜间' } })
    fireEvent.keyDown(screen.getByLabelText('新增标签'), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: '确定' }))
    await waitFor(() => {
      expect(batchTagTasks).toHaveBeenCalledWith('add_tags', [11, 12], ['夜间'])
    })
  })

  it('多任务移除模式按移除提交', async () => {
    renderDialog([makeTask(11), makeTask(12)])
    fireEvent.click(screen.getByRole('radio', { name: '移除标签' }))
    fireEvent.change(screen.getByLabelText('新增标签'), { target: { value: '夜间' } })
    fireEvent.keyDown(screen.getByLabelText('新增标签'), { key: 'Enter' })
    fireEvent.click(screen.getByRole('button', { name: '确定' }))
    await waitFor(() => {
      expect(batchTagTasks).toHaveBeenCalledWith('remove_tags', [11, 12], ['夜间'])
    })
  })
})
