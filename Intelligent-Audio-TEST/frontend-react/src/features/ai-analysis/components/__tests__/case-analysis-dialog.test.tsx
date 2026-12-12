/**
 * 用例灵犀分析弹窗测试：分析项默认全勾、取消勾选隐藏对应分组、无记录空态。
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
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

import { CaseAnalysisDialog } from '../case-analysis-dialog'

function record(overrides: Partial<AnalysisRecord>): AnalysisRecord {
  return {
    id: 1,
    scope: 'case_execution',
    status: 'completed',
    taskId: 525,
    testCaseId: 'case-1',
    conclusion: '执行分析结论',
    ...overrides,
  }
}

function renderDialog(records: AnalysisRecord[]) {
  analysisMock.useTaskAnalysis.mockReturnValue({ data: records, isLoading: false })
  return render(
    <CaseAnalysisDialog
      open
      onOpenChange={() => {}}
      taskId={525}
      caseId='case-1'
      caseName='用例一'
    />
  )
}

describe('CaseAnalysisDialog 用例灵犀分析', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    runState.pending = false
  })

  it('默认勾选执行/评估分析，两个分组都展示', () => {
    renderDialog([
      record({ id: 1, scope: 'case_execution', conclusion: '执行分析结论' }),
      record({ id: 2, scope: 'case_evaluation', conclusion: '评估分析结论' }),
    ])

    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByRole('checkbox', { name: '执行分析' })).toBeChecked()
    expect(within(dialog).getByRole('checkbox', { name: '评估分析' })).toBeChecked()
    expect(within(dialog).getByText('灵犀执行分析')).toBeInTheDocument()
    expect(within(dialog).getByText('灵犀评估分析')).toBeInTheDocument()
  })

  it('取消勾选「执行分析」只隐藏执行分组，评估分组保留', () => {
    renderDialog([
      record({ id: 1, scope: 'case_execution', conclusion: '执行分析结论' }),
      record({ id: 2, scope: 'case_evaluation', conclusion: '评估分析结论' }),
    ])

    const dialog = screen.getByRole('dialog')
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '执行分析' }))

    expect(within(dialog).queryByText('灵犀执行分析')).toBeNull()
    expect(within(dialog).getByText('灵犀评估分析')).toBeInTheDocument()
    expect(within(dialog).getByText('评估分析结论')).toBeInTheDocument()
  })

  it('无分析记录时展示空态与开启指引', () => {
    renderDialog([])

    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText('该用例暂无灵犀分析记录')).toBeInTheDocument()
  })

  it('空态点「立即灵犀分析」按勾选项触发执行/评估分析', async () => {
    renderDialog([])

    fireEvent.click(screen.getByRole('button', { name: /立即灵犀分析/ }))

    await waitFor(() => expect(runMock).toHaveBeenCalledTimes(2))
    expect(runMock).toHaveBeenCalledWith({ scope: 'case_execution', caseId: 'case-1' })
    expect(runMock).toHaveBeenCalledWith({ scope: 'case_evaluation', caseId: 'case-1' })
  })

  it('手动触发进行中显示「灵犀分析中」并暂时隐藏空态', () => {
    runState.pending = true
    renderDialog([])

    expect(screen.getByText(/灵犀分析中…/)).toBeInTheDocument()
    expect(screen.queryByText('该用例暂无灵犀分析记录')).toBeNull()
  })
})
