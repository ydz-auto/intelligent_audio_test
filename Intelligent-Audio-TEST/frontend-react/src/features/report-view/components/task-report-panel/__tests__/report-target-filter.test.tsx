/**
 * 报告级资源筛选贯穿全报告（15_报告域.md §3.3）：
 * 顶部「设备/API × 结果类型」筛选必须在总览、按用例分组对比、按用例标签对比、
 * 具体用例四处同口径生效（历史缺口：分组/标签对比矩阵忽略该筛选，仍展示全量资源列）。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import type { ReportDetailData } from '@/domain/models/report'
import { CaseCategoryComparison } from '@/features/report-view/components/task-report-panel/case-category-comparison'
import { CaseTagComparison } from '@/features/report-view/components/task-report-panel/case-tag-comparison'

// 矩阵卡片引 VChart 在 jsdom 下无法解析（@visactor/vchart esm 子模块），
// 资源列断言不涉及图表展示，整模块替换为空实现即可（同库其它 report-view 测试口径）。
vi.mock('@/components/common/report-chart', () => ({
  ReportChart: () => null,
}))

function makeReport(): ReportDetailData {
  return {
    id: 517,
    name: '报告',
    type: 'task',
    task_name: '任务',
    status: 'published',
    created_at: '2026-12-10 10:00:00',
    summary: {
      total_cases: 2,
      completed_cases: 2,
      failed_cases: 0,
      resources: ['设备A', '设备B'],
      resource_headers: [],
      raw_data: [],
      metric_data: [
        { resource: '设备A', metrics: [{ metric: '准确率', value: 90 }] },
        { resource: '设备B', metrics: [{ metric: '准确率', value: 80 }] },
      ],
      tag_metric_data: [
        {
          resource: '设备A',
          tags: [
            {
              tag_id: '1',
              tag_name: '唤醒',
              category_id: '1',
              category_name: '唤醒',
              metrics: [{ metric: '准确率', value: 90 }],
            },
          ],
        },
        {
          resource: '设备B',
          tags: [
            {
              tag_id: '1',
              tag_name: '唤醒',
              category_id: '1',
              category_name: '唤醒',
              metrics: [{ metric: '准确率', value: 80 }],
            },
          ],
        },
      ],
      case_categories: [{ category_id: '1', category_name: '拒识' }],
      all_case_tags: [],
      all_tags: [],
      all_metrics: [{ name: '准确率' }],
      case_type_stats: [],
      device_stats: [],
      api_stats: [],
      devices: [],
      apis: [],
      cases: [],
    },
  }
}

function renderWithClient(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>)
}

describe('报告级资源筛选-分组/标签对比矩阵', () => {
  it('按用例分组对比：资源列按顶部筛选收窄', () => {
    renderWithClient(<CaseCategoryComparison report={makeReport()} filter={{ resources: ['设备B'] }} />)

    expect(screen.getByText('设备B')).toBeInTheDocument()
    expect(screen.queryByText('设备A')).not.toBeInTheDocument()
  })

  it('按用例标签对比：资源列按顶部筛选收窄', () => {
    renderWithClient(<CaseTagComparison report={makeReport()} filter={{ resources: ['设备B'] }} />)

    expect(screen.getByText('设备B')).toBeInTheDocument()
    expect(screen.queryByText('设备A')).not.toBeInTheDocument()
  })

  it('未筛选时展示全量资源列', () => {
    renderWithClient(<CaseCategoryComparison report={makeReport()} />)

    expect(screen.getByText('设备A')).toBeInTheDocument()
    expect(screen.getByText('设备B')).toBeInTheDocument()
  })
})
