import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { AnalysisRecord } from '@/domain/models/aiAnalysis'

const useTaskAnalysis = vi.fn()
vi.mock('@/application/analysis/use-analysis', () => ({
  useTaskAnalysis: (...args: unknown[]) => useTaskAnalysis(...args),
}))

import { TaskAnalysisStatusBar } from '../task-analysis-status-bar'

function record(id: number, status: AnalysisRecord['status']): AnalysisRecord {
  return {
    id,
    scope: 'case_execution',
    status,
    taskId: 1,
    testCaseId: 'c1',
  }
}

describe('TaskAnalysisStatusBar', () => {
  beforeEach(() => useTaskAnalysis.mockReset())

  it('没有分析记录时不渲染', () => {
    useTaskAnalysis.mockReturnValue({ data: [], isLoading: false })
    const { container } = render(<TaskAnalysisStatusBar taskId={1} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('按状态汇总并提示完成后自动刷新', () => {
    useTaskAnalysis.mockReturnValue({
      data: [record(1, 'running'), record(2, 'pending'), record(3, 'completed')],
      isLoading: false,
    })
    render(<TaskAnalysisStatusBar taskId={1} />)
    expect(screen.getByText('AI 分析')).toBeInTheDocument()
    expect(screen.getByText('分析中 1')).toBeInTheDocument()
    expect(screen.getByText('排队中 1')).toBeInTheDocument()
    expect(screen.getByText('已完成 1')).toBeInTheDocument()
    expect(screen.getByText('完成后自动刷新')).toBeInTheDocument()
  })
})
