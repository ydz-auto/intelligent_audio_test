/**
 * case-report-utils 纯函数单测（按轮次标记解析、资源名映射、值格式化）。
 */
import { describe, expect, it } from 'vitest'

import type { ReportResourceHeader } from '@/domain/models/report'

import {
  extractLlmReasoning,
  fieldHasRoundTag,
  filterByRound,
  findMultiRoundSource,
  formatCaseParamValue,
  formatJson,
  formatResultValue,
  getDeviceName,
  getFieldBaseName,
  getReferenceTextValue,
  getResultTextValue,
  isJsonString,
  normalizeAlgorithmResult,
  normalizeAlgorithmResults,
  parseFieldRoundTag,
  parseMetricKey,
  resourceColumnLabel,
  roundTabsFromTags,
  roundTagLabel,
} from '../case-report-utils'

describe('轮次标记解析', () => {
  it('parseFieldRoundTag / fieldHasRoundTag', () => {
    expect(parseFieldRoundTag('wer@round:2')).toBe('round:2')
    expect(parseFieldRoundTag('wer@overall')).toBe('overall')
    expect(parseFieldRoundTag(undefined, 3)).toBe('round:3')
    expect(parseFieldRoundTag('wer')).toBeNull()
    expect(fieldHasRoundTag({ paramCode: 'wer@round:1' })).toBe(true)
    expect(fieldHasRoundTag({ paramCode: 'wer' })).toBe(false)
  })

  it('parseMetricKey', () => {
    expect(parseMetricKey('wer@round:1')).toEqual({ base: 'wer', roundTag: 'round:1' })
    expect(parseMetricKey('wer@overall')).toEqual({ base: 'wer', roundTag: 'overall' })
    expect(parseMetricKey('wer')).toEqual({ base: 'wer', roundTag: null })
  })

  it('getFieldBaseName / roundTagLabel', () => {
    expect(getFieldBaseName('wer@round:2')).toBe('wer')
    expect(getFieldBaseName(undefined, '标签')).toBe('标签')
    expect(getFieldBaseName()).toBe('')
    expect(roundTagLabel('round:1')).toBe('第 1 轮')
    expect(roundTagLabel('overall')).toBe('整体')
    expect(roundTagLabel('custom')).toBe('custom')
  })

  it('roundTabsFromTags 按轮次升序、整体末尾、去重', () => {
    const tabs = roundTabsFromTags(['overall', 'round:2', 'round:1', 'round:2'])
    expect(tabs.map((t) => t.key)).toEqual(['round:1', 'round:2', 'overall'])
    expect(tabs.map((t) => t.label)).toEqual(['第 1 轮', '第 2 轮', '整体'])
    expect(roundTabsFromTags([])).toEqual([])
  })

  it('filterByRound 无标记字段恒显示，整体 Tab 不过滤', () => {
    const fields = [
      { paramCode: 'a@round:1' },
      { paramCode: 'b@round:2' },
      { paramCode: 'c' },
    ]
    expect(filterByRound(fields, 'round:1')).toEqual([
      { paramCode: 'a@round:1' }, { paramCode: 'c' }])
    expect(filterByRound(fields, null)).toBe(fields)
    expect(filterByRound(fields, 'overall')).toBe(fields)
  })
})

describe('资源名称映射', () => {
  const headers = [
    { key: 'dev1', label: '设备一' },
    { key: 'dev2', label: '设备二' },
    { key: 'dev1_realtime', label: '设备一' },
  ] as ReportResourceHeader[]

  it('getDeviceName / resourceColumnLabel', () => {
    expect(getDeviceName(undefined, headers)).toBe('default')
    expect(getDeviceName('dev1', headers)).toBe('设备一')
    expect(getDeviceName('prefix_x', headers)).toBe('x')
    expect(getDeviceName('unknown', headers)).toBe('unknown')
    expect(resourceColumnLabel('dev1', headers)).toBe('设备一（默认）')
    expect(resourceColumnLabel('dev1', headers, ['dev1'])).toBe('设备一')
  })
})

describe('值格式化', () => {
  it('formatCaseParamValue', () => {
    expect(formatCaseParamValue(null)).toBe('')
    expect(formatCaseParamValue('')).toBe('')
    expect(formatCaseParamValue(true)).toBe('是')
    expect(formatCaseParamValue(false)).toBe('否')
    expect(formatCaseParamValue({ a: 1 })).toBe('{\n  "a": 1\n}')
    expect(formatCaseParamValue(5)).toBe('5')
  })

  it('formatResultValue 基本类型与时间戳', () => {
    expect(formatResultValue(null)).toBe('无数据')
    expect(formatResultValue(5, 'number')).toBe('5')
    expect(formatResultValue(5.5, 'number')).toBe('5.50')
    expect(formatResultValue(true, 'boolean')).toBe('是')
    expect(formatResultValue('{"a":1}')).toBe('{\n  "a": 1\n}')
    expect(formatResultValue({ text: 'from-text', value: 2 })).toBe('from-text')
    expect(formatResultValue({ value: 3 })).toBe('3')
    expect(formatResultValue('1700000000', 'timestamp')).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/)
    expect(formatResultValue('not-time', 'timestamp')).toBe('not-time')
  })

  it('isJsonString / formatJson', () => {
    expect(isJsonString('{"a":1}')).toBe(true)
    expect(isJsonString('[1,2]')).toBe(true)
    expect(isJsonString('plain')).toBe(false)
    expect(isJsonString('')).toBe(false)
    expect(isJsonString(123)).toBe(false)
    expect(formatJson('{"a":1}')).toBe('{\n  "a": 1\n}')
    expect(formatJson('bad')).toBe('bad')
    expect(formatJson(null)).toBe('')
  })
})


describe('多轮结果源与 algorithmResults 归一', () => {
  it('findMultiRoundSource 只为真正的 rounds 源返回', () => {
    const direct = [{ rounds: [{ r: 1 }], aggregated: { avg_wer: 1 } }]
    expect(findMultiRoundSource(direct as never)).toEqual({
      rounds: [{ r: 1 }], aggregated: { avg_wer: 1 } })

    const nested = [{ value: { rounds: [{ r: 2 }], aggregated: { avg_wer: 2 } } }]
    expect(findMultiRoundSource(nested as never)?.rounds).toEqual([{ r: 2 }])

    expect(findMultiRoundSource(undefined)).toBeNull()
    expect(findMultiRoundSource([{ rounds: [] }] as never)).toBeNull()
    expect(findMultiRoundSource([{ value: [{ r: 1 }] }] as never)).toBeNull()
    expect(findMultiRoundSource([
      { rounds: [] },
      { value: { rounds: [{ r: 3 }] } },
    ] as never)?.rounds).toEqual([{ r: 3 }])
  })

  it('normalizeAlgorithmResult(s) camel/snake 兼容并按引用缓存', () => {
    const item = {
      paramCode: 'wer', paramType: 'number', roundNumber: 2,
      dimensionName: '准确率', device: 'dev1', value: 0.5,
    }
    const one = normalizeAlgorithmResult(item as never)
    expect(one).toMatchObject({
      param_code: 'wer', param_type: 'number', round_number: 2,
      dimension_name: '准确率', device: 'dev1',
    })
    expect(normalizeAlgorithmResults(undefined)).toEqual([])
    expect(normalizeAlgorithmResults([])).toEqual([])
    const arr = [item] as never
    const first = normalizeAlgorithmResults(arr)
    expect(normalizeAlgorithmResults(arr)).toBe(first)
  })

  it('getResultTextValue 对比/单设备/缺失/格式化', () => {
    const results = [
      { paramCode: 'wer', paramType: 'number', device: 'Device-A', value: 1.5 },
      { paramCode: 'wer', paramType: 'number', device: 'Device-B', value: 2 },
      { paramCode: 'text', value: 'hello' },
      { paramCode: 'empty', value: null },
    ] as never
    expect(getResultTextValue('Device-B', 'wer', results, true)).toBe('2')
    expect(getResultTextValue('device-a', 'wer', results, true)).toBe('1.50')
    expect(getResultTextValue('Device-C', 'wer', results, true)).toBe('无数据')
    expect(getResultTextValue('default', 'wer', results, true)).toBe('1.50')
    expect(getResultTextValue(undefined, 'text', results, false)).toBe('hello')
    expect(getResultTextValue(undefined, 'empty', results, false)).toBe('无数据')
    expect(getResultTextValue(undefined, 'missing', results, false)).toBe('无数据')
  })

  it('getReferenceTextValue / extractLlmReasoning', () => {
    expect(getReferenceTextValue('missing', {})).toBe('')
    expect(getReferenceTextValue('a', { a: 'plain' } as never)).toBe('plain')
    expect(getReferenceTextValue('b', { b: { text: 'txt', value: 'v' } } as never)).toBe('txt')
    expect(getReferenceTextValue('c', { c: { value: 'v' } } as never)).toBe('v')

    expect(extractLlmReasoning(undefined)).toBe('')
    expect(extractLlmReasoning({ reasoning: '原因' })).toBe('原因')
    expect(extractLlmReasoning({ raw_response: '{"reasoning":"原始原因"}' })).toBe('原始原因')
    expect(extractLlmReasoning({ raw_response: '{"analysis":"分析"}' })).toBe('分析')
    expect(extractLlmReasoning({ raw_response: { reasoning: '对象原因' } })).toBe('对象原因')
    expect(extractLlmReasoning({ raw_response: 'not-json' })).toBe('')
    expect(extractLlmReasoning({ raw_response: '{"x":1}' })).toBe('')
  })
})
