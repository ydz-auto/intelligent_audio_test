/**
 * 时间轴对比解析单测（接线卡 INT-951）：
 * parseTimelineData / isTimelineSegment / hasTimelineData 对 `rounds`(json 多轮结果数组)
 * 与真实 rttm/stm 段结构做结构校验——rounds 不产生段、不出现 undefined speaker、无 NaN 时长。
 */
import { renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type {
  ReportAlgorithmResult,
  ReportReferenceParam,
  ReportResourceHeader,
} from '@/domain/models/report'
import {
  hasTimelineData,
  intersectRanges,
  isTimelineSegment,
  parseTimelineData,
  parseRttmText,
  parseStmText,
  unwrapReferenceValue,
  useTimelineComparison,
} from '@/application/report-view/use-timeline-comparison'

/** 报告 65/INT321 实测 `rounds` json 多轮结果数组形态（round_number/input/output/latency…，无 speaker/start/end） */
const roundsArray = [
  {
    round_number: 1,
    input: '',
    input_type: 'text',
    output: '你好，有什么可以帮助你的？',
    latency: 10.111,
    response_metrics: { latency: 0.342 },
    success: true,
  },
  {
    round_number: 2,
    input: '',
    input_type: 'text',
    output: '你好，有什么可以帮助你的？',
    latency: 0.429,
    response_metrics: { latency: 0.251 },
    success: true,
  },
]

/** 真实 rttm/stm json 段数组形态 */
const timelineSegments = [
  { speaker: 'SPK_00', start: 0, end: 1.2, text: '你好' },
  { speaker: 'SPK_01', start: 1.5, end: 3.0, text: '请问有什么可以帮助' },
]

describe('parseTimelineData（INT-951 结构校验）', () => {
  it('rounds 多轮结果数组 → 空段（不再透传为时间轴）', () => {
    expect(parseTimelineData(roundsArray)).toEqual([])
  })

  it('含 speaker/start/end 的时间轴数组 → 段透出', () => {
    expect(parseTimelineData(timelineSegments)).toEqual(timelineSegments)
  })

  it('rounds 数组的 JSON 字符串 → 空段', () => {
    expect(parseTimelineData(JSON.stringify(roundsArray))).toEqual([])
  })

  it('时间轴数组的 JSON 字符串 → 段透出', () => {
    expect(parseTimelineData(JSON.stringify(timelineSegments))).toEqual(timelineSegments)
  })

  it('start/end 数字字符串 → 归一化为数值', () => {
    const mixed = [{ speaker: 'A', start: '1.5', end: '3', text: 'x' }]
    expect(parseTimelineData(mixed)).toEqual([{ speaker: 'A', start: 1.5, end: 3, text: 'x' }])
  })

  it('RTTM 文本仍按行解析', () => {
    const segs = parseTimelineData('SPEAKER A 1 0 3.0 <NA> <NA> SPK_00 <NA> <NA> 你好')
    expect(segs.length).toBe(1)
    expect(segs[0].speaker).toBe('SPK_00')
    expect(segs[0].start).toBe(0)
    expect(segs[0].end).toBe(3)
  })

  it('参考参数包装对象（{code,type,value:{segments}}）→ 解包出段', () => {
    const wrapped = {
      code: 'ref_stm',
      type: 'stm',
      value: { segments: timelineSegments, text: '' },
    }
    expect(parseTimelineData(wrapped)).toEqual(timelineSegments)
    expect(hasTimelineData(wrapped)).toBe(true)
    expect(unwrapReferenceValue(wrapped)).toEqual({ segments: timelineSegments, text: '' })
  })
})

describe('isTimelineSegment', () => {
  it('rounds 轮对象（无 speaker/start/end）→ false', () => {
    expect(isTimelineSegment(roundsArray[0])).toBe(false)
  })
  it('时间轴段对象 → true', () => {
    expect(isTimelineSegment(timelineSegments[0])).toBe(true)
  })
  it('非对象 / 空 speaker / 非数值 start → false', () => {
    expect(isTimelineSegment(null)).toBe(false)
    expect(isTimelineSegment('x')).toBe(false)
    expect(isTimelineSegment({ speaker: '', start: 0, end: 1 })).toBe(false)
    expect(isTimelineSegment({ speaker: 'A', start: 'x', end: 1 })).toBe(false)
  })
})

describe('hasTimelineData（hasTimeline 二次校验用）', () => {
  it('rounds 多轮数组 → false（不触发时间轴对比）', () => {
    expect(hasTimelineData(roundsArray)).toBe(false)
  })
  it('时间轴段数组 → true', () => {
    expect(hasTimelineData(timelineSegments)).toBe(true)
  })
  it('rounds JSON 字符串 → false；时间轴 JSON 字符串 → true', () => {
    expect(hasTimelineData(JSON.stringify(roundsArray))).toBe(false)
    expect(hasTimelineData(JSON.stringify(timelineSegments))).toBe(true)
  })
  it('空 / 纯文本 → false', () => {
    expect(hasTimelineData('')).toBe(false)
    expect(hasTimelineData('  ')).toBe(false)
    expect(hasTimelineData('普通文本')).toBe(false)
  })
})

/** build() 同款消费逻辑（任意 paramType 的值都经 parseTimelineData 归一化；无段的 json 行不产出段） */
function buildResultSegments(algorithmResults: Array<{ paramType?: string; value?: unknown }>) {
  const resultSegments = algorithmResults.flatMap((row) => {
    const segs = parseTimelineData(row.value)
    return segs.map((s) => ({ ...s, resource: undefined as string | undefined }))
  })
  const speakers = [...new Set(resultSegments.map((s) => s.speaker))]
  const maxEnd = Math.max(0, ...resultSegments.map((s) => s.end))
  return { resultSegments, speakers, maxEnd }
}

describe('build 消费侧（INT-951 端到端）', () => {
  it('rounds json 结果行 → 空段、无 undefined speaker、时长 0（不 NaN）', () => {
    const { resultSegments, speakers, maxEnd } = buildResultSegments([
      { paramType: 'json', value: roundsArray },
    ])
    expect(resultSegments).toEqual([])
    expect(speakers).toEqual([])
    expect(Number.isNaN(maxEnd)).toBe(false)
    expect(maxEnd).toBe(0)
  })

  it('真实时间轴 json 结果行 → 段完整、speaker 去 undefined、时长为末段 end', () => {
    const { resultSegments, speakers, maxEnd } = buildResultSegments([
      { paramType: 'json', value: timelineSegments },
    ])
    expect(resultSegments).toHaveLength(2)
    expect(speakers).toEqual(['SPK_00', 'SPK_01'])
    expect(maxEnd).toBe(3.0)
  })

  it('rttm/stm 文本行不受影响', () => {
    expect(parseRttmText('SPEAKER A 1 0.0 1.0 <NA> <NA> SPK_00 <NA> <NA> 你好').length).toBe(1)
    expect(parseStmText('A 1 SPK_00 0.0 2.0 你好').length).toBe(1)
  })
})

// ---------------------------------------------------------------------------
// build()：多设备 / 多结果类型 / 差异表（VOICE_LLM ASR 说话人分割等任意算法）
// ---------------------------------------------------------------------------

function algoResult(
  overrides: Partial<ReportAlgorithmResult> & {
    value: unknown
    deviceId?: number
    resultType?: string
  }
): ReportAlgorithmResult {
  return {
    paramCode: 'stm',
    paramType: 'stm',
    label: '时间轴',
    roundNumber: 0,
    dimensionName: '',
    device: '',
    rounds: [],
    ...overrides,
  } as unknown as ReportAlgorithmResult
}

const stmLine = (speaker: string, start: number, end: number) =>
  `A 1 ${speaker} ${start} ${end} 内容`

const HEADERS = [
  { key: 'dev-101', label: '设备101', id: 101, result_type: 'realtime' },
  { key: 'dev-202', label: '设备202', id: 202, result_type: 'default' },
] as ReportResourceHeader[]

const REFERENCE_PARAMS = {
  __by_device__: {
    '101-AB-default': { stm: stmLine('REF_A', 0, 2) },
    '202-CD-default': { stm: stmLine('REF_B', 0, 3) },
  },
} as unknown as Record<string, ReportReferenceParam>

describe('build 多设备 / 多结果类型 / 差异表', () => {
  it('__by_device__ 分组：参考按设备匹配且每设备只一份，结果按设备展开', () => {
    const { result } = renderHook(() => useTimelineComparison())
    const built = result.current.build(
      [
        algoResult({ device: 'dev-101', value: stmLine('S1', 0, 2), deviceId: 101, resultType: 'realtime' }),
        algoResult({ device: 'dev-202', value: stmLine('S2', 0, 3), deviceId: 202, resultType: 'default' }),
      ],
      REFERENCE_PARAMS,
      ['stm'],
      HEADERS
    )
    expect(built.groups).toHaveLength(2)
    const g101 = built.groups.find((group) => group.deviceId === '101')!
    const g202 = built.groups.find((group) => group.deviceId === '202')!
    // 参考按设备只画一次，且设备间互不串台
    expect(g101.referenceSegments.map((seg) => seg.speaker)).toEqual(['REF_A'])
    expect(g202.referenceSegments.map((seg) => seg.speaker)).toEqual(['REF_B'])
    expect(g101.referenceSegments[0].rawSpeaker).toBe('REF_A')
    expect(g101.rows).toHaveLength(1)
    expect(g202.rows).toHaveLength(1)
  })

  it('同设备多结果类型 → 同一设备分组内分行，实时排在最终之前', () => {
    const { result } = renderHook(() => useTimelineComparison())
    const built = result.current.build(
      [
        algoResult({ device: 'dev-101', value: stmLine('S_FINAL', 0, 2), deviceId: 101, resultType: 'final' }),
        algoResult({ device: 'dev-101', value: stmLine('S_REALTIME', 0, 2), deviceId: 101, resultType: 'realtime' }),
      ],
      REFERENCE_PARAMS,
      ['stm'],
      HEADERS
    )
    expect(built.groups).toHaveLength(1)
    const rows = built.groups[0].rows
    expect(rows.map((row) => row.resultType)).toEqual(['realtime', 'final'])
    expect(rows.every((row) => row.deviceId === '101')).toBe(true)
    expect(rows[0].label).toContain('实时')
    expect(rows[1].label).toContain('最终')
  })

  it('差异表：结果说话人 → 最接近参考说话人 / 重叠时长 / 纯度 / 分布', () => {
    const { result } = renderHook(() => useTimelineComparison())
    const built = result.current.build(
      [
        algoResult({
          device: 'dev-101',
          value: [
            { speaker: 'X', start: 0, end: 1, text: '' },
            { speaker: 'Y', start: 1, end: 3, text: '' },
          ],
          deviceId: 101,
          resultType: 'realtime',
        }),
      ],
      REFERENCE_PARAMS,
      ['stm'],
      HEADERS
    )
    const row = built.groups.find((group) => group.deviceId === '101')!.rows[0]
    const x = row.diff.find((item) => item.resultSpeaker === 'X')!
    const y = row.diff.find((item) => item.resultSpeaker === 'Y')!
    expect(x.referenceSpeaker).toBe('REF_A')
    expect(x.duration).toBe(1)
    expect(x.overlap).toBe(1)
    expect(x.purity).toBe(1)
    expect(x.distribution).toEqual([{ speaker: 'REF_A', overlap: 1 }])
    expect(y.referenceSpeaker).toBe('REF_A')
    expect(y.duration).toBe(2)
    expect(y.overlap).toBe(1)
    expect(y.purity).toBe(0.5)
  })

  it('嵌套算法输出（VOICE_LLM ASR 说话人分割）→ 递归解析并保留 rawSpeaker', () => {
    const { result } = renderHook(() => useTimelineComparison())
    const nested = {
      result: {
        speaker_segments: [{ speaker: 'SPK_9', start: 0, end: 1.5, text: '你好' }],
      },
    }
    const built = result.current.build(
      [algoResult({ device: 'dev-101', value: nested, deviceId: 101, resultType: 'realtime' })],
      {},
      ['stm'],
      HEADERS
    )
    const segs = built.groups[0].rows[0].segments
    expect(segs).toHaveLength(1)
    expect(segs[0].speaker).toBe('SPK_9')
    expect(segs[0].rawSpeaker).toBe('SPK_9')
    expect(segs[0].deviceId).toBe('101')
    expect(segs[0].resultType).toBe('realtime')
  })

  it('累计时长堆叠行：参考一行 + 每结果行一行，段色取最接近参考说话人', () => {
    const { result } = renderHook(() => useTimelineComparison())
    const built = result.current.build(
      [
        algoResult({
          device: 'dev-101',
          value: [
            { speaker: 'X', start: 0, end: 1, text: '' },
            { speaker: 'Y', start: 1, end: 3, text: '' },
          ],
          deviceId: 101,
          resultType: 'realtime',
        }),
        algoResult({
          device: 'dev-101',
          value: stmLine('S_FINAL', 0, 2),
          deviceId: 101,
          resultType: 'final',
        }),
      ],
      REFERENCE_PARAMS,
      ['stm'],
      HEADERS
    )
    const group = built.groups.find((item) => item.deviceId === '101')!
    // 参考 1 行 + 结果 2 行（实时 / 最终）
    expect(group.durationRows.map((row) => row.label)).toEqual(['参考', '结果 · 实时', '结果 · 最终'])
    const [referenceRow, realtimeRow, finalRow] = group.durationRows
    expect(referenceRow.isReference).toBe(true)
    expect(referenceRow.total).toBe(2)
    expect(referenceRow.parts).toEqual([
      { speaker: 'REF_A', colorSpeaker: 'REF_A', purity: 1, duration: 2 },
    ])
    // 结果行段色 = 最接近的参考说话人，段内保留重叠纯度；堆叠顺序 = 说话人出现时间（X 先于 Y）
    expect(realtimeRow.parts.map((part) => part.speaker)).toEqual(['X', 'Y'])
    expect(realtimeRow.parts.map((part) => part.colorSpeaker)).toEqual(['REF_A', 'REF_A'])
    expect(realtimeRow.parts.map((part) => part.purity)).toEqual([1, 0.5])
    expect(realtimeRow.total).toBe(3)
    expect(finalRow.total).toBe(2)
  })

  it('同一结果的 STM / RTTM 文本段一致 → 只保留一行（不出现重复轨）', () => {
    const { result } = renderHook(() => useTimelineComparison())
    const built = result.current.build(
      [
        algoResult({
          device: 'dev-101',
          paramCode: 'stm_hyp',
          value: 'realtime_session 1 user 0.000 3.439\nrealtime_session 1 ai 3.987 16.989',
          deviceId: 101,
          resultType: 'api',
        }),
        algoResult({
          device: 'dev-101',
          paramCode: 'rttm_hyp',
          paramType: 'rttm',
          value:
            'SPEAKER realtime_session 1 0.000 3.439 <NA> <NA> user <NA>\n' +
            'SPEAKER realtime_session 1 3.987 13.002 <NA> <NA> ai <NA>',
          deviceId: 101,
          resultType: 'api',
        }),
      ],
      {},
      ['stm'],
      HEADERS
    )
    const group = built.groups.find((item) => item.deviceId === '101')!
    expect(group.rows).toHaveLength(1)
    expect(group.durationRows).toHaveLength(1)
    // 段按时间轴顺序堆叠：user（0-3.439）在前，ai（3.987-16.989）在后
    const [row] = group.durationRows
    expect(row.parts.map((part) => part.speaker)).toEqual(['user', 'ai'])
    expect(row.parts.map((part) => part.duration)).toEqual([3.44, 13])
    expect(row.total).toBe(16.44)
  })

  it('RTTM 的 end = start + dur 浮点尾差（0.1+0.2）不把同一轨判成两轨', () => {
    const { result } = renderHook(() => useTimelineComparison())
    const built = result.current.build(
      [
        algoResult({
          device: 'dev-101',
          paramCode: 'stm_hyp',
          value: 'A 1 user 0.100 0.300 内容',
          deviceId: 101,
          resultType: 'api',
        }),
        algoResult({
          device: 'dev-101',
          paramCode: 'rttm_hyp',
          paramType: 'rttm',
          value: 'SPEAKER A 1 0.100 0.200 <NA> <NA> user <NA>',
          deviceId: 101,
          resultType: 'api',
        }),
      ],
      {},
      ['stm'],
      HEADERS
    )
    expect(built.groups[0].rows).toHaveLength(1)
  })

  it('结果说话人与参考无重叠 → 段色为空（前端灰色兜底）', () => {
    const { result } = renderHook(() => useTimelineComparison())
    const built = result.current.build(
      [
        algoResult({
          device: 'dev-101',
          value: stmLine('NO_MATCH', 10, 12),
          deviceId: 101,
          resultType: 'realtime',
        }),
      ],
      REFERENCE_PARAMS,
      ['stm'],
      HEADERS
    )
    const row = built.groups.find((item) => item.deviceId === '101')!.durationRows[1]
    expect(row.parts).toEqual([
      { speaker: 'NO_MATCH', colorSpeaker: '', purity: 0, duration: 2 },
    ])
  })
})

describe('intersectRanges（按说话人分轨播放交集）', () => {
  const seg = (start: number, end: number) => ({ speaker: 'A', start, end, text: '' })
  it('与参考区间取交集并合并重叠', () => {
    expect(intersectRanges([seg(0, 2), seg(3, 4)], [seg(0.5, 3.5)])).toEqual([
      { start: 0.5, end: 2 },
      { start: 3, end: 3.5 },
    ])
  })
  it('无交集 → 空数组', () => {
    expect(intersectRanges([seg(0, 1)], [seg(2, 3)])).toEqual([])
  })
})
