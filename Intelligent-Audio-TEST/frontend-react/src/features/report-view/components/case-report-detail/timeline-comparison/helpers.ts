/**
 * 富时间轴对比面板的纯类型/常量/计算辅助（从 timeline-comparison.tsx 拆出，行为不变）。
 */
import { resultTypeText } from '@/application/report-view/result-type'
import type {
  TimelineDeviceGroup,
  TimelineDurationRow,
  TimelineResultRow,
  TimelineSegment,
} from '@/application/report-view/use-timeline-comparison'
import type { ReportAudioItem } from '@/domain/models/report'

export const ALL_RESOURCES = '__all__'
/** 参考轨道透明度（结果恒为 1，靠透明度区分参考/结果） */
export const REFERENCE_OPACITY = 0.35
/** 轨道标签列 / 行总时长列宽度（与时间刻度对齐） */
export const LABEL_COL = 'grid-cols-[5.5rem_1fr]'
export const LABEL_COL_TRAILING = 'grid-cols-[5.5rem_1fr_3rem]'

/** 会话时间轴（voice_llm API 结果里 algorithm_result.timeline 的口径） */
export interface TimelineRoundMeta {
  round_number?: number | string | null
  input_start_ms?: number | null
  input_end_ms?: number | null
  ai_start_ms?: number | null
  ai_end_ms?: number | null
  reply_latency_ms?: number | null
  mode?: string | null
  reply_deferred?: boolean | null
  is_reject?: string | boolean | null
  is_interruption?: string | boolean | null
  timing?: string | null
  type?: string | null
}

export interface SessionTimeline {
  rounds?: TimelineRoundMeta[]
  user_input_wav?: string
  ai_output_wav?: string
}

export type RoundKind = 'normal' | 'interruption' | 'reject'

export const ROUND_KIND_LABEL: Record<RoundKind, string> = {
  normal: '正常',
  interruption: '打断',
  reject: '拒识',
}

/** 轮次类型：用例参数 is_reject 优先；打断以执行实际观测的 mode 为准（用例参数兜底） */
export function roundKindOf(round: TimelineRoundMeta): RoundKind {
  if (round.is_reject === true || String(round.is_reject) === 'true') return 'reject'
  if (round.mode) return round.mode === 'interruption' ? 'interruption' : 'normal'
  if (round.is_interruption === true || String(round.is_interruption) === 'true') {
    return 'interruption'
  }
  return 'normal'
}

export function formatSeconds(value: number): string {
  return `${Number(value || 0).toFixed(2)}s`
}

/** 时间刻度步长（秒）：短时间轴 2s，长时间轴 5s */
export function tickStep(duration: number): number {
  return duration > 30 ? 5 : 2
}

/** 单个说话人音频片段播放（与参考时间段取交集） */
/** 用户输入参考音频（用例输入音频段，timelineStart/End 与结果同轴） */
export interface ReferenceAudioClip {
  start: number
  end: number
  name: string
  url?: string
}

/** 用例输入音频 → 参考段：voice_llm 会话按轮次输入窗口对齐，缺失时回退音频自带时间轴 */
export function referenceAudioClips(
  audios: ReportAudioItem[],
  rounds: TimelineRoundMeta[]
): ReferenceAudioClip[] {
  if (audios.length === 0) return []
  // play_order 排序 = 实际播放顺序（第 N 个音频对应第 N 轮输入）
  const ordered = [...audios].sort((a, b) => (a.play_order ?? 0) - (b.play_order ?? 0))
  // 会话时间轴优先：用例输入音频自带的 timelineStart/End 是连续播放排布，
  // 不包含轮次间隔；voice_llm 必须按每轮实际 input_start_ms 落位，避免第二轮起看似连续拼接。
  if (rounds.length >= ordered.length) {
    const clips: ReferenceAudioClip[] = []
    for (const [index, item] of ordered.entries()) {
      const round = rounds[index]
      const startMs = round?.input_start_ms
      if (startMs === null || startMs === undefined || !Number.isFinite(startMs)) {
        clips.length = 0
        break
      }
      const start = startMs / 1000
      const windowSeconds = Math.max(0, (round.input_end_ms ?? startMs) - startMs) / 1000
      const duration =
        Number.isFinite(item.duration) && (item.duration ?? 0) > 0
          ? Number(item.duration)
          : windowSeconds
      clips.push({
        start,
        end: start + Math.max(0.05, duration),
        name: item.audio_name ?? `音频 ${item.audio_id}`,
        url: item.url,
      })
    }
    if (clips.length === ordered.length) return clips
  }
  const hasOwnTimeline = ordered.every(
    (item) =>
      Number.isFinite(item.timelineStart) &&
      Number.isFinite(item.timelineEnd) &&
      (item.timelineEnd ?? 0) > (item.timelineStart ?? 0)
  )
  if (hasOwnTimeline) {
    return ordered.map((item) => ({
      start: Number(item.timelineStart),
      end: Number(item.timelineEnd),
      name: item.audio_name ?? `音频 ${item.audio_id}`,
      url: item.url,
    }))
  }
  return []
}

/** 兼容旧数据兜底：按说话人累计时长堆叠（无参考映射 → 灰色） */
export function fallbackDurationRows(
  referenceSegments: TimelineSegment[],
  resultSegments: TimelineSegment[]
): TimelineDurationRow[] {
  const statsOf = (segments: TimelineSegment[]) => {
    const map = new Map<string, number>()
    for (const seg of segments) {
      map.set(seg.speaker, (map.get(seg.speaker) ?? 0) + Math.max(0, seg.end - seg.start))
    }
    return [...map.entries()].map(([speaker, duration]) => ({ speaker, duration }))
  }
  const rows: TimelineDurationRow[] = []
  const referenceParts = statsOf(referenceSegments)
  if (referenceParts.length > 0) {
    rows.push({
      key: 'reference',
      label: '参考',
      isReference: true,
      total: referenceParts.reduce((sum, part) => sum + part.duration, 0),
      parts: referenceParts.map((part) => ({
        ...part,
        colorSpeaker: part.speaker,
        purity: 1,
      })),
    })
  }
  const resultParts = statsOf(resultSegments)
  if (resultParts.length > 0) {
    rows.push({
      key: 'result',
      label: '结果',
      isReference: false,
      total: resultParts.reduce((sum, part) => sum + part.duration, 0),
      parts: resultParts.map((part) => ({ ...part, colorSpeaker: '', purity: 0 })),
    })
  }
  return rows
}

/** 结果行 → 结果类型 / 轮次短标签（多轮优先显示「第N轮」） */
export function sourceTypeLabel(row: TimelineResultRow): string {
  const roundNo = row.paramCode?.match(/@round:(\d+)/)?.[1]
  if (roundNo) return `第${roundNo}轮`
  const type = row.resultType
  return type && type !== 'default' ? resultTypeText(type) : '结果'
}

/** 轨道标签：多设备时带设备名前缀（pura90-实时 / 第1轮） */
export function laneLabel(group: TimelineDeviceGroup, row: TimelineResultRow, multiple: boolean): string {
  const type = sourceTypeLabel(row)
  if (!multiple || !group.label) return type
  return `${group.label}-${type}`
}

