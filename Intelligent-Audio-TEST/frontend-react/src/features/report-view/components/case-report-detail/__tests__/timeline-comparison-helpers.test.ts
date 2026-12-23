/**
 * timeline-comparison/helpers 纯函数单测。
 */
import { describe, expect, it } from 'vitest'

import {
  fallbackDurationRows,
  formatSeconds,
  laneLabel,
  referenceAudioClips,
  roundKindOf,
  sourceTypeLabel,
  tickStep,
} from '../timeline-comparison/helpers'

describe('timeline-comparison helpers', () => {
  it('roundKindOf 按拒识/打断/正常优先级判断', () => {
    expect(roundKindOf({ is_reject: true, mode: 'interruption' })).toBe('reject')
    expect(roundKindOf({ is_reject: 'true' })).toBe('reject')
    expect(roundKindOf({ mode: 'interruption' })).toBe('interruption')
    expect(roundKindOf({ mode: 'normal', is_interruption: true })).toBe('normal')
    expect(roundKindOf({ is_interruption: 'true' })).toBe('interruption')
    expect(roundKindOf({})).toBe('normal')
  })

  it('formatSeconds / tickStep', () => {
    expect(formatSeconds(1.234)).toBe('1.23s')
    expect(formatSeconds(0)).toBe('0.00s')
    expect(tickStep(10)).toBe(2)
    expect(tickStep(31)).toBe(5)
  })

  it('sourceTypeLabel / laneLabel', () => {
    expect(sourceTypeLabel({ paramCode: 'x@round:2', resultType: 'default' } as never)).toBe('第2轮')
    expect(sourceTypeLabel({ resultType: 'default' } as never)).toBe('结果')
    expect(sourceTypeLabel({ resultType: 'realtime' } as never)).not.toBe('结果')
    expect(laneLabel({ label: '设备A' } as never, { resultType: 'default' } as never, true)).toBe('设备A-结果')
    expect(laneLabel({ label: '设备A' } as never, { resultType: 'default' } as never, false)).toBe('结果')
  })

  it('referenceAudioClips 按轮次输入窗口/自带时间轴落位', () => {
    expect(referenceAudioClips([], [])).toEqual([])
    const audios = [
      { audio_id: 1, audio_name: 'a1', play_order: 1, duration: 1 },
      { audio_id: 2, audio_name: 'a2', play_order: 2, duration: 2 },
    ] as never
    const rounds = [
      { input_start_ms: 1000, input_end_ms: 3000 },
      { input_start_ms: 5000, input_end_ms: 9000 },
    ] as never
    expect(referenceAudioClips(audios, rounds)).toEqual([
      { start: 1, end: 2, name: 'a1', url: undefined },
      { start: 5, end: 7, name: 'a2', url: undefined },
    ])
    expect(referenceAudioClips([
      { audio_id: 1, audio_name: 'a', timelineStart: 1, timelineEnd: 3 },
    ] as never, [])).toEqual([{ start: 1, end: 3, name: 'a', url: undefined }])
  })

  it('fallbackDurationRows 无参考映射时堆叠统计', () => {
    const rows = fallbackDurationRows(
      [{ speaker: 'u', start: 0, end: 2 }] as never,
      [{ speaker: 'ai', start: 0, end: 1 }] as never
    )
    expect(rows).toHaveLength(2)
    expect(rows[0]).toMatchObject({ key: 'reference', isReference: true, total: 2 })
    expect(rows[1]).toMatchObject({ key: 'result', isReference: false, total: 1 })
  })
})
