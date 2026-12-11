/**
 * 灵犀复核提示词装配测试：复核上下文必须带出用例级灵犀分析结论
 * （判定/级别/结论/根因），并明确要求 Agent 以分析结论为依据独立复核。
 */
import { describe, expect, it } from 'vitest'

import type { AnalysisRecord } from '@/domain/models/aiAnalysis'
import type { AiReviewContext } from '@/domain/models/review'
import {
  buildContextSummaryMessage,
  buildReviewSystemPrompt,
} from '@/features/ai-review/constants'

function analysisRecord(overrides: Partial<AnalysisRecord> = {}): AnalysisRecord {
  return {
    id: 1,
    scope: 'case_execution',
    status: 'completed',
    taskId: 525,
    testCaseId: 'case-1',
    verdict: 'reject',
    severity: 'critical',
    conclusion: '音频资源缺失导致混音渲染失败，属于配置侧问题。',
    findings: { rootCauses: [{ summary: '音频文件不存在' }] },
    ...overrides,
  }
}

function reviewContext(records: AnalysisRecord[]): AiReviewContext {
  return {
    taskId: 525,
    caseId: 'case-1',
    caseName: '多轮接管用例',
    evaluationStatus: 'failed',
    deviceResults: [
      {
        id: 9289,
        deviceId: null,
        deviceName: '设备A',
        apiId: null,
        apiName: null,
        executionStatus: 'failed',
        responseTime: null,
        errorMessage: null,
        reviewed: false,
        reviewedByUserId: null,
        reviewedAt: null,
        lastReviewComment: null,
        lastReviewAction: null,
        reviewHistory: [],
        sourceTaskId: 525,
        sourceTaskName: null,
      },
    ],
    dimensionScores: [],
    reasoning: null,
    existingReviews: [],
    analysisRecords: records,
  }
}

describe('灵犀复核提示词携带灵犀分析结论', () => {
  it('系统提示含分析状态/判定/级别/结论/根因，并要求以分析结论为依据独立复核', () => {
    const prompt = buildReviewSystemPrompt(reviewContext([analysisRecord()]))
    expect(prompt).toContain('灵犀分析结论')
    expect(prompt).toContain('执行分析 / 已完成 / 不可验收 / 严重')
    expect(prompt).toContain('音频资源缺失导致混音渲染失败')
    expect(prompt).toContain('根因：音频文件不存在')
    expect(prompt).toContain('须把「灵犀分析结论」作为重要依据')
  })

  it('无用例级分析记录时显式说明，复核仍可发起', () => {
    const prompt = buildReviewSystemPrompt(reviewContext([]))
    expect(prompt).toContain('无用例级灵犀分析记录')
  })

  it('首条摘要消息含灵犀分析一行', () => {
    const summary = buildContextSummaryMessage(reviewContext([analysisRecord()]))
    expect(summary).toContain('**灵犀分析：**')
    expect(summary).toContain('音频资源缺失导致混音渲染失败')
  })
})
