/**
 * 评估维度页分组视图单元测试（INT-1550）。
 * 空分类（维度已删光）仍渲染分组卡，「删除分类」入口可达；分类下有维度（含
 * 被筛选隐藏）时删除钮保持禁用——可删除判定按分类维度总数而非筛选后可见数。
 * 组头「涉及算法」由组内维度算法并集派生（只读，不落库）。
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import {
  GroupedDimensionList,
  type DimensionGroup,
} from '@/features/evaluation/components/grouped-dimension-list'
import type {
  Dimension,
  EvaluationCategory,
} from '@/domain/models/evaluationDimension'

const category: EvaluationCategory = {
  id: 7,
  name: '识别质量',
  description: '',
  icon: 'fas fa-folder',
}

const dimension: Dimension = {
  id: 1,
  name: '识别准确率',
  description: '',
  dimensionType: 'main',
  parentDimensionId: null,
  categoryId: 7,
  weight: 5,
  status: true,
}

function renderList(
  groups: DimensionGroup[],
  algorithmLabels?: Record<string, string>
) {
  const onDeleteCategory = vi.fn()
  render(
    <GroupedDimensionList
      groups={groups}
      selectedIds={new Set()}
      onToggleSelection={() => {}}
      canManage
      canRead
      canMoveUp={() => false}
      canMoveDown={() => false}
      weightPendingIds={new Set()}
      algorithmLabels={algorithmLabels}
      onEdit={() => {}}
      onDelete={() => {}}
      onDuplicate={() => {}}
      onAddSub={() => {}}
      onTestApi={() => {}}
      onRuleCalc={() => {}}
      onToggleStatus={() => {}}
      onMove={() => {}}
      onWeightCommit={() => {}}
      onAddDimension={() => {}}
      onEditCategory={() => {}}
      onDeleteCategory={onDeleteCategory}
    />
  )
  return { onDeleteCategory }
}

describe('GroupedDimensionList 空分类删除入口（INT-1550）', () => {
  it('空分类分组仍渲染：删除钮可用并触发 onDeleteCategory', async () => {
    const user = userEvent.setup()
    const { onDeleteCategory } = renderList([
      { key: '7', category, items: [], totalCount: 0 },
    ])

    expect(screen.getByText('识别质量')).toBeInTheDocument()
    expect(screen.getByText('该分类下暂无维度')).toBeInTheDocument()

    const deleteButton = screen.getByRole('button', {
      name: '删除分类 识别质量',
    })
    expect(deleteButton).toBeEnabled()
    await user.click(deleteButton)
    expect(onDeleteCategory).toHaveBeenCalledWith(category)
  })

  it('分类下有维度时删除钮禁用（即使筛选后组内为空）', () => {
    renderList([
      {
        key: '7',
        category,
        items: [],
        totalCount: 2,
      },
    ])

    expect(screen.getByText('0/2')).toBeInTheDocument()
    expect(screen.getByText('当前筛选下无匹配维度')).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '删除分类 识别质量' })
    ).toBeDisabled()
  })

  it('有维度的分类渲染组内维度表格', () => {
    renderList([
      {
        key: '7',
        category,
        items: [
          { ...dimension, _level: 0, _isMain: true, _parentName: '' },
        ],
        totalCount: 1,
      },
    ])

    expect(screen.getByText('识别准确率')).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '删除分类 识别质量' })
    ).toBeDisabled()
  })
})

describe('GroupedDimensionList 组头涉及算法（派生展示）', () => {
  /** 构造组内维度（主维度，可带关联算法） */
  function withAlgorithms(id: number, algorithmTypes: string[]) {
    return {
      ...dimension,
      id,
      associatedAlgorithms: algorithmTypes.map((algorithmType, index) => ({
        algorithmType,
        isDefault: index === 0,
        weight: 5,
      })),
      _level: 0 as const,
      _isMain: true,
      _parentName: '',
    }
  }

  it('组内维度算法取并集去重，按中文名展示', () => {
    renderList(
      [
        {
          key: '7',
          category,
          totalCount: 2,
          items: [
            withAlgorithms(1, ['voice_llm']),
            withAlgorithms(2, ['asr-v3', 'voice_llm']),
          ],
        },
      ],
      { voice_llm: '语音大模型', 'asr-v3': '语音识别' }
    )

    expect(
      screen.getByTitle('涉及算法：语音大模型、语音识别')
    ).toBeInTheDocument()
  })

  it('算法超过两个时折叠为 +N，title 列出全部', () => {
    renderList([
      {
        key: '7',
        category,
        totalCount: 1,
        items: [withAlgorithms(1, ['algo_a', 'algo_b', 'algo_c'])],
      },
    ])

    expect(
      screen.getByTitle('涉及算法：algo_a、algo_b、algo_c')
    ).toBeInTheDocument()
    expect(screen.getByText('+1')).toBeInTheDocument()
  })

  it('维度未关联算法时不渲染涉及算法信息', () => {
    renderList([
      {
        key: '7',
        category,
        totalCount: 1,
        items: [{ ...dimension, _level: 0, _isMain: true, _parentName: '' }],
      },
    ])

    expect(screen.queryByTitle(/^涉及算法：/)).not.toBeInTheDocument()
  })
})
