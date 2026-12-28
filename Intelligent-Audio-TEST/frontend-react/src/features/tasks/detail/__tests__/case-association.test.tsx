/**
 * 关联资源区文案接线测试（INT-1241 移除任务类型概念）：
 * 资源区页签标题统一中性「关联资源」，不再按 deviceTypes/资源计数派生「关联API/关联设备」——
 * 任意 deviceTypes（含 websocket_api-only、空 deviceTypes 兜底）均不再出现按类型定文案。
 * 断言目标是被测组件自身 resourceLabel 的接线；base-ui 原语仅透传，
 * 使 worker 启动不受重依赖图拖累（本机多 agent 并行负载高）。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ButtonHTMLAttributes, ReactNode } from 'react'

import type { TaskCaseBrief, TaskDetailData } from '@/domain/models/task'
import { CaseAssociation } from '../case-association'

// 权限桩：全部放行
vi.mock('@/application/hooks/use-permissions', () => ({
  usePermissions: () => ({ hasPermission: () => true, hasAnyPermission: () => true }),
}))

// INT-1626：复核范围/历史 hook 桩（本测试不校验网络，只断言徽章口径）
const reviewRecordScopeMock = vi.hoisted(() => vi.fn())
const scopedReviewHistoryMock = vi.hoisted(() => vi.fn())

vi.mock('@/application/tasks/useReview', () => ({
  useReviewRecordScope: reviewRecordScopeMock,
  useScopedReviewHistory: scopedReviewHistoryMock,
}))

// AI 分析状态 hook 桩：默认无记录（用例行不显示徽章）
const taskAnalysisMock = vi.hoisted(() => vi.fn())
vi.mock('@/application/analysis/use-analysis', () => ({
  useTaskAnalysis: taskAnalysisMock,
  useRetryAnalysis: () => ({ mutate: vi.fn() }),
  useRunAnalysis: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
// 灵犀分析「追问」编排桩（弹窗内按钮点击不校验导航）
vi.mock('@/application/analysis/use-analysis-follow-up', () => ({
  useAnalysisFollowUp: () => vi.fn(),
}))

// 复核弹窗/浮条桩：本测试聚焦资源区标签文案，不涉及复核交互
vi.mock('@/features/tasks/components/manual-review-batch-bar', () => ({
  ManualReviewBatchBar: () => null,
}))
vi.mock('@/features/tasks/components/manual-review-dialog', () => ({
  ManualReviewDialog: () => null,
}))
vi.mock('@/features/ai-review/ai-review-session-dialog', () => ({
  AiReviewSessionDialog: () => null,
}))
vi.mock('@/features/ai-review/quick-ai-review-dialog', () => ({
  QuickAiReviewDialog: () => null,
}))
vi.mock('@/features/tasks/components/review-history-drawer', () => ({
  ReviewHistoryDrawer: () => null,
  buildCaseNameMap: (cases: Array<{ caseId: string; name: string }>) =>
    new Map(cases.map((c) => [c.caseId, c.name])),
}))
vi.mock('@/infrastructure/api/reviewApi', () => ({
  fetchCaseResults: vi.fn(),
}))

// 下载日志两段流程的文件列表接口桩
const fetchTaskCaseLogFilesMock = vi.hoisted(() => vi.fn())
const downloadTaskCaseLogsMock = vi.hoisted(() => vi.fn())
vi.mock('@/infrastructure/api/test-execution-api', () => ({
  fetchTaskCaseLogFiles: fetchTaskCaseLogFilesMock,
  downloadTaskCaseLogs: downloadTaskCaseLogsMock,
}))

// 非断言目标的重量级组件桩：本测试只断言资源区文案，不与用例卡/徽章交互
vi.mock('@/features/testcases/components/case-card', () => ({
  CaseCard: () => null,
}))
vi.mock('@/features/dashboard/components/ui/status-badge', () => ({
  StatusBadge: () => null,
}))
vi.mock('@/features/tasks/components/ui/progress', () => ({
  Progress: () => null,
}))
vi.mock('@/features/tasks/components/review-badge', () => ({
  ReviewBadge: () => null,
}))

// base-ui 原语透传桩（text 可查询，role 语义不在断言目标内）：
// Card/Tabs/Select/Collapsible/Badge/Button 仅渲染 children，缩短 worker 启动依赖图
vi.mock('@/components/ui/card', () => ({
  Card: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  CardContent: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  CardHeader: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  CardTitle: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
}))
vi.mock('@/components/ui/tabs', () => ({
  Tabs: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  TabsList: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  TabsTrigger: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
}))
vi.mock('@/components/ui/select', () => ({
  Select: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  SelectContent: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  SelectItem: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  SelectTrigger: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  SelectValue: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
}))
vi.mock('@/components/ui/collapsible', () => ({
  Collapsible: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  CollapsibleContent: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  CollapsibleTrigger: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
}))
vi.mock('@/components/ui/badge', () => ({
  Badge: ({ children }: { children?: ReactNode }) => <span>{children}</span>,
}))
// 轻量 Button 桩（避开 base-ui 重依赖）；必须透传 aria-label/onClick 等真实属性，
// 否则「灵犀分析」按钮的可访问名与点击回调会丢失。
vi.mock('@/components/ui/button', () => ({
  Button: ({
    children,
    variant: _variant,
    size: _size,
    ...rest
  }: ButtonHTMLAttributes<HTMLButtonElement> & {
    children?: ReactNode
    variant?: string
    size?: string
  }) => <button {...rest}>{children}</button>,
}))

/** 最小任务详情（资源区断言只关心 deviceTypes/deviceCount/apiCount，其余补全类型） */
function makeDetail(overrides: Partial<TaskDetailData> = {}): TaskDetailData {
  return {
    id: 419,
    name: '小艺拒识E2E测试任务',
    description: null,
    status: 'completed',
    executionStatus: 'completed',
    evaluationStatus: 'completed',
    deviceTypes: [],
    config: {},
    targetModes: [],
    algorithmType: null,
    algorithmParams: null,
    startedAt: null,
    completedAt: null,
    expectedTotalTime: null,
    expectedCompleteTime: null,
    usedTime: null,
    totalCases: 0,
    caseCount: 0,
    deviceCount: null,
    completedCases: 0,
    failedCases: 0,
    tags: [],
    cases: [],
    devices: [],
    apis: [],
    createdAt: null,
    updatedAt: null,
    createdByUserId: null,
    apiCount: null,
    concurrency: null,
    reviewCount: 0,
    ...overrides,
  }
}

/** 最小用例行（AI 分析状态徽标断言用） */
function caseBrief(caseId: string, name: string): TaskCaseBrief {
  return {
    caseId,
    name,
    status: 'completed',
    executionStatus: 'completed',
    evaluationStatus: 'completed',
    startedAt: null,
    completedAt: null,
    duration: 1000,
    roundsCount: 1,
    errorMessage: null,
    groupName: null,
    tags: [],
    evaluationDimensions: [],
    reviewed: false,
  }
}

/** 渲染被测组件（useTaskActions/复核 hook 依赖 QueryClient，测试内提供隔离客户端） */
function renderDetail(detail: TaskDetailData) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return render(
    <QueryClientProvider client={client}>
      <CaseAssociation detail={detail} />
    </QueryClientProvider>
  )
}

describe('CaseAssociation 资源区文案（INT-1241 移除任务类型概念）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // 默认非容器：范围=页面任务，历史空
    reviewRecordScopeMock.mockReturnValue({
      scope: { taskIds: [419], resultIds: null },
      isContainer: false,
      isLoading: false,
      isError: false,
    })
    scopedReviewHistoryMock.mockReturnValue({
      data: [],
      scope: { taskIds: [419], resultIds: null },
      reviewedResultCount: 0,
      isLoading: false,
      isError: false,
    })
    taskAnalysisMock.mockReturnValue({ data: [], isLoading: false })
  })

  it('任意 deviceTypes 均显示中性页签「关联资源」', () => {
    renderDetail(makeDetail({ deviceTypes: ['websocket_api'] }))
    expect(screen.getByText('关联资源')).toBeInTheDocument()
    expect(screen.queryByText('关联API')).not.toBeInTheDocument()
    expect(screen.queryByText('关联设备')).not.toBeInTheDocument()
  })

  it('空 deviceTypes + deviceCount>0（旧 e2e 任务）同样只显示「关联资源」', () => {
    renderDetail(makeDetail({ deviceTypes: [], deviceCount: 1, apiCount: 0 }))
    expect(screen.getByText('关联资源')).toBeInTheDocument()
    expect(screen.queryByText('关联API')).not.toBeInTheDocument()
    expect(screen.queryByText('关联设备')).not.toBeInTheDocument()
  })

  it('空 deviceTypes + apiCount>0（旧 API 任务）同样只显示「关联资源」', () => {
    renderDetail(makeDetail({ deviceTypes: [], deviceCount: 0, apiCount: 2 }))
    expect(screen.getByText('关联资源')).toBeInTheDocument()
    expect(screen.queryByText('关联API')).not.toBeInTheDocument()
    expect(screen.queryByText('关联设备')).not.toBeInTheDocument()
  })

  it('physical 任务同样只显示「关联资源」', () => {
    renderDetail(
      makeDetail({ deviceTypes: ['physical'], deviceCount: 1, apiCount: 0 })
    )
    expect(screen.getByText('关联资源')).toBeInTheDocument()
    expect(screen.queryByText('关联API')).not.toBeInTheDocument()
    expect(screen.queryByText('关联设备')).not.toBeInTheDocument()
  })

  /**
   * INT-1626：挑选合并容器详情 reviewCount 恒 0（容器不拥有 test_results），
   * 复核计数须按来源任务聚合后的条数展示，否则「已复核 n 条 / 查看复核历史」入口不出现。
   */
  it('容器任务：复核计数取来源任务聚合结果（reviewCount=0 也显示徽章与历史入口）', () => {
    reviewRecordScopeMock.mockReturnValue({
      scope: { taskIds: [419], resultIds: [5715] },
      isContainer: true,
      isLoading: false,
      isError: false,
    })
    scopedReviewHistoryMock.mockReturnValue({
      data: [],
      scope: { taskIds: [419], resultIds: [5715] },
      reviewedResultCount: 1,
      isLoading: false,
      isError: false,
    })
    renderDetail(makeDetail({ id: 556, reviewCount: 0 }))
    expect(screen.getByText('已复核 1 条')).toBeInTheDocument()
    expect(screen.getByText('查看复核历史')).toBeInTheDocument()
  })

  it('非容器任务：复核计数沿用后端 reviewCount', () => {
    renderDetail(makeDetail({ reviewCount: 3 }))
    expect(screen.getByText('已复核 3 条')).toBeInTheDocument()
  })
})

describe('CaseAssociation 用例行 AI 分析状态', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    reviewRecordScopeMock.mockReturnValue({
      scope: { taskIds: [419], resultIds: null },
      isContainer: false,
      isLoading: false,
      isError: false,
    })
    scopedReviewHistoryMock.mockReturnValue({
      data: [],
      scope: { taskIds: [419], resultIds: null },
      reviewedResultCount: 0,
      isLoading: false,
      isError: false,
    })
  })

  it('按用例聚合状态并直接体现在按钮文案：分析中 / 重新分析 / 已分析', () => {
    taskAnalysisMock.mockReturnValue({
      data: [
        { id: 1, testCaseId: 'c1', status: 'running', scope: 'case_execution' },
        { id: 2, testCaseId: 'c2', status: 'failed', scope: 'case_execution' },
        { id: 3, testCaseId: 'c3', status: 'completed', scope: 'case_execution' },
      ],
      isLoading: false,
    })
    renderDetail(
      makeDetail({
        cases: [
          caseBrief('c1', '用例一'),
          caseBrief('c2', '用例二'),
          caseBrief('c3', '用例三'),
        ],
      })
    )
    expect(screen.getByRole('button', { name: '灵犀分析：用例一' })).toHaveTextContent(
      /^分析中$/
    )
    expect(screen.getByRole('button', { name: '灵犀分析：用例二' })).toHaveTextContent(
      /^重新分析$/
    )
    expect(screen.getByRole('button', { name: '灵犀分析：用例三' })).toHaveTextContent(
      /^已分析$/
    )
    // 状态不再另起徽标（同一行只留一个控件）
    expect(screen.queryByText('灵犀已分析')).not.toBeInTheDocument()
  })

  it('无分析记录的用例按钮保持入口文案「灵犀分析」', () => {
    taskAnalysisMock.mockReturnValue({ data: [], isLoading: false })
    renderDetail(makeDetail({ cases: [caseBrief('c1', '用例一')] }))
    expect(screen.getByRole('button', { name: '灵犀分析：用例一' })).toHaveTextContent(
      /^灵犀分析$/
    )
  })

  it('点击行内灵犀分析按钮打开该用例分析弹窗（执行/评估默认全勾）', () => {
    taskAnalysisMock.mockReturnValue({
      data: [
        { id: 1, testCaseId: 'c1', status: 'completed', scope: 'case_execution' },
      ],
      isLoading: false,
    })
    renderDetail(makeDetail({ cases: [caseBrief('c1', '用例一')] }))

    fireEvent.click(screen.getByRole('button', { name: '灵犀分析：用例一' }))

    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText('灵犀执行分析')).toBeInTheDocument()
    expect(within(dialog).getByRole('checkbox', { name: '执行分析' })).toBeChecked()
    expect(within(dialog).getByRole('checkbox', { name: '评估分析' })).toBeChecked()
  })
})

describe('CaseAssociation 用例行下载日志', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    reviewRecordScopeMock.mockReturnValue({
      scope: { taskIds: [419], resultIds: null },
      isContainer: false,
      isLoading: false,
      isError: false,
    })
    scopedReviewHistoryMock.mockReturnValue({
      data: [],
      scope: { taskIds: [419], resultIds: null },
      reviewedResultCount: 0,
      isLoading: false,
      isError: false,
    })
    taskAnalysisMock.mockReturnValue({ data: [], isLoading: false })
    fetchTaskCaseLogFilesMock.mockResolvedValue([
      { name: 'run.log', size: 12 },
    ])
  })

  it('点击用例行「下载日志」按钮 → 打开文件选择弹窗并拉取该任务用例日志列表', async () => {
    renderDetail(makeDetail({ id: 419, cases: [caseBrief('c1', '用例一')] }))

    fireEvent.click(screen.getByRole('button', { name: '下载日志' }))

    expect(await screen.findByText('下载日志 — 用例一')).toBeInTheDocument()
    expect(fetchTaskCaseLogFilesMock).toHaveBeenCalledWith(419, 'c1')
    expect(await screen.findByText('run.log')).toBeInTheDocument()
  })
})
