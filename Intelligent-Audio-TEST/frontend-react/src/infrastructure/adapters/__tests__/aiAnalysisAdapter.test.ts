import { describe, expect, it } from 'vitest'

import { analysisFromDto, analysisListFromDto } from '../aiAnalysisAdapter'
import type { AnalysisRecordDto } from '@/infrastructure/dto/aiAnalysis.dto'

const baseDto: AnalysisRecordDto = {
  id: 1,
  scope: 'case_execution',
  status: 'completed',
  task_id: 9,
  test_case_id: 'case-1',
  algorithm_type: 'voice_llm',
  severity: 'warning',
  verdict: null,
  conclusion: '存在断联',
  findings: {
    root_causes: [{ category: 'env', summary: '网关异常', evidence: ['timeout'] }],
    suggestions: [{ action: '重跑', priority: 'P0' }],
    confidence: 0.7,
  },
  model: 'gpt-x',
  skill_name: 'case-execution-analysis',
  skill_version: '1.0.0',
  updated_at: '2026-12-10T10:00:00',
}

describe('aiAnalysisAdapter', () => {
  it('把 snake_case DTO 映射为 camelCase 域模型并转换 findings 键', () => {
    const record = analysisFromDto(baseDto)
    expect(record.taskId).toBe(9)
    expect(record.testCaseId).toBe('case-1')
    expect(record.skillVersion).toBe('1.0.0')
    expect(record.severity).toBe('warning')
    expect(record.findings?.rootCauses?.[0].summary).toBe('网关异常')
    expect(record.findings?.suggestions?.[0].action).toBe('重跑')
    expect(record.findings?.confidence).toBe(0.7)
  })

  it('未知 scope/status 回落安全默认值', () => {
    const record = analysisFromDto({
      ...baseDto,
      scope: 'unknown',
      status: 'weird',
    })
    expect(record.scope).toBe('case_execution')
    expect(record.status).toBe('pending')
  })

  it('列表为空时返回空数组', () => {
    expect(analysisListFromDto(undefined)).toEqual([])
  })
})
