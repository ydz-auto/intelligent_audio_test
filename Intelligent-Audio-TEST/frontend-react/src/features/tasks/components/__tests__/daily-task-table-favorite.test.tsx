/**
 * 任务列表收藏全局可见：展示所有收藏人（不再只显示当前用户的星标）。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { TaskListItem } from '@/domain/models/task'
import { DailyTaskTable } from '../daily-task-table'

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
}))
vi.mock('@/application/hooks/use-permissions', () => ({
  usePermissions: () => ({ hasPermission: () => true }),
}))
vi.mock('../task-row-actions', () => ({
  TaskRowActions: () => <div data-testid='row-actions' />,
}))
vi.mock('../task-bulk-actions', () => ({
  TaskBulkActions: () => <div data-testid='bulk-actions' />,
}))
vi.mock('@/application/users/use-user-display-name', () => ({
  useUserDisplayName: (id: number | null | undefined) => (id == null ? null : `用户${id}`),
}))

function makeTask(overrides: Partial<TaskListItem> = {}): TaskListItem {
  return {
    id: 1,
    name: '收藏任务',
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
    createdAt: '2026-12-11T10:00:00',
    updatedAt: '2026-12-11T10:01:00',
    isFavorite: true,
    favoriteUserIds: [7, 8, 9],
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
    ...overrides,
  }
}

describe('DailyTaskTable 收藏人展示', () => {
  it('显示收藏人姓名及超出数量', () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
    render(
      <QueryClientProvider client={client}>
        <DailyTaskTable
          tasks={[makeTask()]}
          loading={false}
          trash={false}
          onQuickView={vi.fn()}
          onPublish={vi.fn()}
          onBatchPublish={vi.fn()}
          onReexecute={vi.fn()}
          onExport={vi.fn()}
          selected={new Set<number>()}
          onSelectionChange={vi.fn()}
          onCreate={vi.fn()}
        />
      </QueryClientProvider>
    )
    expect(screen.getByText(/收藏：/)).toBeInTheDocument()
    expect(screen.getByText('用户7')).toBeInTheDocument()
    expect(screen.getByText('用户8')).toBeInTheDocument()
    expect(screen.getByText(/\+1/)).toBeInTheDocument()
  })
})
