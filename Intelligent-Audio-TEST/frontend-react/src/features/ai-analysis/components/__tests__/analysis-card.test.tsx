import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { AnalysisRecord } from '@/domain/models/aiAnalysis'
import { formatDateTime } from '@/lib/date-time'

import { AnalysisCard } from '../analysis-card'

function longRecord(): AnalysisRecord {
  const conclusion = `${'长结论内容'.repeat(60)}结尾标记`
  return {
    id: 1,
    scope: 'case_execution',
    status: 'completed',
    taskId: 1,
    testCaseId: 'c1',
    severity: 'warning',
    conclusion,
    findings: {
      rootCauses: [
        { category: 'env', summary: '环境问题', evidence: ['e1'] },
        { category: 'algorithm', summary: '算法问题', evidence: ['e2'] },
        { category: 'case_config', summary: '配置问题', evidence: ['e3'] },
      ],
      suggestions: [{ action: '重跑', priority: 'P0' }],
    },
    skillName: 'case-execution-analysis',
    skillVersion: '1.0.0',
  }
}

describe('AnalysisCard', () => {
  it('长结论默认折叠，点击展开全文后可收起', () => {
    render(<AnalysisCard title='灵犀执行分析' records={[longRecord()]} />)

    expect(screen.getByText('级别：注意')).toBeInTheDocument()
    expect(screen.queryByText(/结尾标记/)).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: '展开全文' }))
    expect(screen.getByText(/结尾标记/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '收起' }))
    expect(screen.queryByText(/结尾标记/)).toBeNull()
  })

  it('条目超过折叠上限时提示剩余数量', () => {
    render(<AnalysisCard title='灵犀执行分析' records={[longRecord()]} />)
    expect(screen.getByText('还有 1 条，展开查看')).toBeInTheDocument()
  })

  it('已完成分析记录显示「追问灵犀」，点击回调该条记录', () => {
    const onFollowUp = vi.fn()
    const record = longRecord()
    render(
      <AnalysisCard title='灵犀执行分析' records={[record]} onFollowUp={onFollowUp} />
    )

    fireEvent.click(screen.getByRole('button', { name: '追问灵犀' }))
    expect(onFollowUp).toHaveBeenCalledWith(record)
  })

  it('未完成（失败）记录不显示「追问灵犀」', () => {
    render(
      <AnalysisCard
        title='灵犀执行分析'
        records={[{ ...longRecord(), status: 'failed', conclusion: null }]}
        onFollowUp={() => {}}
      />
    )
    expect(screen.queryByRole('button', { name: '追问灵犀' })).not.toBeInTheDocument()
  })

  it('已跳过记录展示可读跳过原因，并可「重新分析」', () => {
    const onRetry = vi.fn()
    render(
      <AnalysisCard
        title='灵犀评估分析'
        records={[
          {
            ...longRecord(),
            status: 'skipped',
            conclusion: null,
            errorMessage: '维度评估结果读取失败',
          },
        ]}
        onRetry={onRetry}
      />
    )

    expect(screen.getByText('跳过原因：维度评估结果读取失败')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新分析' }))
    expect(onRetry).toHaveBeenCalledWith(1)
  })

  it('更新时间按本地时间展示，不直接渲染后端 ISO 串', () => {
    const updatedAt = '2026-12-12T06:57:12.616663'
    render(
      <AnalysisCard
        title='灵犀执行分析'
        records={[{ ...longRecord(), updatedAt }]}
      />
    )

    expect(screen.queryByText(updatedAt)).toBeNull()
    expect(screen.getByText(formatDateTime(updatedAt))).toBeInTheDocument()
  })
})
