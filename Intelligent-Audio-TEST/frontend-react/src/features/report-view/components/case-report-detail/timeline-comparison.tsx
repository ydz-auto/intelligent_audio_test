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
async function resolveOssPlayable(url: string): Promise<string> {
  if (!/^oss:\/\//i.test(url)) return resolvePlayableUrl(url)
  const key = url.replace(/^oss:\/\//i, '')
  const data = await request<{ url?: string }>('GET', '/audios/stream-by-path', undefined, {
    params: { path: key },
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
}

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
            <div
              key={`${round.round_number ?? index}`}
              className={`absolute top-0 flex h-full items-center overflow-hidden border-r border-background/60 px-1 text-[9px] last:border-r-0 ${bg[kind]}`}
              style={{ left: `${left}%`, width: `${width}%` }}
              title={tip}
            >
              <span className='truncate'>
                {`第${round.round_number ?? index + 1}轮 · ${ROUND_KIND_LABEL[kind]}`}
              </span>
            </div>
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

interface RoundView {
  no: number
  kind: RoundKind
  start: number
  end: number
  inputStart: number
  inputEnd: number
  aiStart: number | null
  aiEnd: number | null
  latencyMs: number | null
  replyDeferred: boolean
}

/** 轮次窗口：优先用 timeline；E2E 无 timeline 时按结果行的 @round:N 派生 */
function roundsOf(group: TimelineDeviceGroup, timeline?: SessionTimeline): RoundView[] {
  const meta = timeline?.rounds ?? []
  if (meta.length > 0) {
    const sessionEnd = Math.max(
      0,
      ...meta.map(
        (round) => (round.ai_end_ms ?? round.input_end_ms ?? round.input_start_ms ?? 0) / 1000
      )
    )
    return meta.map((round, index) => {
      const start = (round.input_start_ms ?? 0) / 1000
      const next = meta[index + 1]
      // 轮次边界 = 下一轮输入起点（末轮取会话结束），区间首尾相接
      const end = next
        ? (next.input_start_ms ?? start) / 1000
        : Math.max(sessionEnd, start + 0.001)
      return {
        no: Number(round.round_number ?? index + 1),
        kind: roundKindOf(round),
        start,
        end: Math.max(end, start + 0.001),
        inputStart: start,
        inputEnd: (round.input_end_ms ?? round.input_start_ms ?? 0) / 1000,
        aiStart: round.ai_start_ms != null ? round.ai_start_ms / 1000 : null,
        aiEnd: round.ai_end_ms != null ? round.ai_end_ms / 1000 : null,
        latencyMs: round.reply_latency_ms ?? null,
        replyDeferred: Boolean(round.reply_deferred),
      }
    })
  }
  const derived = new Map<number, RoundView>()
  for (const row of group.rows) {
    const no = Number(row.paramCode?.match(/@round:(\d+)/)?.[1] ?? 0)
    if (!no || derived.has(no)) continue
    const userSegs = row.segments.filter((seg) => isUserSpeaker(seg.speaker))
    const aiSegs = row.segments.filter((seg) => isAiSpeaker(seg.speaker))
    const end = Math.max(0.001, ...row.segments.map((seg) => seg.end))
    derived.set(no, {
      no,
      kind: 'normal',
      start: 0,
      end,
      inputStart: 0,
      inputEnd: Math.max(0, ...userSegs.map((seg) => seg.end)),
      aiStart: aiSegs.length > 0 ? Math.min(...aiSegs.map((seg) => seg.start)) : null,
      aiEnd: aiSegs.length > 0 ? Math.max(...aiSegs.map((seg) => seg.end)) : null,
      latencyMs: null,
      replyDeferred: aiSegs.length === 0,
    })
  }
  return [...derived.values()].sort((a, b) => a.no - b.no)
}

function isUserSpeaker(speaker: string): boolean {
  return speaker.toLowerCase().includes('user')
}

function isAiSpeaker(speaker: string): boolean {
  return speaker.toLowerCase().includes('ai')
}

/** voice_llm 整段拼接：轮次条带 + 一条 user 轨 + 一条 ai 轨（同一会话时间轴） */
function VoiceWholeView({
  group,
  timeline,
  duration,
  selectedSpeaker,
  resolveAudio,
}: {
  group: TimelineDeviceGroup
  timeline?: SessionTimeline
  duration: number
  selectedSpeaker: string
  resolveAudio: (row: TimelineResultRow, speaker: string) => string | undefined
}) {
  const speakers = [
    ...new Set(group.rows.flatMap((row) => row.speakerStats.map((item) => item.speaker))),
  ].filter((speaker) => selectedSpeaker === '全部' || speaker === selectedSpeaker)

  return (
    <div className='space-y-2'>
      <RoundBands timeline={timeline} duration={duration} />
      <TimeRuler duration={duration} />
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
            duration={duration}
            opacity={1}
            audio={row ? resolveAudio(row, speaker) : undefined}
          />
        )
      })}
      <TimeRuler duration={duration} />
    </div>
  )
}

/** voice_llm 按轮分轨：每轮一节（user / ai 两条轨，各自从该轮起点起算） */
function VoiceRoundView({
  group,
  timeline,
  selectedSpeaker,
}: {
  group: TimelineDeviceGroup
  timeline?: SessionTimeline
  selectedSpeaker: string
}) {
  const rounds = roundsOf(group, timeline)
  if (rounds.length === 0) return null
  const filterSpeakers = (speaker: string) =>
    selectedSpeaker === '全部' || speaker === selectedSpeaker
  return (
    <div className='space-y-4'>
      {rounds.map((round) => {
        const span = Math.max(0.5, round.end - round.start)
        const userSegment: TimelineSegment = {
          speaker: 'user',
          start: Math.max(0, round.inputStart - round.start),
          end: Math.max(0.001, round.inputEnd - round.start),
          text: '',
        }
        const aiSegments: TimelineSegment[] =
          round.aiStart != null && round.aiEnd != null
            ? [
                {
                  speaker: 'ai',
                  start: round.aiStart - round.start,
                  end: round.aiEnd - round.start,
                  text: '',
                },
              ]
            : []
        const latencyText =
          round.latencyMs == null
            ? '延迟 —'
            : round.latencyMs < 0
              ? `跨轮延迟 ${(round.latencyMs / 1000).toFixed(2)}s`
              : `延迟 ${(round.latencyMs / 1000).toFixed(2)}s`
        const aiDuration =
          round.aiStart != null && round.aiEnd != null ? round.aiEnd - round.aiStart : 0
        return (
          <div key={round.no} className='space-y-1'>
            <div className='flex flex-wrap items-center gap-2'>
              {roundKindChip(round.kind)}
              <span className='text-xs font-medium'>第{round.no}轮</span>
              <span className='text-[11px] text-muted-foreground'>
                {formatSeconds(round.start)}–{formatSeconds(round.end)} · 用户{' '}
                {formatSeconds(round.inputEnd - round.inputStart)} · 小艺{' '}
                {formatSeconds(aiDuration)} · {latencyText}
              </span>
            </div>
            {filterSpeakers('user') && (
              <LaneRow label='user' segments={[userSegment]} duration={span} opacity={1} />
            )}
            {filterSpeakers('ai') &&
              (aiSegments.length > 0 ? (
                <LaneRow label='ai' segments={aiSegments} duration={span} opacity={1} />
              ) : (
                <div className={`grid ${LABEL_COL} items-center gap-2`}>
                  <span className='text-right text-[11px] text-muted-foreground'>ai</span>
                  <div className='relative flex h-6 items-center rounded-md bg-muted/40 px-2 text-[10px] text-muted-foreground'>
                    无回复（{ROUND_KIND_LABEL[round.kind]}）
                  </div>
                </div>
              ))}
            <TimeRuler duration={span} />
          </div>
        )
      })}
    </div>
  )
}

/** voice_llm 逐轮核对表 */
function VoiceRoundTable({
  group,
  timeline,
}: {
  group: TimelineDeviceGroup
  timeline?: SessionTimeline
}) {
  const rounds = roundsOf(group, timeline)
  if (rounds.length === 0) return null
  return (
    <div className='overflow-x-auto rounded border'>
      <table className='w-full text-xs'>
        <thead className='text-muted-foreground'>
          <tr className='border-b'>
            <th className='px-2 py-1 text-left font-medium'>轮次</th>
            <th className='px-2 py-1 text-left font-medium'>类型</th>
            <th className='px-2 py-1 text-left font-medium'>时间区间</th>
            <th className='px-2 py-1 text-right font-medium'>用户时长</th>
            <th className='px-2 py-1 text-right font-medium'>小艺时长</th>
            <th className='px-2 py-1 text-right font-medium'>回复延迟</th>
            <th className='px-2 py-1 text-left font-medium'>说明</th>
          </tr>
        </thead>
        <tbody>
          {rounds.map((round) => {
            const aiDuration =
              round.aiStart != null && round.aiEnd != null ? round.aiEnd - round.aiStart : 0
            const latency =
              round.latencyMs == null
                ? '—'
                : round.latencyMs < 0
                  ? `跨轮（${(round.latencyMs / 1000).toFixed(2)}s）`
                  : formatSeconds(round.latencyMs / 1000)
            const note = round.replyDeferred
              ? '本轮无回复'
              : round.kind === 'interruption'
                ? '用户打断 AI 回复'
                : round.kind === 'reject'
                  ? '拒识轮'
                  : '正常一问一答'
            return (
              <tr key={round.no} className='border-b last:border-b-0'>
                <td className='px-2 py-1'>第 {round.no} 轮</td>
                <td className='px-2 py-1'>{roundKindChip(round.kind)}</td>
                <td className='px-2 py-1 text-muted-foreground'>
                  {formatSeconds(round.start)} – {formatSeconds(round.end)}
                </td>
                <td className='px-2 py-1 text-right tabular-nums'>
                  {formatSeconds(round.inputEnd - round.inputStart)}
                </td>
                <td className='px-2 py-1 text-right tabular-nums'>
                  {aiDuration > 0 ? formatSeconds(aiDuration) : '—'}
                </td>
                <td className='px-2 py-1 text-right tabular-nums'>{latency}</td>
                <td className='px-2 py-1 text-muted-foreground'>{note}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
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
}: {
  label: string
  segments: TimelineSegment[]
  duration: number
  opacity: number
  /** 该轨对应音频地址；提供时点击色块播放该段时间 */
  audio?: string
}) {
  return (
    <div className={`grid ${LABEL_COL} items-center gap-2`}>
      <span className='truncate text-right text-[11px] text-muted-foreground' title={label}>
        {label}
      </span>
      <SegmentLane segments={segments} duration={duration} opacity={opacity} audio={audio} />
    </div>
  )
}

/** 段轨道（百分比定位；参考/结果按透明度区分，段内标说话人，点击色块播放该段） */
function SegmentLane({
  segments,
  duration,
  opacity,
  audio,
}: {
  segments: TimelineSegment[]
  duration: number
  opacity: number
  audio?: string
}) {
  return (
    <div className='relative h-6 flex-1 overflow-hidden rounded-md bg-muted/40'>
      {segments.map((seg, index) => {
        const left = duration > 0 ? (seg.start / duration) * 100 : 0
        const width = duration > 0 ? Math.max(0.4, ((seg.end - seg.start) / duration) * 100) : 0
        const title = `${seg.speaker} ${formatSeconds(seg.start)} - ${formatSeconds(seg.end)}${
          seg.text ? ` ${seg.text}` : ''
        }${audio ? ' · 点击播放该段音频' : ''}`
        const style = {
          left: `${left}%`,
          width: `${width}%`,
          backgroundColor: speakerColor(seg.rawSpeaker ?? seg.speaker),
          opacity,
          outline: seg.isMatch ? `1px solid ${speakerColor(seg.rawSpeaker ?? seg.speaker)}` : undefined,
        }
        if (!audio) {
          return (
            <div
              key={`${seg.speaker}-${seg.start}-${index}`}
              className='absolute top-1 flex h-4 items-center overflow-hidden rounded-full px-1.5 text-[9px] leading-none text-white'
              style={style}
              title={title}
            >
              {width >= 7 && <span className='truncate'>{seg.speaker}</span>}
            </div>
          )
        }
        return (
          <button
            key={`${seg.speaker}-${seg.start}-${index}`}
            type='button'
            className='absolute top-1 flex h-4 cursor-pointer items-center overflow-hidden rounded-full px-1.5 text-[9px] leading-none text-white transition-shadow hover:ring-2 hover:ring-foreground/30'
            style={style}
            title={title}
            onClick={() => void playAudioRange(audio, seg.start, seg.end)}
          >
            {width >= 7 && <span className='truncate'>{seg.speaker}</span>}
          </button>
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

export function TimelineComparison({ caseItem, report }: TimelineComparisonProps) {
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

  // voice_llm：整段拼接 / 按轮分轨（有 timeline 默认整段；E2E 无 timeline 默认按轮）
  const isVoice = String(caseItem.algorithmType ?? '') === 'voice_llm'
  const [viewPref, setViewPref] = useState<'whole' | 'round' | null>(null)
  const voiceView = viewPref ?? (audioSources.timelineByDevice.size > 0 ? 'whole' : 'round')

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
        {isVoice && (
          <div className='inline-flex overflow-hidden rounded-md border'>
            <Button
              type='button'
              size='sm'
              variant={voiceView === 'whole' ? 'secondary' : 'ghost'}
              className='h-8 rounded-none'
              onClick={() => setViewPref('whole')}
            >
              整段拼接
            </Button>
            <Button
              type='button'
              size='sm'
              variant={voiceView === 'round' ? 'secondary' : 'ghost'}
              className='h-8 rounded-none border-l'
              onClick={() => setViewPref('round')}
            >
              按轮分轨
            </Button>
          </div>
        )}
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
                ? '轮次底色 = 正常/打断/拒识 · 色块可点击播放'
                : '每个说话人 1 条参考轨 + 每设备×结果类型 · 色块可点击播放'}
            </span>
          </div>

          {visibleGroups.map((group) => {
            const timelineOfGroup = groupTimeline(group)
            if (isVoice) {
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
                      {voiceView === 'whole' && timelineOfGroup ? (
                        <VoiceWholeView
                          group={group}
                          timeline={timelineOfGroup}
                          duration={duration}
                          selectedSpeaker={selectedSpeaker}
                          resolveAudio={resolveLaneAudio}
                        />
                      ) : (
                        <VoiceRoundView
                          group={group}
                          timeline={timelineOfGroup}
                          selectedSpeaker={selectedSpeaker}
                        />
                      )}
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

      {/* ② 各说话人累计时长 */}
      {durationRows.length > 0 && (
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

      {/* ③ 结果说话人差异 */}
      {diffItems.length > 0 && (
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

      {/* ④ voice_llm 逐轮核对 */}
      {isVoice && visibleGroups.length > 0 && (
        <section className='space-y-2 rounded-md border p-3'>
          <div className='flex flex-wrap items-baseline justify-between gap-2'>
            <p className='text-sm font-medium'>逐轮核对</p>
            <span className='text-[11px] text-muted-foreground'>
              轮次类型 / 用户时长 / 小艺时长 / 回复延迟 / 打断点
            </span>
          </div>
          <VoiceRoundTable
            group={visibleGroups[0]}
            timeline={groupTimeline(visibleGroups[0])}
          />
        </section>
      )}
    </div>
  )
}
