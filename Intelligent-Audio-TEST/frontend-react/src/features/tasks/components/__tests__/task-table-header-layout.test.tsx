/**
 * 任务列表表头布局回归（约 1000px / 1280px 宽）：
 * 列头文字保持单行，不得在窄列中竖排折行（如「标签」「创建人」）。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { PublishedTaskItem, TaskListItem } from '@/domain/models/task'
import { DailyTaskTable } from '../daily-task-table'
import { PublishedTaskTable } from '../published-task-table'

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

vi.mock('@/application/analysis/use-analysis', () => ({
  useTaskAnalysis: () => ({ data: [], isLoading: false }),
  useRetryAnalysis: () => ({ mutate: vi.fn() }),
  useRunAnalysis: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock('@/application/analysis/use-analysis-follow-up', () => ({
  useAnalysisFollowUp: () => vi.fn(),
}))

vi.mock('@/infrastructure/api/tasks-list-api', () => ({
  fetchPublishedTaskDetail: vi.fn(),
}))

vi.mock('@/infrastructure/api/tasks-published-actions-api', () => ({
  archivePublishedTask: vi.fn(),
  createPublishedTaskVersion: vi.fn(),
  executePublishedTask: vi.fn(),
  renamePublishedTask: vi.fn(),
}))

function makeTask(overrides: Partial<TaskListItem> = {}): TaskListItem {
  return {
    id: 526,
    name: '冒烟任务',
    description: null,
    status: 'running',
    executionStatus: 'running',
    evaluationStatus: 'pending',
    deviceTypes: ['physical'],
    config: {},
    algorithmType: null,
    algorithmParams: null,
    startedAt: '2026-12-11T10:00:00',
    completedAt: null,
    expectedTotalTime: '5分钟',
    expectedCompleteTime: '2026-12-11 18:05:00',
    totalCases: 2,
    caseCount: 2,
    deviceCount: 1,
    completedCases: 1,
    failedCases: 0,
    executionFailedCases: 0,
    evaluationFailedCases: 0,
    runningCases: 1,
    evaluatingCases: 0,
    queuedCases: 0,
    apiCount: 0,
    tags: ['远场'],
    createdAt: '2026-12-11T10:00:00',
    updatedAt: '2026-12-11T10:01:00',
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
    ...overrides,
  }
}

function makePublishedTask(
  overrides: Partial<PublishedTaskItem> = {}
): PublishedTaskItem {
  return {
    id: 3,
    sourceTaskId: 419,
    name: '正式任务',
    description: null,
    type: 'e2e',
    algorithmType: null,
    status: 'published',
    benchmark: false,
    version: 1,
    isCurrent: true,
    versionCount: 1,
    publishedBy: 'dev_user',
    publishedAt: '2026-11-20T10:20:46',
    archivedAt: null,
    createdAt: '2026-11-20T10:20:46',
    ...overrides,
  }
}

function makeClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
}

describe('任务列表表头布局回归', () => {
  it('日常任务列表所有列头文字单行不折行', () => {
    render(
      <QueryClientProvider client={makeClient()}>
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
    const headers = screen.getAllByRole('columnheader')
    expect(headers.length).toBeGreaterThan(0)
    for (const header of headers) {
      if (!header.textContent?.trim()) continue
      expect(header.className).toContain('whitespace-nowrap')
    }
    expect(screen.getByRole('columnheader', { name: '标签' })).toBeInTheDocument()
  })

  it('已发布任务列表所有列头文字单行不折行', () => {
    render(
      <QueryClientProvider client={makeClient()}>
        <PublishedTaskTable tasks={[makePublishedTask()]} loading={false} />
      </QueryClientProvider>
    )
    const headers = screen.getAllByRole('columnheader')
    expect(headers.length).toBeGreaterThan(0)
    for (const header of headers) {
      if (!header.textContent?.trim()) continue
      expect(header.className).toContain('whitespace-nowrap')
    }
  })
})
