/**
 * 富时间轴对比面板（报告详情 / 执行详情复用）。
 *
 * 能力：
 * - 时间轴 · 说话人优先：每个说话人一节 = 参考轨（半透明）+ 每设备×结果类型一条轨，
 *   共用真实时间尺（底部刻度 + 竖向网格）。
 * - 多设备 / 多结果类型 / 多轮：轨道标签带设备与轮次，参考每设备只画一次。
 * - 各说话人累计时长：行 = 来源，段 = 说话人（参考标时长、结果标重叠纯度）。
 * - 结果说话人差异：按「设备 · 结果类型」分组，含重叠分布与纯度条。
 * - 音频按说话人分轨：与参考时间段取交集，点击播放参考音频片段。
 */
import { Minus, Pause, Play, Plus, RotateCcw } from 'lucide-react'
import { Fragment, useEffect, useMemo, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { resultTypeText } from '@/application/report-view/result-type'
import {
  intersectRanges,
  speakerColor,
  useTimelineComparison,
  type TimelineDeviceGroup,
  type TimelineDiffRow,
  type TimelineDurationRow,
  type TimelineResultRow,
  type TimelineSegment,
} from '@/application/report-view/use-timeline-comparison'
import type {
  ReportAudioItem,
  ReportCaseItem,
  ReportDetailData,
} from '@/domain/models/report'
import { request } from '@/infrastructure/api/client'
import { resolvePlayableUrl } from '@/infrastructure/api/audio-playable-url'

import { resourceColumnLabel } from './case-report-utils'
import type { AudioItemMeta } from './audio-player-modal'

const ALL_RESOURCES = '__all__'
/** 参考轨道透明度（结果恒为 1，靠透明度区分参考/结果） */
const REFERENCE_OPACITY = 0.35
/** 轨道标签列 / 行总时长列宽度（与时间刻度对齐） */
const LABEL_COL = 'grid-cols-[5.5rem_1fr]'
const LABEL_COL_TRAILING = 'grid-cols-[5.5rem_1fr_3rem]'

/** 会话时间轴（voice_llm API 结果里 algorithm_result.timeline 的口径） */
interface TimelineRoundMeta {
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

interface SessionTimeline {
  rounds?: TimelineRoundMeta[]
  user_input_wav?: string
  ai_output_wav?: string
}

type RoundKind = 'normal' | 'interruption' | 'reject'

const ROUND_KIND_LABEL: Record<RoundKind, string> = {
  normal: '正常',
  interruption: '打断',
  reject: '拒识',
}

/** 轮次类型：用例参数 is_reject 优先；打断以执行实际观测的 mode 为准（用例参数兜底） */
function roundKindOf(round: TimelineRoundMeta): RoundKind {
  if (round.is_reject === true || String(round.is_reject) === 'true') return 'reject'
  if (round.mode) return round.mode === 'interruption' ? 'interruption' : 'normal'
  if (round.is_interruption === true || String(round.is_interruption) === 'true') {
    return 'interruption'
  }
  return 'normal'
}

/** 全局唯一播放器：同一时刻只播一段，切换段时先停上一段 */
let activeSegmentAudio: HTMLAudioElement | null = null

/** oss://case_result/... → 网关签名播放地址（浏览器可直接流式播放） */
export async function resolveOssPlayable(url: string): Promise<string> {
  if (!/^oss:\/\//i.test(url)) return resolvePlayableUrl(url)
  // 必须带 oss:// 一起下发：下载端点按「scheme 后首段」判分类，
  // 剥掉后 case_result/... 会被当成 audios 分类（oss://audios/case_result/...）→ NoSuchKey 500
  const data = await request<{ url?: string }>('GET', '/audios/stream-by-path', undefined, {
    params: { path: url },
  })
  const signed = data?.url
  return signed ? resolvePlayableUrl(signed) : ''
}

/** 播放某个音频的 [start, end] 区间（秒） */
async function playAudioRange(url: string, start: number, end: number): Promise<void> {
  let src = ''
  try {
    src = await resolveOssPlayable(String(url))
  } catch {
    return
  }
  if (!src) return
  activeSegmentAudio?.pause()
  const el = new Audio()
  activeSegmentAudio = el
  el.src = src
  await new Promise<void>((resolve) => {
    if (el.readyState >= 1) return resolve()
    el.addEventListener('loadedmetadata', () => resolve(), { once: true })
    el.addEventListener('error', () => resolve(), { once: true })
  })
  try {
    el.currentTime = Math.max(0, start)
    await el.play()
    await new Promise<void>((resolve) => {
      const finish = () => {
        window.clearTimeout(timer)
        el.removeEventListener('timeupdate', onTime)
        el.pause()
        resolve()
      }
      const onTime = () => {
        if (el.currentTime >= end) finish()
      }
      const timer = window.setTimeout(finish, Math.max(400, (end - start) * 1000 + 600))
      el.addEventListener('timeupdate', onTime)
    })
  } catch {
    // 播放失败（自动播放策略 / 音频不可达）时静默降级，不影响读数
  }
}

interface TimelineComparisonProps {
  caseItem: ReportCaseItem
  report: ReportDetailData
  /** 点击色条时的播放承载（交给统一播放器弹窗；缺省时内部静默播放该段） */
  onPlayAudio?: (audio: AudioItemMeta) => void
}

/** 色条点击 → 待播放的音频片段（start/end 为媒体内偏移，秒） */
interface SegmentPlayPayload {
  url: string
  start: number
  end: number
  name: string
  kind: 'result' | 'reference'
}

type SegmentPlayHandler = (payload: SegmentPlayPayload) => void

function formatSeconds(value: number): string {
  return `${Number(value || 0).toFixed(2)}s`
}

/** 时间刻度步长（秒）：短时间轴 2s，长时间轴 5s */
function tickStep(duration: number): number {
  return duration > 30 ? 5 : 2
}

/** 单个说话人音频片段播放（与参考时间段取交集） */
function SpeakerPlayButton({
  ranges,
  audio,
}: {
  ranges: Array<{ start: number; end: number }>
  audio?: ReportAudioItem
}) {
  const [playing, setPlaying] = useState(false)
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const stopRef = useRef(false)

  useEffect(
    () => () => {
      stopRef.current = true
      audioRef.current?.pause()
    },
    []
  )

  if (!audio?.url || ranges.length === 0) return null

  const toggle = async () => {
    if (playing) {
      stopRef.current = true
      audioRef.current?.pause()
      setPlaying(false)
      return
    }
    const src = await resolvePlayableUrl(String(audio.url))
    if (!src) return
    const el = audioRef.current ?? new Audio()
    audioRef.current = el
    if (el.src !== src) el.src = src
    // 段起始时间是时间轴口径；音频可能从 timelineStart 开始 → 换算成音频内偏移
    const offset = Number(audio.timelineStart ?? 0) || 0
    stopRef.current = false
    setPlaying(true)
    for (const range of ranges) {
      if (stopRef.current) break
      const start = Math.max(0, range.start - offset)
      const end = Math.max(start + 0.05, range.end - offset)
      try {
        if (el.readyState < 1) {
          await new Promise<void>((resolve) => {
            el.addEventListener('loadedmetadata', () => resolve(), { once: true })
            el.addEventListener('error', () => resolve(), { once: true })
          })
        }
        if (stopRef.current) break
        el.currentTime = start
        await el.play()
        await new Promise<void>((resolve) => {
          const finish = () => {
            window.clearTimeout(timer)
            el.removeEventListener('timeupdate', onTime)
            el.pause()
            resolve()
          }
          const onTime = () => {
            if (stopRef.current || el.currentTime >= end) finish()
          }
          const timer = window.setTimeout(finish, Math.max(400, (end - start) * 1000 + 600))
          el.addEventListener('timeupdate', onTime)
        })
      } catch {
        break
      }
    }
    setPlaying(false)
  }

  return (
    <Button
      type='button'
      variant={playing ? 'secondary' : 'outline'}
      size='sm'
      className='h-6 gap-1 px-2 text-xs'
      onClick={() => void toggle()}
      title='播放该说话人的参考音频片段（与参考时间段取交集）'
    >
      {playing ? <Pause className='size-3' /> : <Play className='size-3' />}
      分轨
    </Button>
  )
}

/** 共用时间刻度（与轨道同宽，0 → 总时长），让每行段的横向位置可读数 */
function TimeRuler({
  duration,
  trailing = false,
}: {
  duration: number
  trailing?: boolean
}) {
  const step = tickStep(duration)
  const ticks: number[] = []
  for (let t = 0; t <= duration + 0.001; t += step) ticks.push(t)
  if (ticks.length > 0 && ticks[ticks.length - 1] < duration - 0.05) ticks.push(duration)
  return (
    <div
      className={`grid ${trailing ? LABEL_COL_TRAILING : LABEL_COL} items-center gap-2`}
      data-testid='timeline-ruler'
    >
      <span />
      <div className='relative h-4 border-b border-border/60'>
        {ticks.map((tick, index) => {
          const left = duration > 0 ? (tick / duration) * 100 : 0
          const isLast = tick >= duration - 0.001
          const transform = index === 0 ? 'none' : isLast ? 'translateX(-100%)' : 'translateX(-50%)'
          return (
            <span
              key={tick}
              className='absolute top-0 text-[10px] tabular-nums text-muted-foreground'
              style={{ left: `${left}%`, transform }}
            >
              {Math.round(tick)}s
            </span>
          )
        })}
      </div>
      {trailing && <span />}
    </div>
  )
}

/** 轮次条带：底色 = 轮次类型（正常 / 打断 / 拒识），标注每轮窗口与回复延迟 */
function RoundBands({
  timeline,
  duration,
}: {
  timeline?: SessionTimeline
  duration: number
}) {
  const rounds = timeline?.rounds ?? []
  if (rounds.length === 0) return null
  // 轮次边界 = 下一轮开始（会话连续口径）：第 N 轮结束于第 N+1 轮的 input_start，
  // 末轮结束于整段会话（AI 结束 / 输入结束取最大）
  const sessionEndMs = rounds.reduce(
    (max, round) =>
      Math.max(max, round.ai_end_ms ?? 0, round.input_end_ms ?? 0, round.input_start_ms ?? 0),
    0
  )
  const bg: Record<RoundKind, string> = {
    normal: 'bg-muted/45',
    interruption: 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-200',
    reject: 'bg-blue-100 text-blue-900 dark:bg-blue-500/20 dark:text-blue-200',
  }
  return (
    <div className={`grid ${LABEL_COL} items-center gap-2`}>
      <span className='text-right text-[10px] text-muted-foreground'>轮次</span>
      <div className='relative h-5 overflow-hidden rounded bg-muted/20'>
        {rounds.map((round, index) => {
          const startMs = round.input_start_ms ?? 0
          const nextStartMs = rounds[index + 1]?.input_start_ms
          const endMs = Math.max(startMs + 1, nextStartMs ?? sessionEndMs)
          const start = startMs / 1000
          const end = endMs / 1000
          const kind = roundKindOf(round)
          const left = duration > 0 ? (start / duration) * 100 : 0
          const width = duration > 0 ? ((end - start) / duration) * 100 : 0
          const latency = round.reply_latency_ms
          const tip =
            `第${round.round_number ?? index + 1}轮 · ${ROUND_KIND_LABEL[kind]}` +
            ` · ${formatSeconds(start)}–${formatSeconds(end)}` +
            (latency === null || latency === undefined
              ? ''
              : latency < 0
                ? ` · 跨轮延迟 ${(latency / 1000).toFixed(2)}s`
                : ` · 回复延迟 ${(latency / 1000).toFixed(2)}s`) +
            (round.reply_deferred ? ' · 本轮无回复' : '')
          return (
            <Tooltip key={`${round.round_number ?? index}`}>
              <TooltipTrigger
                render={
                  <div
                    className={`absolute top-0 flex h-full items-center overflow-hidden border-r border-background/60 px-1 text-[9px] last:border-r-0 ${bg[kind]}`}
                    style={{ left: `${left}%`, width: `${width}%` }}
                    aria-label={tip}
                  >
                    <span className='truncate'>
                      {`第${round.round_number ?? index + 1}轮 · ${ROUND_KIND_LABEL[kind]}`}
                    </span>
                  </div>
                }
              />
              <TooltipContent>{tip}</TooltipContent>
            </Tooltip>
          )
        })}
      </div>
    </div>
  )
}

/** 轮次类型小标签（正常 / 打断 / 拒识） */
function roundKindChip(kind: RoundKind) {
  const styles: Record<RoundKind, string> = {
    normal: 'bg-muted text-muted-foreground',
    interruption: 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-200',
    reject: 'bg-blue-100 text-blue-900 dark:bg-blue-500/20 dark:text-blue-200',
  }
  return (
    <span
      className={`inline-flex shrink-0 items-center rounded px-1.5 py-0.5 text-[10px] leading-none ${styles[kind]}`}
    >
      {ROUND_KIND_LABEL[kind]}
    </span>
  )
}

/** 用户输入参考音频（用例输入音频段，timelineStart/End 与结果同轴） */
interface ReferenceAudioClip {
  start: number
  end: number
  name: string
  url?: string
}

/** 用例输入音频 → 参考段：voice_llm 会话按轮次输入窗口对齐，缺失时回退音频自带时间轴 */
function referenceAudioClips(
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

/** voice_llm 整段拼接：轮次条带 + 参考输入音频轨 + 一条 user 轨 + 一条 ai 轨（同一会话时间轴） */
function VoiceWholeView({
  group,
  timeline,
  duration,
  selectedSpeaker,
  resolveAudio,
  audios,
  onPlaySegment,
}: {
  group: TimelineDeviceGroup
  timeline?: SessionTimeline
  duration: number
  selectedSpeaker: string
  resolveAudio: (row: TimelineResultRow, speaker: string) => string | undefined
  audios: ReportAudioItem[]
  onPlaySegment?: SegmentPlayHandler
}) {
  const speakers = [
    ...new Set(group.rows.flatMap((row) => row.speakerStats.map((item) => item.speaker))),
  ].filter((speaker) => selectedSpeaker === '全部' || speaker === selectedSpeaker)
  // 参考轨 = 用例输入音频（用户输入参考），轴长取结果与输入音频的较大者（末尾静音可能未识别）
  const clips = referenceAudioClips(audios, timeline?.rounds ?? [])
  const span = clips.reduce((max, clip) => Math.max(max, clip.end), duration)
  const clipSegments: TimelineSegment[] = clips.map((clip) => ({
    speaker: 'user',
    rawSpeaker: 'user',
    start: clip.start,
    end: clip.end,
    text: clip.name,
  }))

  return (
    <div className='space-y-2'>
      <RoundBands timeline={timeline} duration={span} />
      <TimeRuler duration={span} />
      {clipSegments.length > 0 && (
        <LaneRow
          label='参考 · user'
          segments={clipSegments}
          duration={span}
          opacity={REFERENCE_OPACITY}
          audioKind='reference'
          onPlaySegment={onPlaySegment}
          audioRange={(_, index) => {
            const clip = clips[index]
            if (!clip?.url) return undefined
            // 每个参考段对应一个独立输入音频文件，整段播放（无段内偏移）
            return { url: clip.url, start: 0, end: Math.max(0.05, clip.end - clip.start) }
          }}
        />
      )}
      {speakers.map((speaker) => {
        const segments = group.rows
          .flatMap((row) => row.segments.filter((seg) => seg.speaker === speaker))
          .sort((a, b) => a.start - b.start)
        const row = group.rows.find((item) =>
          item.segments.some((seg) => seg.speaker === speaker)
        )
        return (
          <LaneRow
            key={speaker}
            label={`结果 · ${speaker}`}
            segments={segments}
            duration={span}
            opacity={1}
            audio={row ? resolveAudio(row, speaker) : undefined}
            onPlaySegment={onPlaySegment}
          />
        )
      })}
      <TimeRuler duration={span} />
    </div>
  )
}

/** 单条轨道（参考 / 某个结果类型） */
function LaneRow({
  label,
  segments,
  duration,
  opacity,
  audio,
  audioRange,
  audioKind = 'result',
  onPlaySegment,
}: {
  label: string
  segments: TimelineSegment[]
  duration: number
  opacity: number
  /** 该轨对应音频地址；提供时点击色块播放该段时间 */
  audio?: string
  /** 按段指定音频与播放区间（如参考轨 = 每段一个输入音频文件），优先于 audio */
  audioRange?: (
    seg: TimelineSegment,
    index: number
  ) => { url?: string; start: number; end: number } | undefined
  /** 该轨音频类型（播放器弹窗标题：结果音频 / 参考音频） */
  audioKind?: 'result' | 'reference'
  /** 点击色块播放（交给统一播放器弹窗）；缺省内部静默播放 */
  onPlaySegment?: SegmentPlayHandler
}) {
  return (
    <div className={`grid ${LABEL_COL} items-center gap-2`}>
      <span className='truncate text-right text-[11px] text-muted-foreground' title={label}>
        {label}
      </span>
      <SegmentLane
        segments={segments}
        duration={duration}
        opacity={opacity}
        audio={audio}
        audioRange={audioRange}
        onPlay={(seg, url, range) =>
          onPlaySegment?.({
            url,
            start: range.start,
            end: range.end,
            name: seg.text || `${label} ${formatSeconds(seg.start)} - ${formatSeconds(seg.end)}`,
            kind: audioKind,
          })
        }
        hasPlayHandler={Boolean(onPlaySegment)}
      />
    </div>
  )
}

/** 段轨道（百分比定位；参考/结果按透明度区分，段内标说话人，点击色块播放该段） */
function SegmentLane({
  segments,
  duration,
  opacity,
  audio,
  audioRange,
  onPlay,
  hasPlayHandler = false,
}: {
  segments: TimelineSegment[]
  duration: number
  opacity: number
  audio?: string
  /** 按段指定音频与播放区间（优先于 audio） */
  audioRange?: (
    seg: TimelineSegment,
    index: number
  ) => { url?: string; start: number; end: number } | undefined
  /** 点击色块的播放回调（带上解析出的音频地址与媒体内区间） */
  onPlay?: (
    seg: TimelineSegment,
    url: string,
    range: { start: number; end: number }
  ) => void
  /** 外部是否接管播放（true → 走 onPlay，false → 内部静默播放） */
  hasPlayHandler?: boolean
}) {
  return (
    <div className='relative h-6 flex-1 overflow-hidden rounded-md bg-muted/40'>
      {segments.map((seg, index) => {
        const left = duration > 0 ? (seg.start / duration) * 100 : 0
        const widthPct = duration > 0 ? ((seg.end - seg.start) / duration) * 100 : 0
        const clip = audioRange?.(seg, index)
        const url = clip?.url ?? audio
        const range = clip ? { start: clip.start, end: clip.end } : { start: seg.start, end: seg.end }
        const title = `${seg.speaker} ${formatSeconds(seg.start)} - ${formatSeconds(seg.end)}${
          seg.text ? ` ${seg.text}` : ''
        }${url ? ' · 点击播放该段音频' : ''}`
        const style = {
          left: `${left}%`,
          width: `${Math.max(0.4, widthPct)}%`,
          backgroundColor: speakerColor(seg.rawSpeaker ?? seg.speaker),
          opacity,
          outline: seg.isMatch ? `1px solid ${speakerColor(seg.rawSpeaker ?? seg.speaker)}` : undefined,
        }
        const key = `${seg.speaker}-${seg.start}-${index}`
        if (!url) {
          return (
            <Tooltip key={key}>
              <TooltipTrigger
                render={
                  <div
                    className='absolute top-1 flex h-4 items-center overflow-hidden rounded-full px-1.5 text-[9px] leading-none text-white'
                    style={style}
                    aria-label={title}
                  >
                    {widthPct >= 7 && <span className='truncate'>{seg.speaker}</span>}
                  </div>
                }
              />
              <TooltipContent>{title}</TooltipContent>
            </Tooltip>
          )
        }
        return (
          <Tooltip key={key}>
            <TooltipTrigger
              render={
                <button
                  type='button'
                  className='absolute top-1 flex h-4 cursor-pointer items-center overflow-hidden rounded-full px-1.5 text-[9px] leading-none text-white transition-shadow hover:ring-2 hover:ring-foreground/30'
                  style={style}
                  aria-label={title}
                  onClick={() => {
                    if (hasPlayHandler && onPlay) {
                      onPlay(seg, url, range)
                      return
                    }
                    void playAudioRange(url, range.start, range.end)
                  }}
                >
                  {widthPct >= 7 && <span className='truncate'>{seg.speaker}</span>}
                </button>
              }
            />
            <TooltipContent>{title}</TooltipContent>
          </Tooltip>
        )
      })}
    </div>
  )
}

/** 各说话人累计时长：行 = 来源，段 = 说话人（参考标时长、结果标纯度） */
function DurationSummary({ rows, max }: { rows: TimelineDurationRow[]; max: number }) {
  if (rows.length === 0) return null
  const speakers = [
    ...new Set(
      rows.flatMap((row) => row.parts.map((part) => part.colorSpeaker || part.speaker)).filter(Boolean)
    ),
  ]
  return (
    <div className='space-y-1.5'>
      <div className='flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground'>
        {speakers.map((speaker) => (
          <span key={speaker} className='inline-flex items-center gap-1'>
            <i
              className='inline-block size-2 rounded-full'
              style={{ backgroundColor: speakerColor(speaker) }}
            />
            匹配到{speaker}
          </span>
        ))}
        <span className='inline-flex items-center gap-1'>
          <i className='inline-block h-2 w-3.5 rounded-sm bg-[var(--chart-other,#9ca3af)]' />
          未匹配
        </span>
      </div>
      {rows.map((row) => {
        let cursor = 0
        return (
          <div key={row.key} className={`grid ${LABEL_COL_TRAILING} items-center gap-2`}>
            <span className='truncate text-right text-[11px] text-muted-foreground' title={row.label}>
              {row.label}
            </span>
            <div className='relative h-6'>
              {row.parts.map((part, index) => {
                const left = max > 0 ? (cursor / max) * 100 : 0
                const width = max > 0 ? (part.duration / max) * 100 : 0
                cursor += part.duration
                const matched = row.isReference || part.purity > 0
                const text = row.isReference
                  ? `${part.speaker} ${formatSeconds(part.duration)}`
                  : matched && part.colorSpeaker
                    ? `${part.speaker} ${Math.round(part.purity * 100)}%`
                    : part.speaker
                return (
                  <div
                    key={`${part.speaker}-${index}`}
                    className='absolute top-0 flex h-6 items-center overflow-hidden rounded-full px-2 text-[10.5px] leading-none'
                    style={{
                      left: `${left}%`,
                      width: `${Math.max(0.6, width)}%`,
                      backgroundColor: part.colorSpeaker
                        ? speakerColor(part.colorSpeaker)
                        : 'var(--chart-other, #9ca3af)',
                      opacity: row.isReference ? REFERENCE_OPACITY : 1,
                      color: row.isReference ? 'var(--foreground)' : '#fff',
                    }}
                    title={`${part.speaker} ${formatSeconds(part.duration)}${
                      matched && !row.isReference ? ` · 重叠纯度 ${Math.round(part.purity * 100)}%` : ''
                    }`}
                  >
                    <span className='truncate'>{text}</span>
                  </div>
                )
              })}
            </div>
            <span className='text-right text-[11px] tabular-nums text-muted-foreground'>
              {formatSeconds(row.total)}
            </span>
          </div>
        )
      })}
      <TimeRuler duration={max} trailing />
    </div>
  )
}

/** 结果说话人差异表（按「设备 · 结果类型 / 轮次」分组） */
function DiffTables({
  items,
}: {
  items: Array<{ key: string; label: string; rows: TimelineDiffRow[] }>
}) {
  if (items.length === 0) return null
  return (
    <div className='overflow-x-auto rounded border'>
      <table className='w-full text-xs'>
        <thead className='text-muted-foreground'>
          <tr className='border-b'>
            <th className='px-2 py-1 text-left font-medium'>结果说话人</th>
            <th className='px-2 py-1 text-right font-medium'>累计时长</th>
            <th className='px-2 py-1 text-left font-medium'>最接近参考说话人</th>
            <th className='px-2 py-1 text-right font-medium'>重叠时长</th>
            <th className='px-2 py-1 text-right font-medium'>重叠纯度</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <Fragment key={item.key}>
              <tr className='bg-muted/40'>
                <td className='px-2 py-1 text-xs font-medium' colSpan={5}>
                  {item.label}
                </td>
              </tr>
              {item.rows.map((row) => {
                const purity = Math.round(row.purity * 100)
                return (
                  <tr key={`${item.key}-${row.resultSpeaker}`} className='border-b last:border-b-0'>
                    <td className='px-2 py-1'>
                      <span className='inline-flex items-center gap-1'>
                        <i
                          className='inline-block size-2 rounded-full'
                          style={{ backgroundColor: speakerColor(row.resultSpeaker) }}
                        />
                        {row.resultSpeaker}
                      </span>
                    </td>
                    <td className='px-2 py-1 text-right tabular-nums'>
                      {formatSeconds(row.duration)}
                    </td>
                    <td className='px-2 py-1'>
                      <div>{row.referenceSpeaker ?? '未匹配'}</div>
                      {row.distribution.length > 1 && (
                        <div className='text-[10px] text-muted-foreground'>
                          重叠分布：
                          {row.distribution
                            .map(
                              (part) =>
                                `${part.speaker} ${Math.round(
                                  (part.overlap / Math.max(row.duration, 0.001)) * 100
                                )}%`
                            )
                            .join(' / ')}
                        </div>
                      )}
                    </td>
                    <td className='px-2 py-1 text-right tabular-nums'>
                      {formatSeconds(row.overlap)}
                    </td>
                    <td className='px-2 py-1 text-right tabular-nums'>
                      <span className='inline-flex items-center justify-end gap-1.5'>
                        {purity}%
                        <span className='inline-block h-1.5 w-16 overflow-hidden rounded-full bg-muted'>
                          <i
                            className='block h-full rounded-full'
                            style={{
                              width: `${purity}%`,
                              backgroundColor: speakerColor(row.resultSpeaker),
                            }}
                          />
                        </span>
                      </span>
                    </td>
                  </tr>
                )
              })}
            </Fragment>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** 兼容旧数据兜底：按说话人累计时长堆叠（无参考映射 → 灰色） */
function fallbackDurationRows(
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
function sourceTypeLabel(row: TimelineResultRow): string {
  const roundNo = row.paramCode?.match(/@round:(\d+)/)?.[1]
  if (roundNo) return `第${roundNo}轮`
  const type = row.resultType
  return type && type !== 'default' ? resultTypeText(type) : '结果'
}

/** 轨道标签：多设备时带设备名前缀（pura90-实时 / 第1轮） */
function laneLabel(group: TimelineDeviceGroup, row: TimelineResultRow, multiple: boolean): string {
  const type = sourceTypeLabel(row)
  if (!multiple || !group.label) return type
  return `${group.label}-${type}`
}

export function TimelineComparison({ caseItem, report, onPlayAudio }: TimelineComparisonProps) {
  const { scale, zoom, resetZoom, selectedSpeaker, setSelectedSpeaker, build } =
    useTimelineComparison()
  const [resource, setResource] = useState(ALL_RESOURCES)

  const headers = report.summary?.resource_headers ?? []
  const fieldMappingRef = report.summary?.field_mappings?.[0]?.algorithmType?.reference

  const timeline = useMemo(
    () =>
      build(
        caseItem.algorithmResults ?? [],
        caseItem.referenceParams,
        fieldMappingRef,
        headers
      ),
    [build, caseItem.algorithmResults, caseItem.referenceParams, fieldMappingRef, headers]
  )

  // 兼容旧数据：无 groups 时按参考/结果平铺兜底成单组
  const groups = useMemo<TimelineDeviceGroup[]>(() => {
    if (timeline.groups && timeline.groups.length > 0) return timeline.groups
    if (timeline.referenceSegments.length === 0 && timeline.resultSegments.length === 0) return []
    return [
      {
        deviceId: '',
        label: '',
        referenceSegments: timeline.referenceSegments,
        referenceSpeakerStats: timeline.referenceSpeakerStats ?? [],
        rows: [
          {
            resource: '',
            label: '结果',
            resultType: null,
            deviceId: '',
            segments: timeline.resultSegments,
            speakerStats: [],
            diff: [],
          },
        ],
        durationRows: fallbackDurationRows(
          timeline.referenceSegments,
          timeline.resultSegments
        ),
      },
    ]
  }, [timeline])

  const resourceKeys = useMemo(
    () =>
      [...new Set(groups.flatMap((group) => group.rows.map((row) => row.resource)).filter(Boolean))],
    [groups]
  )

  const visibleGroups = useMemo(
    () =>
      groups
        .map((group) => ({
          ...group,
          rows: group.rows.filter(
            (row) => resource === ALL_RESOURCES || row.resource === resource
          ),
        }))
        .filter((group) => group.rows.length > 0),
    [groups, resource]
  )

  const multipleDevices = visibleGroups.length > 1
  const duration = timeline.effectiveDuration

  // 累计时长行：参考（每设备一行）+ 每条结果行（标签带设备 / 轮次）
  const durationRows = useMemo(() => {
    return visibleGroups.flatMap((group) => {
      const referenceRow = group.durationRows.find((row) => row.isReference)
      const rows: TimelineDurationRow[] = []
      if (referenceRow && group.referenceSegments.length > 0) {
        rows.push({
          ...referenceRow,
          key: `${group.deviceId || group.label}-reference`,
          label: multipleDevices && group.label ? `参考 · ${group.label}` : '参考',
        })
      }
      group.rows.forEach((row) => {
        const matched = group.durationRows.find(
          (item) =>
            !item.isReference &&
            item.key === `result:${row.paramCode || `${row.resource}:${row.resultType ?? ''}`}`
        )
        if (matched) {
          rows.push({ ...matched, key: `${group.deviceId || group.label}-${matched.key}`, label: laneLabel(group, row, multipleDevices) })
        }
      })
      return rows
    })
  }, [visibleGroups, multipleDevices])

  const durationMax = useMemo(
    () => Math.max(0.001, ...durationRows.map((row) => row.total)),
    [durationRows]
  )

  const diffItems = useMemo(
    () =>
      visibleGroups.flatMap((group) =>
        group.rows.map((row) => ({
          key: `${group.deviceId || group.label}-${row.resource}-${row.resultType ?? ''}-${row.paramCode ?? ''}`,
          label: laneLabel(group, row, multipleDevices),
          rows: row.diff,
        }))
      ),
    [visibleGroups, multipleDevices]
  )

  // 结果音频索引：timeline（会话双轨）/ 每轮 wav / 录音兜底，供点击色块播放
  const audioSources = useMemo(() => {
    const timelineByDevice = new Map<string, SessionTimeline>()
    const roundWavs = new Map<string, string>()
    let fallback = ''
    for (const item of caseItem.algorithmResults ?? []) {
      const code = String(item.paramCode ?? '')
      const value = item.value
      const device = String(item.device ?? '')
      if (code === 'timeline' && value && typeof value === 'object' && !Array.isArray(value)) {
        timelineByDevice.set(device, value as SessionTimeline)
        continue
      }
      if (typeof value !== 'string' || !value) continue
      if (/^(user_wav|ai_wav)@round:\d+$/.test(code)) {
        roundWavs.set(`${device}|${code}`, value)
      } else if (code === 'record_file' || code === 'wav_path') {
        fallback = value
      }
    }
    return { timelineByDevice, roundWavs, fallback }
  }, [caseItem.algorithmResults])

  /** 段 → 音频地址：API 用会话双轨 wav，E2E 用该轮 wav，其余退回录音文件 */
  const resolveLaneAudio = (
    row: TimelineResultRow,
    speaker: string
  ): string | undefined => {
    const timeline =
      audioSources.timelineByDevice.get(row.resource) ??
      audioSources.timelineByDevice.get(String(row.deviceId))
    const lower = speaker.toLowerCase()
    const kind = lower.includes('ai') ? 'ai' : lower.includes('user') ? 'user' : ''
    if (timeline && kind) {
      const url = kind === 'ai' ? timeline.ai_output_wav : timeline.user_input_wav
      if (url) return url
    }
    const roundNo = row.paramCode?.match(/@round:(\d+)/)?.[1]
    if (roundNo && kind) {
      const hit = audioSources.roundWavs.get(`${row.resource}|${kind}_wav@round:${roundNo}`)
      if (hit) return hit
    }
    return audioSources.fallback || undefined
  }

  const groupTimeline = (group: TimelineDeviceGroup) =>
    audioSources.timelineByDevice.get(group.rows[0]?.resource ?? '') ??
    audioSources.timelineByDevice.get(String(group.deviceId))

  /** 色条点击：交给统一播放器弹窗（带片段起止）；未提供承载时退回内部静默播放 */
  const playSegment = (payload: SegmentPlayPayload) => {
    if (!onPlayAudio) {
      void playAudioRange(payload.url, payload.start, payload.end)
      return
    }
    const isOss = /^oss:\/\//i.test(payload.url)
    onPlayAudio({
      audio_id: payload.url,
      audio_name: payload.name,
      audio_type: payload.kind,
      // oss:// 走 path（弹窗内部 stream-by-path 取流），其余走 url（token 相对地址/绝对地址）
      url: isOss ? undefined : payload.url,
      path: isOss ? payload.url : undefined,
      segmentStart: payload.start,
      segmentEnd: payload.end,
    })
  }

  // voice_llm：整段拼接（会话连续时间轴）；无 timeline 时退回按行分轨
  const isVoice = String(caseItem.algorithmType ?? '') === 'voice_llm'

  const audio = caseItem.audios?.find((item) => item.url) ?? caseItem.audios?.[0]

  return (
    <div className='space-y-3'>
      <div className='flex flex-wrap items-center gap-2'>
        <p className='text-sm font-semibold'>时间轴对比</p>
        <Select value={resource} onValueChange={(value) => setResource(value ?? ALL_RESOURCES)}>
          <SelectTrigger className='h-8 w-44'>
            <SelectValue>
              {resource === ALL_RESOURCES
                ? '全部资源'
                : resourceColumnLabel(resource, headers, resourceKeys)}
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL_RESOURCES}>全部资源</SelectItem>
            {resourceKeys.map((key) => (
              <SelectItem key={key} value={key}>
                {resourceColumnLabel(key, headers, resourceKeys)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select value={selectedSpeaker} onValueChange={(value) => setSelectedSpeaker(value ?? '全部')}>
          <SelectTrigger className='h-8 w-36'>
            <SelectValue>
              {selectedSpeaker === '全部' ? '全部说话人' : selectedSpeaker}
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            {timeline.speakers.map((speaker) => (
              <SelectItem key={speaker} value={speaker}>
                {speaker === '全部' ? '全部说话人' : speaker}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <div className='ml-auto flex items-center gap-1'>
          <Button type='button' size='icon' variant='outline' className='size-7' onClick={() => zoom(-0.25)}>
            <Minus className='size-3' />
          </Button>
          <span className='w-10 text-center text-xs tabular-nums'>{scale}x</span>
          <Button type='button' size='icon' variant='outline' className='size-7' onClick={() => zoom(0.25)}>
            <Plus className='size-3' />
          </Button>
          <Button type='button' size='icon' variant='outline' className='size-7' onClick={resetZoom}>
            <RotateCcw className='size-3' />
          </Button>
        </div>
      </div>

      {visibleGroups.length === 0 && (
        <p className='text-sm text-muted-foreground'>暂无时间轴数据</p>
      )}

      {/* ① 时间轴 · 说话人优先 */}
      {visibleGroups.length > 0 && (
        <section className='space-y-2 rounded-md border p-3'>
          <div className='flex flex-wrap items-baseline justify-between gap-2'>
            <p className='text-sm font-medium'>时间轴 · 说话人优先</p>
            <span className='text-[11px] text-muted-foreground'>
              {isVoice
                ? '轮次底色 = 正常/打断/拒识 · 参考轨 = 用例输入音频 · 色块可点击播放'
                : '每个说话人 1 条参考轨 + 每设备×结果类型 · 色块可点击播放'}
            </span>
          </div>

          {visibleGroups.map((group) => {
            const timelineOfGroup = groupTimeline(group)
            if (isVoice && timelineOfGroup) {
              const speakers = [
                ...new Set(group.rows.flatMap((row) => row.speakerStats.map((item) => item.speaker))),
              ]
              return (
                <div
                  key={group.deviceId || group.label || group.rows[0]?.resource || 'default'}
                  className='space-y-2'
                >
                  {group.label && (
                    <p className='mt-1 text-xs font-medium text-muted-foreground'>{group.label}</p>
                  )}
                  <div className='flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground'>
                    {speakers.map((speaker) => (
                      <span key={speaker} className='inline-flex items-center gap-1'>
                        <i
                          className='inline-block size-2 rounded-full'
                          style={{ backgroundColor: speakerColor(speaker) }}
                        />
                        {speaker}
                      </span>
                    ))}
                    <span className='inline-flex items-center gap-1'>
                      {roundKindChip('normal')}正常话轮
                    </span>
                    <span className='inline-flex items-center gap-1'>
                      {roundKindChip('interruption')}打断轮
                    </span>
                    <span className='inline-flex items-center gap-1'>
                      {roundKindChip('reject')}拒识轮
                    </span>
                  </div>
                  <div className='overflow-x-auto'>
                    <div
                      style={{ width: `${Math.max(100, scale * 100)}%` }}
                      className='min-w-full'
                    >
                      {timelineOfGroup ? (
                        <VoiceWholeView
                          group={group}
                          timeline={timelineOfGroup}
                          duration={duration}
                          selectedSpeaker={selectedSpeaker}
                          resolveAudio={resolveLaneAudio}
                          audios={caseItem.audios ?? []}
                          onPlaySegment={playSegment}
                        />
                      ) : null}
                    </div>
                  </div>
                </div>
              )
            }
            const speakerNames = [
              ...new Set([
                ...group.referenceSpeakerStats.map((item) => item.speaker),
                ...group.rows.flatMap((row) => row.speakerStats.map((item) => item.speaker)),
              ]),
            ].filter((speaker) => selectedSpeaker === '全部' || speaker === selectedSpeaker)

            return (
              <div key={group.deviceId || group.label || group.rows[0]?.resource || 'default'}>
                {group.label && (
                  <p className='mt-1 text-xs font-medium text-muted-foreground'>{group.label}</p>
                )}
                <div className='overflow-x-auto'>
                  <div
                    style={{ width: `${Math.max(100, scale * 100)}%` }}
                    className='min-w-full space-y-2'
                  >
                    <RoundBands timeline={groupTimeline(group)} duration={duration} />
                    {speakerNames.map((speaker) => {
                      const referenceSegments = group.referenceSegments.filter(
                        (seg) => seg.speaker === speaker
                      )
                      const resultLanes = group.rows
                        .map((row) => ({
                          row,
                          segments: row.segments.filter((seg) => seg.speaker === speaker),
                        }))
                        .filter((lane) => lane.segments.length > 0)
                      // 分轨音频：结果说话人片段与参考时间段取交集
                      const playRanges =
                        resultLanes.length > 0
                          ? intersectRanges(
                              resultLanes.flatMap((lane) => lane.segments),
                              referenceSegments.length > 0
                                ? referenceSegments
                                : group.referenceSegments
                            )
                          : referenceSegments.map((seg) => ({ start: seg.start, end: seg.end }))

                      const refDuration = referenceSegments.reduce(
                        (sum, seg) => sum + Math.max(0, seg.end - seg.start),
                        0
                      )
                      const summary = [
                        referenceSegments.length > 0 ? `参考 ${formatSeconds(refDuration)}` : '',
                        ...resultLanes.map(
                          (lane) =>
                            `${laneLabel(group, lane.row, multipleDevices)} ${formatSeconds(
                              lane.segments.reduce(
                                (sum, seg) => sum + Math.max(0, seg.end - seg.start),
                                0
                              )
                            )}`
                        ),
                      ]
                        .filter(Boolean)
                        .join(' · ')

                      return (
                        <div key={speaker} className='space-y-1'>
                          <div className='flex items-center gap-2'>
                            <span className='flex shrink-0 items-center gap-1 text-xs font-medium'>
                              <i
                                className='inline-block size-2 shrink-0 rounded-full'
                                style={{ backgroundColor: speakerColor(speaker) }}
                              />
                              <span className='truncate'>{speaker}</span>
                            </span>
                            <span className='truncate text-[11px] text-muted-foreground'>
                              {summary}
                            </span>
                            <span className='ml-auto shrink-0'>
                              <SpeakerPlayButton ranges={playRanges} audio={audio} />
                            </span>
                          </div>
                          {referenceSegments.length > 0 && (
                            <LaneRow
                              label='参考'
                              segments={referenceSegments}
                              duration={duration}
                              opacity={REFERENCE_OPACITY}
                              audioKind='reference'
                              onPlaySegment={playSegment}
                            />
                          )}
                          {resultLanes.map((lane) => (
                            <LaneRow
                              key={`${lane.row.resource}-${lane.row.resultType ?? ''}-${lane.row.paramCode ?? ''}`}
                              label={laneLabel(group, lane.row, multipleDevices)}
                              segments={lane.segments}
                              duration={duration}
                              opacity={1}
                              audio={resolveLaneAudio(lane.row, speaker)}
                              onPlaySegment={playSegment}
                            />
                          ))}
                        </div>
                      )
                    })}
                    <TimeRuler duration={duration} />
                  </div>
                </div>
              </div>
            )
          })}
        </section>
      )}

      {/* ② 各说话人累计时长（仅说话人分割算法） */}
      {!isVoice && durationRows.length > 0 && (
        <section className='space-y-2 rounded-md border p-3'>
          <div className='flex flex-wrap items-baseline justify-between gap-2'>
            <p className='text-sm font-medium'>各说话人累计时长</p>
            <span className='text-[11px] text-muted-foreground'>
              段色 = 最接近的参考说话人 · 段内 = 重叠纯度
            </span>
          </div>
          <DurationSummary rows={durationRows} max={durationMax} />
        </section>
      )}

      {/* ③ 结果说话人差异（仅说话人分割算法） */}
      {!isVoice && diffItems.length > 0 && (
        <section className='space-y-2 rounded-md border p-3'>
          <div className='flex flex-wrap items-baseline justify-between gap-2'>
            <p className='text-sm font-medium'>结果说话人差异</p>
            <span className='text-[11px] text-muted-foreground'>
              结果说话人 → 最接近参考说话人 / 重叠时长 / 重叠纯度
            </span>
          </div>
          <DiffTables items={diffItems} />
        </section>
      )}
    </div>
  )
}
