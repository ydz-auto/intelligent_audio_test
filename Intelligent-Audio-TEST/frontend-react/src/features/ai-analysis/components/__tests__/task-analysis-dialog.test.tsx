/**
 * 任务列表「灵犀分析」弹窗测试：按作用域分组展示结论、
 * 无记录时给空态与开启提示（行菜单入口的可见行为）。
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { AnalysisRecord } from '@/domain/models/aiAnalysis'

const runMock = vi.hoisted(() => vi.fn(() => Promise.resolve()))
const runState = vi.hoisted(() => ({ pending: false }))
const analysisMock = vi.hoisted(() => ({
  useTaskAnalysis: vi.fn(),
  useRetryAnalysis: vi.fn(() => ({ mutate: vi.fn() })),
}))

vi.mock('@/application/analysis/use-analysis', () => ({
  ...analysisMock,
  useRunAnalysis: () => ({ mutateAsync: runMock, isPending: runState.pending }),
}))
vi.mock('@/application/analysis/use-analysis-follow-up', () => ({
  useAnalysisFollowUp: () => vi.fn(),
}))

import { TaskAnalysisDialog } from '../task-analysis-dialog'

function record(overrides: Partial<AnalysisRecord>): AnalysisRecord {
  return {
    id: 1,
    scope: 'task',
    status: 'completed',
    taskId: 526,
    testCaseId: '',
    severity: 'warning',
    conclusion: '任务整体不可验收',
    ...overrides,
  }
}

function renderDialog(records: AnalysisRecord[], isLoading = false) {
  analysisMock.useTaskAnalysis.mockReturnValue({ data: records, isLoading })
  return render(
    <TaskAnalysisDialog open onOpenChange={() => {}} taskId={526} taskName='测试任务' />
  )
}

describe('TaskAnalysisDialog 灵犀分析弹窗', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    runState.pending = false
  })

  it('按作用域展示任务总结与用例分析结论，分析项默认全勾', () => {
    renderDialog([
      record({ id: 3, scope: 'task', conclusion: '任务整体不可验收' }),
      record({
        id: 2,
        scope: 'case_execution',
        testCaseId: 'case-1',
        conclusion: '音频资源缺失导致失败',
      }),
    ])

    expect(screen.getByRole('checkbox', { name: '任务总结' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '执行分析' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '评估分析' })).toBeChecked()
    expect(screen.getByText('灵犀任务总结')).toBeInTheDocument()
    expect(screen.getByText('任务整体不可验收')).toBeInTheDocument()
    expect(screen.getByText('灵犀执行分析')).toBeInTheDocument()
    expect(screen.getByText('音频资源缺失导致失败')).toBeInTheDocument()
  })

  it('取消勾选「执行分析」隐藏执行分组，其余分组保留', () => {
    renderDialog([
      record({ id: 3, scope: 'task', conclusion: '任务整体不可验收' }),
      record({ id: 2, scope: 'case_execution', conclusion: '音频资源缺失导致失败' }),
    ])

    fireEvent.click(screen.getByRole('checkbox', { name: '执行分析' }))

    expect(screen.queryByText('灵犀执行分析')).toBeNull()
    expect(screen.getByText('灵犀任务总结')).toBeInTheDocument()
  })

  it('无分析记录时展示空态与开启指引', () => {
    renderDialog([])

    expect(screen.getByText('该任务暂无灵犀分析记录')).toBeInTheDocument()
    expect(
      screen.getByText(/开启任务时勾选「启用灵犀分析」/)
    ).toBeInTheDocument()
  })

  it('空态点「立即灵犀分析」触发任务总结分析', () => {
    renderDialog([])

    fireEvent.click(screen.getByRole('button', { name: /立即灵犀分析/ }))

    expect(runMock).toHaveBeenCalledWith({ scope: 'task' })
  })

  it('手动触发进行中显示「灵犀分析中」并暂时隐藏空态', () => {
    runState.pending = true
    renderDialog([])

    expect(screen.getByText(/灵犀分析中…/)).toBeInTheDocument()
    expect(screen.queryByText('该任务暂无灵犀分析记录')).toBeNull()
  })
})
