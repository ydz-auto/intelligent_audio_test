import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { AnalysisRecord } from '@/domain/models/aiAnalysis'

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
    render(<AnalysisCard title='AI 执行分析' records={[longRecord()]} />)

    expect(screen.getByText('级别：注意')).toBeInTheDocument()
    expect(screen.queryByText(/结尾标记/)).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: '展开全文' }))
    expect(screen.getByText(/结尾标记/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '收起' }))
    expect(screen.queryByText(/结尾标记/)).toBeNull()
  })

  it('条目超过折叠上限时提示剩余数量', () => {
    render(<AnalysisCard title='AI 执行分析' records={[longRecord()]} />)
    expect(screen.getByText('还有 1 条，展开查看')).toBeInTheDocument()
  })
})
