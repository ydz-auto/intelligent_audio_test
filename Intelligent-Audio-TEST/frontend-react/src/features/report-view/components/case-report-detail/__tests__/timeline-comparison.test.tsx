/**
 * 时间轴对比面板渲染：
 * - 资源下拉回显（INT-2676）：value 用「全部」哨兵，触发器应回显「全部资源」而非原始「全部」。
 * - 累计时长堆叠行：行 = 来源（参考 / 结果），段内标注重叠纯度，右侧显示行总时长。
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { ReportCaseItem, ReportDetailData } from '@/domain/models/report'
import { TimelineComparison } from '@/features/report-view/components/case-report-detail/timeline-comparison'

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
  it('整段拼接默认视图：轮次条带 + 逐轮核对表', () => {
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} />)
    expect(screen.getByText('第1轮 · 正常')).toBeInTheDocument()
    expect(screen.getByText('第2轮 · 拒识')).toBeInTheDocument()
    expect(screen.getByText('逐轮核对')).toBeInTheDocument()
    expect(screen.getByText('本轮无回复')).toBeInTheDocument()
  })

  it('切到按轮分轨：拒识轮 ai 轨显示「无回复（拒识）」', () => {
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} />)
    fireEvent.click(screen.getByText('按轮分轨'))
    expect(screen.getByText('无回复（拒识）')).toBeInTheDocument()
  })

  it('结果段渲染为可点击按钮（点击播放该段音频）', () => {
    render(<TimelineComparison caseItem={VOICE_CASE} report={REPORT} />)
    const playable = screen
      .getAllByRole('button')
      .filter((el) => (el.getAttribute('title') ?? '').includes('点击播放该段音频'))
    expect(playable.length).toBeGreaterThan(0)
  })
})
