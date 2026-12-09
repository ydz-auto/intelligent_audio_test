/**
 * 总览卡「维度×资源」矩阵主维度取值回归（15_报告域.md §3.3.1）：
 * 主维度名与组名相同时，主维度行兼作分组标题行（isGroupHeader 加粗），
 * 但必须展示自身取值——历史缺口是该行被当成纯标题行渲染成空单元格。
 */
import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { ReportDetailData } from '@/domain/models/report'
import { ReportOverviewCard } from '@/features/report-view/components/task-report-panel/report-overview-card'

const RESOURCE = '14-pura90-豆包-拒识-1.0.0'

const REPORT: ReportDetailData = {
  id: 511,
  name: '报告',
  type: 'task',
  task_name: '任务',
  status: 'published',
  created_at: '2026-12-08 10:00:00',
  summary: {
    total_cases: 1,
    completed_cases: 1,
    failed_cases: 0,
    resources: [RESOURCE],
    resource_headers: [],
    raw_data: [],
    metric_data: [
      {
        resource: RESOURCE,
        metrics: [
          { metric: '拒识成功数量', value: 57.5 },
          { metric: '静默时拒识恢复行为数量', value: 67.8261 },
        ],
      },
    ],
    tag_metric_data: [],
    case_categories: [],
    all_case_tags: [],
    all_tags: [],
    all_metrics: [
      {
        id: 121,
        name: '拒识成功数量',
        dimension_type: 'main',
        statistic_method: 'weighted_sum_ratio',
        unit: '%',
      },
      {
        id: 124,
        name: '静默时拒识恢复行为数量',
        dimension_type: 'sub',
        parent_dimension_name: '拒识成功数量',
        statistic_method: 'weighted_sum_ratio',
        unit: '%',
      },
    ],
    case_type_stats: [],
    device_stats: [],
    api_stats: [],
    devices: [],
    apis: [],
    cases: [],
  },
}

describe('ReportOverviewCard 主维度取值', () => {
  it('兼作分组标题的主维度行也必须展示取值', () => {
    render(<ReportOverviewCard report={REPORT} />)

    const mainRow = screen.getByText('拒识成功数量').closest('tr')
    expect(mainRow).not.toBeNull()
    expect(within(mainRow as HTMLElement).getByText('57.50')).toBeTruthy()
    expect(within(mainRow as HTMLElement).queryByText('—')).toBeNull()

    const subRow = screen.getByText('静默时拒识恢复行为数量').closest('tr')
    expect(subRow).not.toBeNull()
    expect(within(subRow as HTMLElement).getByText('67.83')).toBeTruthy()
  })
})
