/**
 * 时间轴对比数据层（INT-951，多设备 / 多结果类型扩展）。
 *
 * 职责：
 * - 归一化参考值与结果值：RTTM / STM 文本、JSON 段数组、参考参数包装对象、任意算法
 *   （含 VOICE_LLM ASR 说话人分割）的嵌套输出，统一解析为 `TimelineSegment`。
 * - 保留 `rawSpeaker`（原始说话人标识），配色按 rawSpeaker 稳定取色（参考/结果同色，
 *   参考用透明度区分）。
 * - 参考按 `__by_device__`（后端多设备分组）匹配设备；结果按设备 + 结果类型分行。
 * - 计算每个结果说话人的累计时长、最接近参考说话人、重叠时长 / 纯度 / 分布。
 */
import { useCallback, useState } from 'react'

import type {
  ReportAlgorithmResult,
  ReportReferenceParam,
  ReportResourceHeader,
} from '@/domain/models/report'
import { parseResultType, resultTypeText } from '@/application/report-view/result-type'

/** 时间轴参数类型白名单（rttm/stm 直接视为时间轴；json 需结构校验） */
export const TIMELINE_PARAM_TYPES = ['rttm', 'stm'] as const

/** 说话人固定调色板（参考/结果同一说话人同色；参考渲染时降低透明度） */
export const SPEAKER_COLORS = [
  '#2563eb',
  '#16a34a',
  '#f59e0b',
  '#dc2626',
  '#7c3aed',
  '#0891b2',
  '#db2777',
  '#65a30d',
] as const

/** 说话人 → 稳定色号（同一原始说话人跨参考/结果恒同色） */
export function speakerColorIndex(speaker: string): number {
  const key = String(speaker ?? '').trim()
  let hash = 0
  for (let i = 0; i < key.length; i += 1) {
    hash = (hash * 31 + key.charCodeAt(i)) >>> 0
  }
  return hash % SPEAKER_COLORS.length
}

/** 说话人 → 固定颜色 */
export function speakerColor(speaker: string): string {
  return SPEAKER_COLORS[speakerColorIndex(speaker)]
}

export interface TimelineSegment {
  speaker: string
  /** 原始说话人标识（归一化前；配色 / 回溯用） */
  rawSpeaker?: string
  start: number
  end: number
  text: string
  /** 是否匹配上参考说话人（按最优映射） */
  isMatch?: boolean
  /** 来源结果资源（设备资源键） */
  resource?: string
  /** 来源设备 ID */
  deviceId?: string
  /** 来源结果类型（realtime/final/recording/default） */
  resultType?: string
}

/** 说话人累计时长（条形图数据） */
export interface TimelineSpeakerStat {
  speaker: string
  duration: number
  colorIndex: number
  /** 该说话人最早出现的起始时间（秒），用于堆叠段按时间轴顺序排列 */
  firstStart: number
}

/** 结果说话人差异行（差异表） */
export interface TimelineDiffRow {
  resultSpeaker: string
  /** 最接近的参考说话人（无重叠 → null） */
  referenceSpeaker: string | null
  /** 与最近参考说话人的重叠时长（秒） */
  overlap: number
  /** 重叠纯度 = 最近重叠时长 / 结果说话人累计时长 */
  purity: number
  /** 结果说话人累计时长（秒） */
  duration: number
  /** 该说话人最早出现的起始时间（秒），用于堆叠段按时间轴顺序排列 */
  firstStart: number
  /** 重叠分布（按参考说话人降序） */
  distribution: Array<{ speaker: string; overlap: number }>
}

/** 结果行（同设备不同结果类型分行；多轮按 paramCode 唯一化） */
export interface TimelineResultRow {
  resource: string
  label: string
  resultType: string | null
  deviceId: string
  /** 来源字段码（多轮结果形如 `stm_hyp@round:2`） */
  paramCode?: string
  segments: TimelineSegment[]
  speakerStats: TimelineSpeakerStat[]
  diff: TimelineDiffRow[]
}

/** 累计时长堆叠行内的一段（按说话人堆叠成一条） */
export interface TimelineDurationPart {
  speaker: string
  /** 取色用说话人（结果行 = 最接近的参考说话人；未匹配 / 参考行 = 自身） */
  colorSpeaker: string
  /** 重叠纯度（0~1；参考行恒为 1） */
  purity: number
  /** 时长（秒） */
  duration: number
}

/** 累计时长堆叠行：一行 = 一个来源（参考 / 设备 × 结果类型） */
export interface TimelineDurationRow {
  key: string
  label: string
  isReference: boolean
  total: number
  parts: TimelineDurationPart[]
}

/** 设备分组：参考按设备只画一次，结果按设备展开 */
export interface TimelineDeviceGroup {
  deviceId: string
  label: string
  referenceSegments: TimelineSegment[]
  referenceSpeakerStats: TimelineSpeakerStat[]
  rows: TimelineResultRow[]
  /** 累计时长堆叠行（参考一行 + 每个结果行一行） */
  durationRows: TimelineDurationRow[]
}

export interface TimelineComparisonResult {
  referenceSegments: TimelineSegment[]
  resultSegments: TimelineSegment[]
  effectiveDuration: number
  speakers: string[]
  groups: TimelineDeviceGroup[]
  referenceSpeakerStats: TimelineSpeakerStat[]
}

const SPEAKER_KEYS = [
  'speaker',
  'spk',
  'speaker_id',
  'speakerId',
  'speaker_name',
  'speakerName',
  'speaker_label',
  'speakerLabel',
  'role',
] as const

function readSpeaker(rec: Record<string, unknown>): string | null {
  for (const key of SPEAKER_KEYS) {
    const value = rec[key]
    if (value === undefined || value === null) continue
    const text = String(value).trim()
    if (text) return text
  }
  return null
}

function readSeconds(value: unknown): number | null {
  if (value === undefined || value === null || value === '') return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

/** 单个对象是否为时间轴段（支持 speaker/spk/speaker_id 等别名，兼容各类算法输出） */
export function isTimelineSegment(value: unknown): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const rec = value as Record<string, unknown>
  if (!readSpeaker(rec)) return false
  return readSeconds(rec.start) !== null && readSeconds(rec.end) !== null
}

/** 段对象 → 归一化段（输出仅含固定字段，避免污染原始 JSON） */
function toTimelineSegment(value: Record<string, unknown>): TimelineSegment {
  const start = Number(value.start)
  const end = Number(value.end)
  return {
    speaker: readSpeaker(value) ?? '',
    start,
    end: Math.max(start, end),
    text: value.text !== undefined && value.text !== null ? String(value.text) : '',
  }
}

/** RTTM 文本解析（`SPEAKER <file> <chnl> <start> <dur> <O> <T> <speaker> ...`） */
export function parseRttmText(text: string): TimelineSegment[] {
  const segments: TimelineSegment[] = []
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!/^SPEAKER\s/i.test(line)) continue
    const parts = line.split(/\s+/)
    if (parts.length < 8) continue
    const start = Number(parts[3])
    const duration = Number(parts[4])
    const speaker = String(parts[7] ?? '').trim()
    if (!Number.isFinite(start) || !Number.isFinite(duration) || !speaker) continue
    segments.push({
      speaker,
      start,
      end: start + Math.max(0, duration),
      text: parts.slice(9).join(' ').trim(),
    })
  }
  return segments
}

/** STM 文本解析（`<file> <chnl> <speaker> <start> <end> <text...>`） */
export function parseStmText(text: string): TimelineSegment[] {
  const segments: TimelineSegment[] = []
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line) continue
    const parts = line.split(/\s+/)
    if (parts.length < 5) continue
    const start = Number(parts[3])
    const end = Number(parts[4])
    const speaker = String(parts[2] ?? '').trim()
    if (!Number.isFinite(start) || !Number.isFinite(end) || !speaker) continue
    segments.push({
      speaker,
      start,
      end: Math.max(start, end),
      text: parts.slice(5).join(' ').trim(),
    })
  }
  return segments
}

/** 文本是否像 STM（≥5 列且第 4/5 列为数值） */
function looksLikeStm(text: string): boolean {
  return text.split(/\r?\n/).some((line) => {
    const parts = line.trim().split(/\s+/)
    if (parts.length < 5) return false
    return Number.isFinite(Number(parts[3])) && Number.isFinite(Number(parts[4]))
  })
}

function collectTimeline(value: unknown, depth: number): TimelineSegment[] {
  if (value === undefined || value === null || depth > 6) return []
  if (Array.isArray(value)) {
    const direct = value
      .filter(isTimelineSegment)
      .map((item) => toTimelineSegment(item as Record<string, unknown>))
    if (direct.length > 0) return direct
    return value.flatMap((item) => collectTimeline(item, depth + 1))
  }
  if (typeof value === 'string') {
    const text = value.trim()
    if (!text) return []
    if (/^[[{]/.test(text)) {
      try {
        return collectTimeline(JSON.parse(text), depth + 1)
      } catch {
        /* 非 JSON，继续按 RTTM/STM 文本解析 */
      }
    }
    if (/^SPEAKER\s/im.test(text)) return parseRttmText(text)
    if (looksLikeStm(text)) return parseStmText(text)
    return []
  }
  if (typeof value === 'object') {
    const rec = value as Record<string, unknown>
    // 先找已知容器字段（参考参数包装 / 各类算法结果输出）
    const knownKeys = [
      'segments',
      'speaker_segments',
      'diarization',
      'speakers',
      'stm',
      'rttm',
      'json',
      'text',
      'value',
      'content',
      'result',
      'output',
    ]
    for (const key of knownKeys) {
      if (rec[key] === undefined || rec[key] === null) continue
      const segs = collectTimeline(rec[key], depth + 1)
      if (segs.length > 0) return segs
    }
    // 兜底：任意嵌套字段（未知算法结构）
    for (const [key, item] of Object.entries(rec)) {
      if (knownKeys.includes(key)) continue
      if (typeof item !== 'object' && typeof item !== 'string') continue
      const segs = collectTimeline(item, depth + 1)
      if (segs.length > 0) return segs
    }
  }
  return []
}

/**
 * 任意时间轴值 → 段数组（归一化入口）。
 * 支持：段数组 / 段数组 JSON / RTTM / STM / 参考参数包装对象（{code,type,value|json|text|segments}）
 * / 任意算法嵌套输出（VOICE_LLM ASR 说话人分割等）。
 */
export function parseTimelineData(value: unknown): TimelineSegment[] {
  return collectTimeline(value, 0)
}

/** 参考参数包装对象解包（{json|text|value} → 内层值）；非包装对象原样返回 */
export function unwrapReferenceValue(value: unknown): unknown {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return value
  const rec = value as Record<string, unknown>
  if (rec.json !== undefined) return rec.json
  if (rec.text !== undefined && rec.text !== null && String(rec.text).trim()) {
    return rec.text
  }
  if (rec.value !== undefined) return rec.value
  return value
}

/** 时间轴归一化别名（数据层统一入口，便于各算法复用） */
export const extractTimelineValue = parseTimelineData

/** 是否含可展示时间轴数据（RTTM/STM/JSON 段/任意算法嵌套段） */
export function hasTimelineData(value: unknown): boolean {
  return parseTimelineData(value).length > 0
}

function mergeRanges(segments: Array<{ start: number; end: number }>): Array<{ start: number; end: number }> {
  const sorted = [...segments].sort((a, b) => a.start - b.start)
  const ranges: Array<{ start: number; end: number }> = []
  for (const seg of sorted) {
    const last = ranges[ranges.length - 1]
    if (last && seg.start <= last.end) {
      last.end = Math.max(last.end, seg.end)
    } else {
      ranges.push({ start: seg.start, end: seg.end })
    }
  }
  return ranges
}

/** 参考区间与说话人区间取交集（点击播放用） */
export function intersectRanges(
  speakerSegments: TimelineSegment[],
  referenceSegments: TimelineSegment[]
): Array<{ start: number; end: number }> {
  const overlaps: Array<{ start: number; end: number }> = []
  for (const seg of speakerSegments) {
    for (const ref of referenceSegments) {
      const start = Math.max(seg.start, ref.start)
      const end = Math.min(seg.end, ref.end)
      if (end > start) overlaps.push({ start, end })
    }
  }
  return mergeRanges(overlaps)
}

function round(value: number, digits = 2): number {
  const factor = 10 ** digits
  return Math.round(value * factor) / factor
}

/** 参考说话人 → 结果说话人最优映射（按重叠时长贪心，参考侧唯一） */
export function computeOptimalSpeakerMapping(
  referenceSegments: TimelineSegment[],
  resultSegments: TimelineSegment[]
): Map<string, string> {
  const overlaps: Array<{ ref: string; res: string; overlap: number }> = []
  for (const ref of referenceSegments) {
    for (const res of resultSegments) {
      const overlap = Math.min(ref.end, res.end) - Math.max(ref.start, res.start)
      if (overlap > 0) overlaps.push({ ref: ref.speaker, res: res.speaker, overlap })
    }
  }
  overlaps.sort((a, b) => b.overlap - a.overlap)
  const mapping = new Map<string, string>()
  const usedResults = new Set<string>()
  for (const item of overlaps) {
    if (mapping.has(item.ref) || usedResults.has(item.res)) continue
    mapping.set(item.ref, item.res)
    usedResults.add(item.res)
  }
  return mapping
}

function speakerStatsOf(segments: TimelineSegment[]): TimelineSpeakerStat[] {
  const durations = new Map<string, number>()
  const firstStarts = new Map<string, number>()
  for (const seg of segments) {
    durations.set(seg.speaker, (durations.get(seg.speaker) ?? 0) + Math.max(0, seg.end - seg.start))
    const prevStart = firstStarts.get(seg.speaker)
    if (prevStart === undefined || seg.start < prevStart) {
      firstStarts.set(seg.speaker, seg.start)
    }
  }
  // 堆叠段按说话人首次出现的时间排序（行内即时间轴顺序），同一时刻再按时长降序
  return [...durations.entries()]
    .map(([speaker, duration]) => ({
      speaker,
      duration: round(duration),
      colorIndex: speakerColorIndex(speaker),
      firstStart: round(firstStarts.get(speaker) ?? 0, 3),
    }))
    .sort((a, b) => a.firstStart - b.firstStart || b.duration - a.duration)
}

/** 结果说话人差异统计（最接近参考说话人 / 重叠时长 / 纯度 / 分布） */
function diffRowsOf(
  resultSegments: TimelineSegment[],
  referenceSegments: TimelineSegment[]
): TimelineDiffRow[] {
  const speakers = [...new Set(resultSegments.map((seg) => seg.speaker))]
  return speakers
    .map((speaker) => {
      const own = resultSegments.filter((seg) => seg.speaker === speaker)
      const duration = own.reduce((sum, seg) => sum + Math.max(0, seg.end - seg.start), 0)
      const firstStart = own.reduce(
        (min, seg) => Math.min(min, seg.start),
        Number.POSITIVE_INFINITY
      )
      const distribution = new Map<string, number>()
      for (const seg of own) {
        for (const ref of referenceSegments) {
          const overlap = Math.min(seg.end, ref.end) - Math.max(seg.start, ref.start)
          if (overlap > 0) {
            distribution.set(ref.speaker, (distribution.get(ref.speaker) ?? 0) + overlap)
          }
        }
      }
      const ranked = [...distribution.entries()]
        .map(([refSpeaker, overlap]) => ({ speaker: refSpeaker, overlap: round(overlap) }))
        .sort((a, b) => b.overlap - a.overlap)
      const nearest = ranked[0] ?? null
      return {
        resultSpeaker: speaker,
        referenceSpeaker: nearest?.speaker ?? null,
        overlap: nearest?.overlap ?? 0,
        purity: duration > 0 && nearest ? Math.min(1, round(nearest.overlap / duration, 3)) : 0,
        duration: round(duration),
        firstStart: round(Number.isFinite(firstStart) ? firstStart : 0, 3),
        distribution: ranked,
      }
    })
    .sort((a, b) => b.duration - a.duration)
}

/** 参考说话人累计时长行（段内标时长，纯度恒为 1） */
function referenceDurationRow(stats: TimelineSpeakerStat[]): TimelineDurationRow {
  const parts: TimelineDurationPart[] = stats.map((item) => ({
    speaker: item.speaker,
    colorSpeaker: item.speaker,
    purity: 1,
    duration: item.duration,
  }))
  return {
    key: 'reference',
    label: '参考',
    isReference: true,
    total: round(parts.reduce((sum, part) => sum + part.duration, 0)),
    parts,
  }
}

/** 结果累计时长行（段色取最接近参考说话人，未匹配为空 → 前端灰色，段内标纯度） */
function resultDurationRow(row: TimelineResultRow, hasReference = true): TimelineDurationRow {
  // 段按时间轴顺序堆叠（说话人首次出现时间升序），不是按时长降序
  const parts: TimelineDurationPart[] = [...row.diff]
    .sort((a, b) => a.firstStart - b.firstStart || b.duration - a.duration)
    .map((item) => ({
      speaker: item.resultSpeaker,
      // 参考轨为空时（如未配置参考的 API 结果）退回说话人自身配色，避免整条灰掉无法分辨
      colorSpeaker:
        item.referenceSpeaker ?? (hasReference ? '' : item.resultSpeaker),
      purity: item.purity,
      duration: item.duration,
    }))
  return {
    key: `result:${row.paramCode || `${row.resource}:${row.resultType ?? ''}`}`,
    label: row.label,
    isReference: false,
    total: round(parts.reduce((sum, part) => sum + part.duration, 0)),
    parts,
  }
}

/** 参考参数集合 → 段（显式字段码优先，任意字段兜底，兼容不同算法参考 code） */
function extractReferenceSegments(
  params: unknown,
  codes: string[]
): TimelineSegment[] {
  if (!params || typeof params !== 'object' || Array.isArray(params)) return []
  const rec = params as Record<string, unknown>
  const picked = codes
    .map((code) => rec[code])
    .filter((value) => value !== undefined && value !== null)
  let segments = picked.flatMap((value) => parseTimelineData(unwrapReferenceValue(value)))
  if (segments.length === 0) {
    for (const [key, value] of Object.entries(rec)) {
      if (key === '__by_device__') continue
      const parsed = parseTimelineData(unwrapReferenceValue(value))
      if (parsed.length > 0) {
        segments = parsed
        break
      }
    }
  }
  // 参考段统一附加 rawSpeaker（与结果侧同口径，配色按原始说话人稳定取色）
  return segments.map((seg) => ({ ...seg, rawSpeaker: seg.rawSpeaker ?? seg.speaker }))
}

/** 多设备分组参数 → {设备键: 参考参数}（兼容 byDevice / value / 原始展平形态） */
function extractByDevice(param: unknown): Record<string, unknown> | null {
  if (!param || typeof param !== 'object') return null
  const rec = param as Record<string, unknown>
  if (rec.byDevice && typeof rec.byDevice === 'object' && !Array.isArray(rec.byDevice)) {
    return rec.byDevice as Record<string, unknown>
  }
  if (rec.value && typeof rec.value === 'object' && !Array.isArray(rec.value)) {
    return rec.value as Record<string, unknown>
  }
  const groups: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(rec)) {
    if (['code', 'type', 'label', 'value', 'segments', 'text', 'json'].includes(key)) continue
    if (value && typeof value === 'object' && !Array.isArray(value)) groups[key] = value
  }
  return Object.keys(groups).length > 0 ? groups : null
}

/** 设备键（device_id[-sn][-result_type] 或结果 ID）→ 设备 ID（前导数字） */
function deviceIdFromKey(key: string): string {
  const match = String(key).match(/^(\d+)/)
  return match ? match[1] : ''
}

const RESULT_TYPE_ORDER = ['realtime', 'final', 'recording', 'default']

function resultTypeRank(type: string | null): number {
  const index = RESULT_TYPE_ORDER.indexOf(String(type ?? '').toLowerCase())
  return index >= 0 ? index : RESULT_TYPE_ORDER.length
}

/** 设备标题：资源展示名剥掉「（实时/最终…）」或结果类型后缀 */
function deviceLabelOf(resource: string, headers: ReportResourceHeader[]): string {
  const header = headers.find((item) => String(item.key) === resource)
  const base = String(header?.label || header?.name || resource || '')
  return (
    base.replace(/[-_（(](实时|最终|录音|默认|realtime|final|recording|default)[)）]?$/i, '').trim() ||
    '默认设备'
  )
}

export function useTimelineComparison() {
  const [scale, setScale] = useState(1)
  const [selectedSpeaker, setSelectedSpeaker] = useState('全部')

  const zoom = useCallback((delta: number) => {
    setScale((prev) => Math.min(4, Math.max(0.5, round(prev + delta, 2))))
  }, [])

  const resetZoom = useCallback(() => setScale(1), [])

  /**
   * 构建对比数据。
   * @param algorithmResults 结果算法项（可含 deviceId / resultType，多设备 / 多结果类型）
   * @param referenceParams 参考参数字典（可含 __by_device__ 多设备分组）
   * @param fieldMappingRef 参考时间轴字段码（缺省时任意字段兜底解析）
   * @param resourceHeaders 资源头（提供设备 ID / 结果类型 / 展示名）
   */
  const build = useCallback(
    (
      algorithmResults: ReportAlgorithmResult[] | undefined,
      referenceParams: Record<string, ReportReferenceParam> | undefined,
      fieldMappingRef?: string[],
      resourceHeaders?: ReportResourceHeader[]
    ): TimelineComparisonResult => {
      const headers = resourceHeaders ?? []
      const headerByKey = new Map(headers.map((item) => [String(item.key), item]))

      // ---------- 参考：多设备分组（参考按设备只画一次） ----------
      const byDeviceParam = referenceParams?.__by_device__
      const byDevice = extractByDevice(byDeviceParam)
      const refCodes =
        fieldMappingRef && fieldMappingRef.length > 0
          ? fieldMappingRef
          : ['stm', 'rttm', 'stm_content', 'rttm_content']
      const referenceGroups: Array<{
        deviceKey: string
        deviceId: string
        segments: TimelineSegment[]
      }> = []
      if (byDevice) {
        for (const [deviceKey, params] of Object.entries(byDevice)) {
          const segments = extractReferenceSegments(params, refCodes)
          if (segments.length > 0) {
            referenceGroups.push({
              deviceKey,
              deviceId: deviceIdFromKey(deviceKey),
              segments,
            })
          }
        }
      }
      let flatReference = extractReferenceSegments(referenceParams, refCodes)
      if (flatReference.length === 0 && referenceGroups.length > 0) {
        flatReference = referenceGroups.flatMap((group) => group.segments)
      }

      // ---------- 结果：按设备 + 结果类型分行 ----------
      const rows: TimelineResultRow[] = []
      // 同一结果的 STM / RTTM 是同一轨的两种文本形态，段完全一致时只保留一条（避免重复行）
      const seenTracks = new Map<string, Set<string>>()
      for (const item of algorithmResults ?? []) {
        const source = item as ReportAlgorithmResult & {
          deviceId?: number | string | null
          resultType?: string | null
        }
        const segments = parseTimelineData(item.value)
        if (segments.length === 0) continue
        const resource = String(source.device ?? source.deviceId ?? '')
        const header = headerByKey.get(resource)
        const deviceId = String(source.deviceId ?? header?.id ?? '')
        const resultType = source.resultType ?? header?.result_type ?? parseResultType(resource, headers)
        const paramCode = String(item.paramCode ?? '')
        // 多轮结果字段码形如 `stm_hyp@round:2` → 行标签追加轮次，避免同名行混淆
        const roundNo = paramCode.match(/@round:(\d+)/)?.[1]
        const trackKey = `${deviceId}|${resource}|${resultType ?? ''}|${roundNo ?? ''}`
        // 毫秒精度对齐：RTTM 的 end = start + dur 有浮点尾差，直接比原值会把同一轨判成两轨
        const signature = segments
          .map((seg) => `${seg.speaker}:${seg.start.toFixed(3)}:${seg.end.toFixed(3)}`)
          .join(',')
        const seen = seenTracks.get(trackKey) ?? new Set<string>()
        if (seen.has(signature)) continue
        seen.add(signature)
        seenTracks.set(trackKey, seen)
        const typedSegments = segments.map((seg) => ({
          ...seg,
          rawSpeaker: seg.speaker,
          resource,
          deviceId,
          resultType,
        }))
        const typeLabel =
          resultType && resultType !== 'default' ? `结果 · ${resultTypeText(resultType)}` : '结果'
        rows.push({
          resource,
          label: roundNo ? `${typeLabel} · 第${roundNo}轮` : typeLabel,
          resultType: resultType ?? null,
          deviceId,
          paramCode,
          segments: typedSegments,
          speakerStats: speakerStatsOf(typedSegments),
          diff: [],
        })
      }

      // ---------- 设备分组：参考每设备一次，结果按设备展开 ----------
      const groups = new Map<string, TimelineDeviceGroup>()
      for (const row of rows) {
        const groupKey = row.deviceId || row.resource || 'default'
        let group = groups.get(groupKey)
        if (!group) {
          const referenceSegments =
            referenceGroups.find((item) => item.deviceId && item.deviceId === row.deviceId)
              ?.segments ??
            referenceGroups.find((item) => item.deviceKey === row.resource)?.segments ??
            (referenceGroups.length === 1 ? referenceGroups[0].segments : flatReference)
          group = {
            deviceId: row.deviceId,
            label: deviceLabelOf(row.resource, headers),
            referenceSegments,
            referenceSpeakerStats: speakerStatsOf(referenceSegments),
            rows: [],
            durationRows: [],
          }
          groups.set(groupKey, group)
        }
        group.rows.push(row)
      }

      const groupList = [...groups.values()]
        .map((group) => {
          group.rows.sort(
            (a, b) =>
              resultTypeRank(a.resultType) - resultTypeRank(b.resultType) ||
              a.resource.localeCompare(b.resource)
          )
          for (const row of group.rows) {
            const mapping = computeOptimalSpeakerMapping(group.referenceSegments, row.segments)
            const matched = new Set(mapping.values())
            row.segments = row.segments.map((seg) => ({
              ...seg,
              isMatch: matched.has(seg.speaker),
            }))
            row.speakerStats = speakerStatsOf(row.segments)
            row.diff = diffRowsOf(row.segments, group.referenceSegments)
          }
          // 累计时长：参考一行 + 每个结果行一行（行内按说话人堆叠）
          const hasReference = group.referenceSegments.length > 0
          group.durationRows = [
            ...(group.referenceSpeakerStats.length > 0
              ? [referenceDurationRow(group.referenceSpeakerStats)]
              : []),
            ...group.rows.map((row) => resultDurationRow(row, hasReference)),
          ]
          return group
        })
        .sort((a, b) => a.label.localeCompare(b.label))

      const resultSegments = groupList.flatMap((group) =>
        group.rows.flatMap((row) => row.segments)
      )
      let effectiveDuration = 0
      for (const seg of [...flatReference, ...resultSegments]) {
        if (Number.isFinite(seg.end)) effectiveDuration = Math.max(effectiveDuration, seg.end)
      }
      const speakers = [
        ...new Set([...flatReference, ...resultSegments].map((seg) => seg.speaker).filter(Boolean)),
      ].sort()

      return {
        referenceSegments: flatReference.map((seg) => ({ ...seg, rawSpeaker: seg.speaker })),
        resultSegments,
        effectiveDuration,
        speakers: ['全部', ...speakers],
        groups: groupList,
        referenceSpeakerStats: speakerStatsOf(flatReference),
      }
    },
    []
  )

  return { scale, zoom, resetZoom, selectedSpeaker, setSelectedSpeaker, build }
}
