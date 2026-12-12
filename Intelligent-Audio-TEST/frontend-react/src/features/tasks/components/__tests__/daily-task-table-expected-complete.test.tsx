/**
 * 任务列表「预计完成」列回归：后端 expected_* 口径变化后，列必须真实展示
 * 预计完成时刻 + 预计总时长；删除行不展示预估（与回收站轻量口径一致）。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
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

// 灵犀分析弹窗依赖桩（本文件只校验「任务名旁按钮能打开弹窗」）
vi.mock('@/application/analysis/use-analysis', () => ({
  useTaskAnalysis: () => ({ data: [], isLoading: false }),
  useRetryAnalysis: () => ({ mutate: vi.fn() }),
  useRunAnalysis: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock('@/application/analysis/use-analysis-follow-up', () => ({
  useAnalysisFollowUp: () => vi.fn(),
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
    tags: [],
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

function renderTable(tasks: TaskListItem[]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return render(
    <QueryClientProvider client={client}>
      <DailyTaskTable
        tasks={tasks}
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
}

describe('DailyTaskTable 预计完成列', () => {
  it('展示后端返回的预计完成时刻与预计总时长', () => {
    renderTable([makeTask()])

    expect(screen.getByRole('columnheader', { name: '预计完成' })).toBeTruthy()
    expect(screen.getByText('2026-12-11 18:05')).toBeTruthy()
    expect(screen.getByText('预计总时长 5分钟')).toBeTruthy()
  })

  it('后端未给预估时展示占位符', () => {
    renderTable([
      makeTask({
        status: 'pending',
        executionStatus: 'pending',
        startedAt: null,
        expectedTotalTime: null,
        expectedCompleteTime: null,
      }),
    ])

    expect(screen.getByText('预计总时长 —')).toBeTruthy()
  })

  it('回收站行不展示预估，统一显示占位符', () => {
    renderTable([makeTask({ deleted: true })])

    expect(screen.queryByText('预计总时长 5分钟')).toBeNull()
  })

  it('任务名旁「灵犀分析」按钮点击打开灵犀分析弹窗', () => {
    renderTable([makeTask()])

    fireEvent.click(screen.getByRole('button', { name: '灵犀分析：冒烟任务' }))

    expect(screen.getByRole('dialog')).toBeInTheDocument()
    expect(screen.getByText('该任务暂无灵犀分析记录')).toBeInTheDocument()
  })
})
