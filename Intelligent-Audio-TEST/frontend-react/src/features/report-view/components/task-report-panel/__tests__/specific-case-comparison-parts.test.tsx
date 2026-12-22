/**
 * specific-case-comparison/parts 纯展示子组件与口径工具单测。
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import type { MergedReportCase } from '@/application/report-view/report-case-view-model'
import type { ReportCaseItem } from '@/domain/models/report'

import {
  NodeCases,
  ReportGroupHeader,
  StatusDot,
  overallStatusOf,
  resourceStatus,
  resourceStatusLabel,
  resourceStatusVariant,
  scopeCaseItemByTarget,
} from '../specific-case-comparison/parts'

function caseItem(patch: Partial<ReportCaseItem> = {}): ReportCaseItem {
  return {
    id: 'c1',
    name: '用例一',
    tags: [],
    metrics: {},
    results: [],
    audios: [],
    ...patch,
  }
}

describe('状态归一', () => {
  it('overallStatusOf 按 failed/skipped/warning/pass 优先级归并', () => {
    expect(overallStatusOf(caseItem({ results: [{ resource: 'r1', status: 'failed' }] }))).toBe('fail')
    expect(overallStatusOf(caseItem({ results: [{ resource: 'r1', status: '已跳过' }] }))).toBe('skip')
    expect(overallStatusOf(caseItem({ results: [{ resource: 'r1', status: '警告' }] }))).toBe('warning')
    expect(overallStatusOf(caseItem({ results: [{ resource: 'r1', status: 'completed' }] }))).toBe('pass')
    expect(overallStatusOf(caseItem({ results: [] }))).toBe('unknown')
    expect(overallStatusOf(caseItem({
      results: [{ resource: 'r1', status: 'completed' }, { resource: 'r2', status: '失败' }],
    }))).toBe('fail')
  })

  it('resourceStatus / label / variant 中英文枚举归一', () => {
    expect(resourceStatus('completed')).toBe('pass')
    expect(resourceStatus('已完成')).toBe('pass')
    expect(resourceStatus('执行失败')).toBe('fail')
    expect(resourceStatus('warning')).toBe('warning')
    expect(resourceStatus('weird')).toBe('unknown')
    expect(resourceStatusLabel('success')).toBe('成功')
    expect(resourceStatusLabel('执行中')).toBe('执行中')
    expect(resourceStatusLabel('skipped')).toBe('已跳过')
    expect(resourceStatusLabel('weird')).toBe('weird')
    expect(resourceStatusLabel(undefined)).toBe('未知')
    expect(resourceStatusVariant('completed')).toBe('secondary')
    expect(resourceStatusVariant('failed')).toBe('destructive')
    expect(resourceStatusVariant('warning')).toBe('warning')
    expect(resourceStatusVariant('pending')).toBe('outline')
  })
})

describe('scopeCaseItemByTarget', () => {
  const headers = [{ key: 'd1', label: '设备1' }, { key: 'd2', label: '设备2' }]

  it('按资源筛选裁剪 results / metrics / resourceLogs', () => {
    const item = caseItem({
      results: [{ resource: 'd1', status: 'completed' }, { resource: 'd2', status: 'failed' }],
      metrics: [{ resource: 'd1', metrics: [] }, { resource: 'd2', metrics: [] }],
    }) as ReportCaseItem & { resourceLogs?: Record<string, string> }
    item.resourceLogs = { d1: 'log1', d2: 'log2' }
    const scoped = scopeCaseItemByTarget(item, headers, { resources: ['d1'] })
    expect(scoped?.results).toEqual([{ resource: 'd1', status: 'completed' }])
    expect(scoped?.metrics).toEqual([{ resource: 'd1', metrics: [] }])
    expect((scoped as typeof item).resourceLogs).toEqual({ d1: 'log1' })
  })

  it('原有资源全部被筛掉时返回 null', () => {
    const item = caseItem({ results: [{ resource: 'd2', status: 'completed' }] })
    expect(scopeCaseItemByTarget(item, headers, { resources: ['d1'] })).toBeNull()
  })

  it('原本没有资源的用例保持返回', () => {
    const item = caseItem({ results: [], metrics: {} })
    expect(scopeCaseItemByTarget(item, headers, { resources: ['d1'] })).toEqual(item)
  })
})

describe('展示组件', () => {
  it('StatusDot 按状态映射色点', () => {
    const { container } = render(<StatusDot status='fail' />)
    expect(container.firstElementChild?.className).toContain('bg-destructive')
  })

  it('ReportGroupHeader 展示组名、分类与用例数', () => {
    render(
      <ReportGroupHeader
        group={{ label: '分组一', color: '#ff0000', categoryName: '分类A', cases: [{}, {}] } as never}
      />
    )
    expect(screen.getByText('分组一')).toBeInTheDocument()
    expect(screen.getByText('分类A')).toBeInTheDocument()
    expect(screen.getByText('2 个用例')).toBeInTheDocument()
  })

  it('NodeCases 分页加载更多', async () => {
    const user = userEvent.setup()
    const cases = Array.from({ length: 25 }, (_, i) => ({ id: `c${i}` })) as MergedReportCase[]
    const renderOrgLayer = (shown: MergedReportCase[]) => (
      <div data-testid='shown'>{shown.length}</div>
    )
    render(
      <NodeCases
        cases={cases}
        leaf={{ view: 'case' }}
        renderOrgLayer={renderOrgLayer}
      />
    )
    expect(screen.getByTestId('shown')).toHaveTextContent('20')
    await user.click(screen.getByRole('button', { name: /加载更多（剩余 5）/ }))
    expect(screen.getByTestId('shown')).toHaveTextContent('25')
    expect(screen.queryByRole('button', { name: /加载更多/ })).not.toBeInTheDocument()
  })

  it('NodeCases 用例不足一页不渲染加载更多', () => {
    render(
      <NodeCases
        cases={[{ id: 'c1' }] as MergedReportCase[]}
        leaf={{ view: 'case' }}
        renderOrgLayer={(shown) => <span>{shown.length}</span>}
      />
    )
    expect(screen.queryByRole('button', { name: /加载更多/ })).not.toBeInTheDocument()
    expect(screen.getByText('1')).toBeInTheDocument()
  })
})
