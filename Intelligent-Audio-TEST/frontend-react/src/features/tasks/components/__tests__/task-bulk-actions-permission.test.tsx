/**
 * 任务批量浮条「管理标签」权限口径（评审 P2#3）：
 * 与批量删除一致，以 task:batch 控制显隐；仅有 task:update 不显示。
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { TaskListItem } from '@/domain/models/task'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { TaskBulkActions } from '@/features/tasks/components/task-bulk-actions'

vi.mock('@/application/tasks/use-task-actions', () => ({
  useTaskActions: () => ({
    batchRemove: { mutateAsync: vi.fn(), isPending: false },
    batchRestore: { mutateAsync: vi.fn(), isPending: false },
    batchPurge: { mutateAsync: vi.fn(), isPending: false },
  }),
}))

function makeTask(id: number): TaskListItem {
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
    totalCases: 1,
    caseCount: 1,
    deviceCount: 0,
    completedCases: 1,
    failedCases: 0,
    apiCount: 0,
    tags: [],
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

function renderBar(permissions: string[], onManageTags = vi.fn()) {
  useAuthStore.setState({
    user: {
      id: '7',
      username: 'u7',
      displayName: '用户7',
      roleName: 'tester',
      permissions,
    },
  })
  render(
    <TaskBulkActions
      tasks={[makeTask(11)]}
      selected={new Set([11])}
      onClear={vi.fn()}
      trash={false}
      onManageTags={onManageTags}
      onExport={vi.fn()}
    />
  )
  return { onManageTags }
}

describe('TaskBulkActions 管理标签权限口径', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('仅有 task:update 时不显示「管理标签」', () => {
    renderBar(['task:update', 'task:export'])
    expect(screen.queryByRole('button', { name: '管理标签' })).not.toBeInTheDocument()
  })

  it('持 task:batch 时显示「管理标签」并回传所选任务', () => {
    const { onManageTags } = renderBar(['task:batch', 'task:export'])
    const button = screen.getByRole('button', { name: '管理标签' })
    fireEvent.click(button)
    expect(onManageTags).toHaveBeenCalledWith([expect.objectContaining({ id: 11 })])
  })
})
