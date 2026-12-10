/**
 * 报告顶部资源筛选条吸顶（视口固定）回归：
 * 报告页滚动容器 `.report-view-container` 自身滚动，筛选条须 sticky 固定在其视口顶部，
 * 滚动报告正文时不随内容滚走；单资源无可选项时整条不渲染（沿用原空态口径）。
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { TargetFilterBar } from '@/features/report-view/components/case-report-detail/target-filter-bar'

describe('报告顶部资源筛选条-吸顶', () => {
  it('多资源时筛选条固定在滚动视口顶部', () => {
    const onChange = vi.fn()
    const { container } = render(
      <TargetFilterBar
        resourceKeys={['设备A', '设备B']}
        headers={[]}
        selected={{}}
        onChange={onChange}
      />
    )

    const bar = container.querySelector('[data-report-target-filter]')
    expect(bar).not.toBeNull()
    expect(bar).toHaveClass('sticky')
    expect(bar).toHaveClass('top-0')
    expect(bar).toHaveClass('z-30')
  })

  it('仅单资源无可选项时不渲染筛选条', () => {
    const { container } = render(
      <TargetFilterBar resourceKeys={['设备A']} headers={[]} selected={{}} onChange={vi.fn()} />
    )

    expect(container.querySelector('[data-report-target-filter]')).toBeNull()
    expect(screen.queryByText('设备/API')).not.toBeInTheDocument()
  })
})
