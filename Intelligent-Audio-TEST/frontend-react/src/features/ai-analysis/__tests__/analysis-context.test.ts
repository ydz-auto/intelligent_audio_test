/**
 * 灵犀分析追问上下文装配测试：结论/根因/建议须带入主对话上下文，
 * 任务级与用例级范围文案不同，追问入口预填指令指向同一范围。
 */
import { describe, expect, it } from 'vitest'

import type { AnalysisRecord } from '@/domain/models/aiAnalysis'
import {
  buildAnalysisContextMessage,
  buildAnalysisExpandPrompt,
} from '@/features/ai-analysis/constants'

function record(overrides: Partial<AnalysisRecord> = {}): AnalysisRecord {
  return {
    id: 42,
    scope: 'case_execution',
    status: 'completed',
    taskId: 525,
    testCaseId: 'case-1',
    verdict: 'reject',
    severity: 'critical',
    conclusion: '音频资源缺失导致混音渲染失败。',
    findings: {
      rootCauses: [{ summary: '音频文件不存在' }, { summary: '用例配置引用本地路径' }],
      suggestions: [{ action: '补齐音频资源后重跑' }],
    },
    ...overrides,
  }
}

describe('灵犀分析追问上下文', () => {
  it('用例级：上下文消息含范围/分析项/结论/根因/建议', () => {
    const message = buildAnalysisContextMessage({
      taskId: 525,
      caseId: 'case-1',
      record: record(),
    })
    expect(message).toContain('任务 #525 ｜ 用例 case-1')
    expect(message).toContain('执行分析 / 已完成 / 不可验收 / 级别：严重')
    expect(message).toContain('音频资源缺失导致混音渲染失败')
    expect(message).toContain('根因：音频文件不存在；用例配置引用本地路径')
    expect(message).toContain('建议：补齐音频资源后重跑')
  })

  it('任务级：无结论与根因时只保留分析项行', () => {
    const message = buildAnalysisContextMessage({
      taskId: 526,
      record: record({
        id: 43,
        scope: 'task',
        testCaseId: '',
        conclusion: null,
        findings: null,
        verdict: null,
        severity: null,
      }),
    })
    expect(message).toContain('任务 #526')
    expect(message).not.toContain('用例')
    expect(message).toContain('任务总结 / 已完成')
    expect(message).not.toContain('- 结论：')
  })

  it('追问预填指令按范围生成（用例级带用例 id）', () => {
    expect(buildAnalysisExpandPrompt(525, 'case-1')).toContain('任务 #525 用例 case-1')
    expect(buildAnalysisExpandPrompt(526)).not.toContain('用例')
    expect(buildAnalysisExpandPrompt(526)).toContain('灵犀分析结论')
  })
})
