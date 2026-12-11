/**
 * 时间轴对比面板渲染：
 * - 资源下拉回显（INT-2676）：value 用「全部」哨兵，触发器应回显「全部资源」而非原始「全部」。
 * - 累计时长堆叠行：行 = 来源（参考 / 结果），段内标注重叠纯度，右侧显示行总时长。
 */
import { render, screen } from '@testing-library/react'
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
    expect(screen.getByText(/行 = 来源/)).toBeInTheDocument()
    // 参考行：段内标说话人与时长
    expect(screen.getByText('REF_A 4.00s')).toBeInTheDocument()
    // 结果行：段内标说话人与重叠纯度
    expect(screen.getByText('S1 100%')).toBeInTheDocument()
    // 行总时长：参考 4.00s、结果 2.00s
    expect(screen.getAllByText('4.00s').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('2.00s').length).toBeGreaterThanOrEqual(1)
  })
})
