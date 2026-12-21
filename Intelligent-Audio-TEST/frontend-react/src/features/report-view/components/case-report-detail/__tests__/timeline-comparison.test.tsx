/**
 * 时间轴对比面板渲染：
 * - 资源下拉回显（INT-2676）：value 用「全部」哨兵，触发器应回显「全部资源」而非原始「全部」。
 * - 累计时长堆叠行：行 = 来源（参考 / 结果），段内标注重叠纯度，右侧显示行总时长。
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { ReportCaseItem, ReportDetailData } from '@/domain/models/report'
import { request } from '@/infrastructure/api/client'
import {
  TimelineComparison,
  resolveOssPlayable,
} from '@/features/report-view/components/case-report-detail/timeline-comparison'

vi.mock('@/infrastructure/api/client', () => ({ request: vi.fn() }))

const CASE_ITEM = {
  id: 'case-1',
  name: '用例',
  tags: [],
  metrics: {},
  results: [],
  audios: [],
  algorithmResults: [
    {
      paramCode: 'stm_hyp',
      paramType: 'stm',
      label: '说话人时间轴',
      device: 'dev-1',
      deviceId: 1,
      resultType: 'realtime',
      roundNumber: 0,
      dimensionName: '',
      rounds: [],
      value: 'A 1 S1 0 2 你好',
    },
  ],
  referenceParams: { stm: 'A 1 REF_A 0 4 参考' },
} as unknown as ReportCaseItem

const REPORT = { summary: {} } as unknown as ReportDetailData

describe('时间轴对比资源下拉回显（INT-2676）', () => {
  it('资源触发器显示「全部资源」，不暴露「全部」原始 value', () => {
    render(<TimelineComparison caseItem={CASE_ITEM} report={REPORT} />)
    const resourceTrigger = screen.getAllByRole('combobox')[0]
    expect(resourceTrigger).toHaveTextContent('全部资源')
  })
})

describe('累计时长堆叠行', () => {
  it('参考一行 + 结果一行，段内标纯度、右侧标行总时长', () => {
    render(<TimelineComparison caseItem={CASE_ITEM} report={REPORT} />)
    expect(screen.getByText('各说话人累计时长')).toBeInTheDocument()
    // 参考行：段内标说话人与时长
    expect(screen.getByText('REF_A 4.00s')).toBeInTheDocument()
    // 结果行：段内标说话人与重叠纯度
    expect(screen.getByText('S1 100%')).toBeInTheDocument()
    // 行总时长：参考 4.00s、结果 2.00s
    expect(screen.getAllByText('4.00s').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('2.00s').length).toBeGreaterThanOrEqual(1)
  })
})

const VOICE_CASE = {
  ...CASE_ITEM,
  algorithmType: 'voice_llm',
  audios: [
    {
      audio_id: 1,
      audio_name: 'DD041_silence_1.wav',
      timelineStart: 0,
      timelineEnd: 3.439,
      url: '/api/v1/audios/play/1',
    },
    {
      audio_id: 2,
      audio_name: 'DD041_response_2.wav',
      timelineStart: 18,
      timelineEnd: 20,
      url: '/api/v1/audios/play/2',
    },
  ],
  algorithmResults: [
    {
      paramCode: 'stm_hyp',
      paramType: 'stm',
      label: '说话人时间轴(STM)',
      device: 'result_1',
      deviceId: 1,
      resultType: 'api',
      roundNumber: 0,
      dimensionName: '',
      rounds: [],
      value:
        'realtime_session 1 user 0.000 3.439\nrealtime_session 1 ai 3.987 16.989\n' +
        'realtime_session 1 user 18.000 20.000',
    },
    {
      paramCode: 'timeline',
      paramType: 'json',
      label: '会话时间轴（轮次窗口）',
      device: 'result_1',
      deviceId: 1,
      resultType: 'api',
      roundNumber: 0,
      dimensionName: '',
      rounds: [],
      value: {
        user_input_wav: 'oss://case_result/1/1/api/timeline_user.wav',
        ai_output_wav: 'oss://case_result/1/1/api/timeline_ai.wav',
        rounds: [
          {
            round_number: 1,
            input_start_ms: 0,
            input_end_ms: 3439,
            ai_start_ms: 3987,
            ai_end_ms: 16989,
            reply_latency_ms: 548,
            mode: 'normal',
          },
          {
            round_number: 2,
            input_start_ms: 18000,
            input_end_ms: 20000,
            ai_start_ms: null,
            ai_end_ms: null,
            mode: 'normal',
            is_reject: 'true',
            reply_deferred: true,
          },
        ],
      },
    },
  ],
  referenceParams: {},
} as unknown as ReportCaseItem

describe('voice_llm 轮次条带与点击播放', () => {
  it('整段拼接视图：轮次条带按轮次类型标注', () => {
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} />)
    expect(screen.getByText('第1轮 · 正常')).toBeInTheDocument()
    expect(screen.getByText('第2轮 · 拒识')).toBeInTheDocument()
  })

  it('voice_llm 不显示说话人分割专用区块（累计时长 / 差异表）', () => {
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} />)
    expect(screen.queryByText('各说话人累计时长')).toBeNull()
    expect(screen.queryByText('结果说话人差异')).toBeNull()
  })

  it('结果段渲染为可点击按钮（点击播放该段音频）', () => {
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} />)
    const playable = screen
      .getAllByRole('button')
      .filter((el) => (el.getAttribute('aria-label') ?? '').includes('点击播放该段音频'))
    expect(playable.length).toBeGreaterThan(0)
  })

  it('参考轨取用例输入音频（用户输入参考），段可点击播放对应输入音频', () => {
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} />)
    expect(screen.getByText('参考 · user')).toBeInTheDocument()
    const inputClips = screen
      .getAllByRole('button')
      .filter((el) => (el.getAttribute('aria-label') ?? '').includes('DD041_silence_1.wav'))
    expect(inputClips.length).toBe(1)
    expect(inputClips[0].getAttribute('aria-label')).toContain('点击播放该段音频')
  })

  it('输入音频缺时间轴字段时按轮次输入窗口对齐（仍画参考轨）', () => {
    render(
      <TimelineComparison
        caseItem={
          {
            ...VOICE_CASE,
            audios: [
              { audio_id: 9, audio_name: 'DD041_silence_1.wav' },
              { audio_id: 10, audio_name: 'DD041_response_2.wav' },
            ],
          } as unknown as ReportCaseItem
        }
        report={REPORT}
      />
    )
    expect(screen.getByText('参考 · user')).toBeInTheDocument()
    // 第 1 轮输入窗口 0–3.439s（timeline.rounds）→ 参考段对齐到该窗口
    expect(screen.getByLabelText(/DD041_silence_1\.wav/)).toHaveAttribute(
      'aria-label',
      expect.stringContaining('0.00s - 3.44s')
    )
  })

  it('输入音频自带连续时间轴时仍按轮次输入窗口落位（第二轮从轮次开始时间显示）', () => {
    render(
      <TimelineComparison
        caseItem={
          {
            ...VOICE_CASE,
            audios: [
              {
                audio_id: 9,
                audio_name: 'DD041_silence_1.wav',
                timelineStart: 0,
                timelineEnd: 3.439,
                duration: 3.439,
              },
              {
                audio_id: 10,
                audio_name: 'DD041_response_2.wav',
                timelineStart: 3.439,
                timelineEnd: 6.878,
                duration: 3.439,
              },
            ],
          } as unknown as ReportCaseItem
        }
        report={REPORT}
      />
    )
    // 第 2 轮 input_start_ms=18000 → 参考段应从 18s 开始，而不是接在第一段后面
    expect(screen.getByLabelText(/DD041_response_2\.wav/)).toHaveAttribute(
      'aria-label',
      expect.stringContaining('18.00s - 21.44s')
    )
  })

  it('输入音频多于轮次时不画参考轨（无法对齐，避免错位）', () => {
    render(
      <TimelineComparison
        caseItem={
          {
            ...VOICE_CASE,
            audios: [
              { audio_id: 9, audio_name: 'a.wav' },
              { audio_id: 10, audio_name: 'b.wav' },
              { audio_id: 11, audio_name: 'c.wav' },
            ],
          } as unknown as ReportCaseItem
        }
        report={REPORT}
      />
    )
    expect(screen.queryByText('参考 · user')).toBeNull()
  })
})

describe('色条分段与悬浮提示', () => {
  it('STM 按真实停顿切分的 ai 段渲染为两段独立色条（非连续一条）', () => {
    const pausedCase = {
      ...VOICE_CASE,
      algorithmResults: [
        {
          ...(VOICE_CASE.algorithmResults as unknown as Array<Record<string, unknown>>)[0],
          value:
            'realtime_session 1 user 0.000 3.439\n' +
            'realtime_session 1 ai 3.987 10.000\n' +
            'realtime_session 1 ai 12.000 16.989',
        },
        (VOICE_CASE.algorithmResults as unknown as Array<Record<string, unknown>>)[1],
      ],
    } as unknown as ReportCaseItem
    render(<TimelineComparison caseItem={pausedCase} report={REPORT} />)
    const aiBars = screen
      .getAllByRole('button')
      .filter((el) => (el.getAttribute('aria-label') ?? '').startsWith('ai '))
    expect(aiBars).toHaveLength(2)
    expect(aiBars[0].style.width).not.toBe(aiBars[1].style.width)
  })

  it('色条与轮次条带提供可读的悬浮文案', () => {
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} />)
    expect(screen.getByLabelText(/第1轮 · 正常/).getAttribute('aria-label')).toContain(
      '第1轮 · 正常'
    )
    expect(
      screen.getByLabelText('user 0.00s - 3.44s · 点击播放该段音频').getAttribute('aria-label')
    ).toBe('user 0.00s - 3.44s · 点击播放该段音频')
  })
})

describe('oss 音频播放地址（点击色条播放）', () => {
  it('oss:// 路径整串交给 stream-by-path（剥掉 scheme 会被当 audios 分类导致 500）', async () => {
    vi.mocked(request).mockResolvedValue({
      url: '/api/v1/audios/download?path=x&token=t',
    } as never)
    const src = await resolveOssPlayable(
      'oss://case_result/539/abc/api/timeline_ai_1796977966481.wav'
    )
    expect(request).toHaveBeenCalledWith('GET', '/audios/stream-by-path', undefined, {
      params: { path: 'oss://case_result/539/abc/api/timeline_ai_1796977966481.wav' },
    })
    expect(src).toBe('/api/v1/audios/download?path=x&token=t')
  })
})

describe('色条点击交给播放器弹窗', () => {
  it('结果色条：带 oss 路径与片段起止、类型=结果音频', () => {
    const onPlayAudio = vi.fn()
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} onPlayAudio={onPlayAudio} />)

    const segment = screen
      .getAllByRole('button')
      .find((el) => el.getAttribute('aria-label') === 'user 0.00s - 3.44s · 点击播放该段音频')
    expect(segment).toBeTruthy()
    fireEvent.click(segment as HTMLElement)

    expect(onPlayAudio).toHaveBeenCalledTimes(1)
    expect(onPlayAudio.mock.calls[0][0]).toMatchObject({
      audio_type: 'result',
      path: 'oss://case_result/1/1/api/timeline_user.wav',
      segmentStart: 0,
      segmentEnd: 3.439,
    })
  })

  it('参考色条：以参考音频类型、原 url 交给播放器', () => {
    const onPlayAudio = vi.fn()
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} onPlayAudio={onPlayAudio} />)

    const clip = screen
      .getAllByRole('button')
      .find((el) => (el.getAttribute('aria-label') ?? '').includes('DD041_silence_1.wav'))
    expect(clip).toBeTruthy()
    fireEvent.click(clip as HTMLElement)

    expect(onPlayAudio).toHaveBeenCalledTimes(1)
    expect(onPlayAudio.mock.calls[0][0]).toMatchObject({
      audio_type: 'reference',
      url: '/api/v1/audios/play/1',
      segmentStart: 0,
    })
  })
})
