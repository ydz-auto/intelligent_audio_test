/**
 * 富时间轴对比面板（报告详情 / 执行详情复用）。
 *
 * 能力：
 * - 多设备按 deviceKey 分组：参考每设备只画一次，结果按设备展开。
 * - 多结果类型：同设备不同结果类型分行展示。
 * - 每个说话人固定颜色（rawSpeaker 稳定取色），参考用透明度区分。
 * - 累计时长按「行 = 来源」堆叠说话人（共用比例尺）、结果说话人差异表（最接近参考说话人 /
 *   重叠时长 / 纯度 / 分布）。
 * - 音频按说话人分轨：与参考时间段取交集，点击播放参考音频片段。
 */
import { Minus, Pause, Play, Plus, RotateCcw } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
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
import { resolvePlayableUrl } from '@/infrastructure/api/audio-playable-url'

import { resourceColumnLabel } from './case-report-utils'

const ALL_RESOURCES = '__all__'
/** 参考轨道透明度（结果恒为 1，靠透明度区分参考/结果） */
const REFERENCE_OPACITY = 0.35

interface TimelineComparisonProps {
  caseItem: ReportCaseItem
  report: ReportDetailData
}

function formatSeconds(value: number): string {
  return `${Number(value || 0).toFixed(2)}s`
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

/** 单条轨道（参考 / 某个结果类型） */
function LaneRow({
  label,
  segments,
  duration,
  opacity,
}: {
  label: string
  segments: TimelineSegment[]
  duration: number
  opacity: number
}) {
  return (
    <div className='flex items-center gap-2'>
      <span className='w-20 shrink-0 truncate text-right text-xs text-muted-foreground'>
        {label}
      </span>
      <SegmentLane segments={segments} duration={duration} opacity={opacity} />
    </div>
  )
}

/** 段轨道（百分比定位；叠放参考/结果） */
function SegmentLane({
  segments,
  duration,
  opacity,
}: {
  segments: TimelineSegment[]
  duration: number
  opacity: number
}) {
  return (
    <div className='relative h-6 flex-1 overflow-hidden rounded bg-muted/40'>
      {segments.map((seg, index) => {
        const left = duration > 0 ? (seg.start / duration) * 100 : 0
        const width = duration > 0 ? Math.max(0.4, ((seg.end - seg.start) / duration) * 100) : 0
        return (
          <div
            key={`${seg.speaker}-${seg.start}-${index}`}
            className='absolute top-1 h-4 rounded-sm'
            style={{
              left: `${left}%`,
              width: `${width}%`,
              backgroundColor: speakerColor(seg.rawSpeaker ?? seg.speaker),
              opacity,
              outline: seg.isMatch ? `1px solid ${speakerColor(seg.rawSpeaker ?? seg.speaker)}` : undefined,
            }}
            title={`${seg.speaker} ${formatSeconds(seg.start)} - ${formatSeconds(seg.end)}${seg.text ? ` ${seg.text}` : ''}`}
          />
        )
      })}
    </div>
  )
}

/** 累计时长堆叠条形图（行 = 来源，行内按说话人堆叠，所有行共用比例尺） */
function DurationBars({ rows, max }: { rows: TimelineDurationRow[]; max: number }) {
  if (rows.length === 0) return null
  return (
    <div className='space-y-1'>
      <p className='text-xs text-muted-foreground'>累计时长（行 = 来源，段内按说话人堆叠，共用比例尺）</p>
      {rows.map((row) => {
        let cursor = 0
        return (
          <div key={row.key} className='flex items-center gap-2'>
            <span className='w-20 shrink-0 truncate text-right text-[11px] text-muted-foreground'>
              {row.label}
            </span>
            <div className='relative h-4 flex-1 overflow-hidden rounded bg-muted/40'>
              {row.parts.map((part, index) => {
                const left = max > 0 ? (cursor / max) * 100 : 0
                const width = max > 0 ? (part.duration / max) * 100 : 0
                cursor += part.duration
                return (
                  <div
                    key={`${part.speaker}-${index}`}
                    className='absolute top-0 flex h-full items-center overflow-hidden px-1 text-[10px] leading-none text-white'
                    style={{
                      left: `${left}%`,
                      width: `${Math.max(0.6, width)}%`,
                      backgroundColor: part.colorSpeaker
                        ? speakerColor(part.colorSpeaker)
                        : 'var(--chart-other, #9ca3af)',
                      opacity: row.isReference ? REFERENCE_OPACITY : 1,
                    }}
                    title={`${part.speaker} ${formatSeconds(part.duration)}${
                      row.isReference || !part.colorSpeaker
                        ? ''
                        : ` · 重叠纯度 ${Math.round(part.purity * 100)}%`
                    }`}
                  >
                    <span className='truncate'>
                      {part.speaker}
                      {row.isReference
                        ? ` ${formatSeconds(part.duration)}`
                        : part.colorSpeaker
                          ? ` ${Math.round(part.purity * 100)}%`
                          : ''}
                    </span>
                  </div>
                )
              })}
            </div>
            <span className='w-14 shrink-0 text-right text-[11px] tabular-nums text-muted-foreground'>
              {formatSeconds(row.total)}
            </span>
          </div>
        )
      })}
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

/** 结果说话人差异表 */
function DiffTable({ row }: { row: TimelineResultRow }) {
  if (row.diff.length === 0) return null
  return (
    <div className='overflow-x-auto rounded border'>
      <div className='border-b bg-muted/40 px-2 py-1 text-xs font-medium'>
        {row.label} · 差异表
      </div>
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
          {row.diff.map((item: TimelineDiffRow) => (
            <tr key={item.resultSpeaker} className='border-b last:border-b-0'>
              <td className='px-2 py-1'>
                <span className='inline-flex items-center gap-1'>
                  <i
                    className='inline-block size-2 rounded-full'
                    style={{ backgroundColor: speakerColor(item.resultSpeaker) }}
                  />
                  {item.resultSpeaker}
                </span>
              </td>
              <td className='px-2 py-1 text-right tabular-nums'>{formatSeconds(item.duration)}</td>
              <td className='px-2 py-1'>
                <div>{item.referenceSpeaker ?? '未匹配'}</div>
                {item.distribution.length > 1 && (
                  <div className='text-[10px] text-muted-foreground'>
                    重叠分布：
                    {item.distribution
                      .map((part) => `${part.speaker} ${part.overlap.toFixed(2)}s`)
                      .join(' / ')}
                  </div>
                )}
              </td>
              <td className='px-2 py-1 text-right tabular-nums'>{formatSeconds(item.overlap)}</td>
              <td className='px-2 py-1 text-right tabular-nums'>
                {Math.round(item.purity * 100)}%
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function TimelineComparison({ caseItem, report }: TimelineComparisonProps) {
  const { scale, zoom, resetZoom, selectedSpeaker, setSelectedSpeaker, build } =
    useTimelineComparison()
  const [resource, setResource] = useState(ALL_RESOURCES)
  const [merged, setMerged] = useState(false)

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

  // 累计时长所有行共用比例尺（跨设备取全局最大行总时长）
  const durationMax = useMemo(
    () =>
      Math.max(
        0.001,
        ...groups.flatMap((group) => group.durationRows.map((row) => row.total))
      ),
    [groups]
  )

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
        <Button
          type='button'
          size='sm'
          variant={merged ? 'secondary' : 'outline'}
          className='h-8'
          onClick={() => setMerged((prev) => !prev)}
        >
          {merged ? '分轨视图' : '合并视图'}
        </Button>
        <div className='ml-auto flex items-center gap-1'>
          <Button
            type='button'
            size='icon'
            variant='outline'
            className='size-7'
            onClick={() => zoom(-0.25)}
          >
            <Minus className='size-3' />
          </Button>
          <span className='w-10 text-center text-xs tabular-nums'>{scale}x</span>
          <Button
            type='button'
            size='icon'
            variant='outline'
            className='size-7'
            onClick={() => zoom(0.25)}
          >
            <Plus className='size-3' />
          </Button>
          <Button
            type='button'
            size='icon'
            variant='outline'
            className='size-7'
            onClick={resetZoom}
          >
            <RotateCcw className='size-3' />
          </Button>
        </div>
      </div>

      <div className='flex flex-wrap gap-3 text-[11px] text-muted-foreground'>
        <span className='inline-flex items-center gap-1'>
          <i className='inline-block h-2 w-4 rounded-sm bg-foreground/40' />
          参考（半透明）
        </span>
        <span className='inline-flex items-center gap-1'>
          <i className='inline-block h-2 w-4 rounded-sm bg-foreground' />
          结果（实色）
        </span>
      </div>

      {visibleGroups.length === 0 && (
        <p className='text-sm text-muted-foreground'>暂无时间轴数据</p>
      )}

      {visibleGroups.map((group) => {
        const duration = timeline.effectiveDuration
        const speakerNames = [
          ...new Set([
            ...group.referenceSpeakerStats.map((item) => item.speaker),
            ...group.rows.flatMap((row) => row.speakerStats.map((item) => item.speaker)),
          ]),
        ].filter((speaker) => selectedSpeaker === '全部' || speaker === selectedSpeaker)

        return (
          <section
            key={group.deviceId || group.label || group.rows[0]?.resource || 'default'}
            className='space-y-2 rounded-md border p-3'
          >
            {group.label && (
              <div className='flex flex-wrap items-center justify-between gap-2'>
                <p className='text-sm font-medium'>{group.label}</p>
                <span className='text-xs text-muted-foreground'>
                  {group.rows.map((row) => row.label).join(' / ')}
                </span>
              </div>
            )}

            <DurationBars rows={group.durationRows} max={durationMax} />

            <div className='overflow-x-auto'>
              <div style={{ width: `${Math.max(100, scale * 100)}%` }} className='min-w-full space-y-1'>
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

                  return (
                    <div key={speaker} className='space-y-1'>
                      <div className='flex items-center gap-2'>
                        <span className='flex w-20 shrink-0 items-center gap-1 text-xs font-medium'>
                          <i
                            className='inline-block size-2 shrink-0 rounded-full'
                            style={{ backgroundColor: speakerColor(speaker) }}
                          />
                          <span className='truncate'>{speaker}</span>
                        </span>
                        <span className='shrink-0 text-[11px] text-muted-foreground'>
                          参考{' '}
                          {formatSeconds(
                            referenceSegments.reduce(
                              (sum, seg) => sum + Math.max(0, seg.end - seg.start),
                              0
                            )
                          )}
                        </span>
                        <SpeakerPlayButton ranges={playRanges} audio={audio} />
                      </div>
                      {merged ? (
                        <LaneRow
                          label='合并'
                          segments={[...referenceSegments, ...resultLanes.flatMap((lane) => lane.segments)]}
                          duration={duration}
                          opacity={1}
                        />
                      ) : (
                        <>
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
                              key={`${lane.row.resource}-${lane.row.resultType ?? ''}`}
                              label={lane.row.label}
                              segments={lane.segments}
                              duration={duration}
                              opacity={1}
                            />
                          ))}
                        </>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>

            {group.rows.map((row) => (
              <DiffTable key={`${row.resource}-${row.resultType ?? ''}`} row={row} />
            ))}
          </section>
        )
      })}
    </div>
  )
}
