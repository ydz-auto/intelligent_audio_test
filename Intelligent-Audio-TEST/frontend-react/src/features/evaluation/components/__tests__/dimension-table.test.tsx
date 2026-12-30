/**
 * 评估维度表格权重滑块可访问名称：每行滑块以「权重：{维度名}」命名，
 * 10 行同屏（/Evaluation 实测 10 个 range 滑块）各自拥有可区分的可访问名称。
 */
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  DimensionTable,
  type HierarchicalDimension,
} from '@/features/evaluation/components/dimension-table'

const ITEMS: HierarchicalDimension[] = Array.from({ length: 10 }, (_, index) => ({
  id: index + 1,
  name: `维度 ${index + 1}`,
  description: '',
  dimensionType: 'main',
  parentDimensionId: null,
  categoryId: null,
  weight: 5,
  status: true,
  apiStatus: 'online',
  _level: 0,
  _isMain: true,
  _parentName: '',
}))

function renderTable() {
  render(
    <DimensionTable
      items={ITEMS}
      selectedIds={new Set()}
      onToggleSelection={vi.fn()}
      onToggleSelectAll={vi.fn()}
      categories={[]}
      canManage
      canRead
      canMoveUp={() => false}
      canMoveDown={() => false}
      weightPendingIds={new Set()}
      onEdit={vi.fn()}
      onDelete={vi.fn()}
      onDuplicate={vi.fn()}
      onAddSub={vi.fn()}
      onTestApi={vi.fn()}
      onRuleCalc={vi.fn()}
      onToggleStatus={vi.fn()}
      onMove={vi.fn()}
      onWeightCommit={vi.fn()}
    />
  )
}

describe('DimensionTable 权重滑块可访问名称', () => {
  beforeEach(() => {
    // jsdom 默认 rect 为 0，Base UI Slider 会隐藏拇指并跳过无障碍树，需提供可测量尺寸
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 100,
      height: 10,
      top: 0,
      left: 0,
      right: 100,
      bottom: 10,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect)
  })

  it('10 个滑块全部带可区分的中文 accessible name', async () => {
    renderTable()

    const sliders = await screen.findAllByRole('slider')
    expect(sliders).toHaveLength(10)
    sliders.forEach((slider, index) => {
      expect(slider).toHaveAccessibleName(`权重：维度 ${index + 1}`)
    })
  })
})
