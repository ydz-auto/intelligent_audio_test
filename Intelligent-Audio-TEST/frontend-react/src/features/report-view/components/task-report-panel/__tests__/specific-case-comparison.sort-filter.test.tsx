/**
 * 具体用例对比排序 Select 溢出策略回归（15_报告域.md §3.3.7/§3.5.10）：
 * - 「按评估维度」排序的 资源 / 评估维度 触发器带 `w-full min-w-0`（溢出策略契约），
 *   长资源名/长维度名在网格列内截断，不横向溢出到相邻列（实测复现：长资源名顶到右侧
 *   评估维度字段）；
 * - 两个下拉弹层带最小宽度（资源 `min-w-64` / 评估维度 `min-w-72`），长名称不被裁切。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { ReportCaseItem, ReportDetailData } from '@/domain/models/report'
import { SpecificCaseComparison } from '@/features/report-view/components/task-report-panel/specific-case-comparison'

const { LONG_RESOURCE, CASES, REPORT, CASE_HOOK, PERMISSIONS, ALGO_LABELS } = vi.hoisted(() => {
  const LONG_RESOURCE = '14-pura90-豆包-拒识回复行为数量（超长资源名防溢出回归）'
  const CASES: ReportCaseItem[] = [
    {
      id: 'case-reject',
      name: '测试用例-单轮拒识',
      category: '拒识',
      tags: [],
      metrics: { 'device-a': { '拒识成功数量': 1, '回复时拒识恢复行为数量': 1 } },
      results: [{ resource: LONG_RESOURCE, status: 'completed' }],
      audios: [],
    },
  ]
  const REPORT: ReportDetailData = {
    id: 1,
    name: '报告',
    type: 'task',
    task_name: '任务',
    status: 'published',
    created_at: '2026-11-21 10:00:00',
    summary: {
      total_cases: 1,
      completed_cases: 1,
      failed_cases: 0,
      resources: [LONG_RESOURCE],
      resource_headers: [],
      raw_data: [],
      metric_data: [],
      tag_metric_data: [],
      case_categories: [],
      all_case_tags: [],
      all_tags: [],
      all_metrics: [
        { name: '拒识成功数量', dimension_type: 'main' },
        { name: '回复时拒识恢复行为数量', dimension_type: 'sub', parent_dimension_name: '拒识成功数量' },
      ],
      case_type_stats: [],
      device_stats: [],
      api_stats: [],
      devices: [],
      apis: [],
      cases: CASES,
    },
  }
  const noop = () => undefined
  const CASE_HOOK = {
    // 排序方式切到「按评估维度」→ 渲染 资源 / 评估维度 两个 Select
    filters: { sortBy: 'metric' } as Record<string, unknown>,
    setFilters: vi.fn(),
    applyFilters: noop,
    resetFilters: noop,
    items: CASES,
    isLoading: false,
    isFetching: false,
    isError: false,
    refetch: noop,
    total: CASES.length,
    pinnedIds: [],
    pinnedCases: [],
    togglePin: noop,
    expandedIds: [],
    toggleExpand: noop,
    clearExpanded: noop,
    downloadLogs: noop,
  }
  const PERMISSIONS = { hasPermission: () => false }
  const ALGO_LABELS: Record<string, string> = {}
  return { LONG_RESOURCE, CASES, REPORT, CASE_HOOK, PERMISSIONS, ALGO_LABELS }
})

vi.mock('@/application/report-view/use-report-cases', () => ({
  useReportCases: () => CASE_HOOK,
}))

vi.mock('@/application/hooks/use-permissions', () => ({
  usePermissions: () => PERMISSIONS,
}))

vi.mock('@/application/hooks/use-algorithm-options', () => ({
  useAlgorithmLabels: () => ALGO_LABELS,
}))

beforeEach(() => {
  CASE_HOOK.filters = { sortBy: 'metric' }
  CASE_HOOK.items = CASES
  CASE_HOOK.setFilters.mockClear()
})

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <SpecificCaseComparison report={REPORT} />
    </QueryClientProvider>
  )
}

describe('具体用例对比排序 Select 溢出策略（资源/评估维度）', () => {
  it('资源/评估维度触发器带 w-full min-w-0，长名不横向溢出', () => {
    renderPanel()
    // 排序卡四个 combobox：状态 / 排序方式 / 资源 / 评估维度
    const triggers = screen.getAllByRole('combobox')
    expect(triggers.length).toBe(4)
    const resourceTrigger = triggers[2]
    const metricTrigger = triggers[3]
    expect(resourceTrigger).toHaveClass('w-full', 'min-w-0')
    expect(metricTrigger).toHaveClass('w-full', 'min-w-0')
  })

  it('资源下拉弹层带最小宽度，长资源名不被裁切', async () => {
    const user = userEvent.setup()
    renderPanel()
    await user.click(screen.getAllByRole('combobox')[2])
    await screen.findByRole('option', { name: LONG_RESOURCE })
    expect(document.querySelector('[data-slot="select-content"]')).toHaveClass('min-w-64')
  })

  it('评估维度下拉弹层带最小宽度，长维度名不被裁切', async () => {
    const user = userEvent.setup()
    renderPanel()
    await user.click(screen.getAllByRole('combobox')[3])
    await screen.findByRole('option', { name: '回复时拒识恢复行为数量' })
    expect(document.querySelector('[data-slot="select-content"]')).toHaveClass('min-w-72')
  })

  it('排序方式/资源触发器回显中文选项名，不暴露原始 value（INT-2676）', () => {
    renderPanel()
    const triggers = screen.getAllByRole('combobox')
    // sortBy='metric' → 「按评估维度」；资源未筛选 → 「全部资源(平均)」
    expect(triggers[1]).toHaveTextContent('按评估维度')
    expect(triggers[2]).toHaveTextContent('全部资源(平均)')
  })

  it('选择按评估维度排序但未指定维度时，自动把默认维度写入筛选条件', async () => {
    renderPanel()
    await waitFor(() => expect(CASE_HOOK.setFilters).toHaveBeenCalled())
    const updater = CASE_HOOK.setFilters.mock.calls[0][0] as (
      prev: Record<string, unknown>
    ) => Record<string, unknown>
    expect(updater({ sortBy: 'metric' })).toMatchObject({
      sortBy: 'metric',
      sortMetric: '拒识成功数量',
    })
  })

  it('选择按评估维度排序且存在轮次时，自动把默认轮次（整体优先）写入筛选条件', async () => {
    CASE_HOOK.items = [
      {
        ...CASES[0],
        metrics: {
          'device-a': {
            '拒识成功数量@round:1': 1,
            '拒识成功数量@overall': 1,
          },
        },
      },
    ]
    renderPanel()
    await waitFor(() => expect(CASE_HOOK.setFilters).toHaveBeenCalled())
    const updater = CASE_HOOK.setFilters.mock.calls[0][0] as (
      prev: Record<string, unknown>
    ) => Record<string, unknown>
    expect(updater({ sortBy: 'metric' })).toMatchObject({
      sortBy: 'metric',
      sortMetric: '拒识成功数量',
      sortRound: 'overall',
    })
  })

  it('按评估维度排序时渲染轮次输入，选项含第 N 轮/最后一轮/整体并回显默认整体', async () => {
    const user = userEvent.setup()
    CASE_HOOK.items = [
      {
        ...CASES[0],
        metrics: {
          'device-a': {
            '拒识成功数量@round:1': 1,
            '拒识成功数量@round:2': 2,
            '拒识成功数量@overall': 1.5,
          },
        },
      },
    ]
    renderPanel()
    const triggers = screen.getAllByRole('combobox')
    expect(triggers.length).toBe(5)
    const roundInput = screen.getByRole('combobox', { name: '轮次' })
    expect(roundInput).toHaveValue('整体')
    await user.click(roundInput)
    expect(await screen.findByRole('option', { name: '第 1 轮' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: '第 2 轮' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: '最后一轮' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: '整体' })).toBeInTheDocument()
  })

  it('轮次支持手填：有效轮次生效，非法轮次报错且不应用', async () => {
    const user = userEvent.setup()
    CASE_HOOK.items = [
      {
        ...CASES[0],
        metrics: {
          'device-a': {
            '拒识成功数量@round:1': 1,
            '拒识成功数量@round:2': 2,
            '拒识成功数量@overall': 1.5,
          },
        },
      },
    ]
    renderPanel()
    const roundInput = screen.getByRole('combobox', { name: '轮次' })
    CASE_HOOK.setFilters.mockClear()

    await user.clear(roundInput)
    await user.type(roundInput, '第2轮')
    await waitFor(() =>
      expect(CASE_HOOK.setFilters).toHaveBeenCalledWith(
        expect.objectContaining({ sortRound: 'round:2' })
      )
    )

    CASE_HOOK.setFilters.mockClear()
    await user.clear(roundInput)
    await user.type(roundInput, '第9轮')
    await user.tab()
    expect(await screen.findByRole('alert')).toHaveTextContent('轮次无效')
    expect(CASE_HOOK.setFilters).not.toHaveBeenCalled()
  })

  it('按评估维度筛选后，维度选项仍保留报告全量维度而不被筛选结果收窄', async () => {
    const user = userEvent.setup()
    CASE_HOOK.filters = { metrics: ['回复时拒识恢复行为数量'] }
    CASE_HOOK.items = [
      { ...CASES[0], metrics: { 'device-a': { '回复时拒识恢复行为数量': 1 } } },
    ]
    renderPanel()
    await user.click(screen.getByRole('button', { name: /评估维度/ }))
    expect(await screen.findByText('拒识成功数量')).toBeInTheDocument()
    expect(screen.getByText('回复时拒识恢复行为数量')).toBeInTheDocument()
  })
})
