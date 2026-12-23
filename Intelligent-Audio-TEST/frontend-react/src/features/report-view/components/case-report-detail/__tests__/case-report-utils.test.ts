/**
 * case-report-utils 纯函数单测（按轮次标记解析、资源名映射、值格式化）。
 */
import { describe, expect, it } from 'vitest'

import type { ReportResourceHeader } from '@/domain/models/report'

import {
  fieldHasRoundTag,
  filterByRound,
  formatCaseParamValue,
  formatJson,
  formatResultValue,
  getDeviceName,
  getFieldBaseName,
  isJsonString,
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
