/**
 * 音频筛选工具栏 · 标签 facet 测试：搜索过滤、按分类分组（未分类兜底）、
 * 每标签独立 AND/OR 模式（点击三态循环 + 徽标切换）。
 */
import { useState } from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { TagCategoryGroup } from '@/domain/models/testTag'
import { AudioFilterToolbar } from '@/features/audio-import/components/audio-filter-toolbar'
import type { AudioListFilters } from '@/features/audio-import/types'

const FILTERS: AudioListFilters = {
  search: '',
  format: null,
  audioType: null,
  sampleRate: null,
  duration: null,
  tags: [],
  tagModes: {},
  visibility: null,
}

const TAGS = ['Backchannel-好', 'Backchannel-嗯', '情绪-高兴', '孤立标签']

function tag(id: number, name: string, categoryId: number | null, categoryName: string | null) {
  return {
    id,
    name,
    description: null,
    color: null,
    categoryId,
    categoryName,
    createdAt: null,
    updatedAt: null,
  }
}

const TAG_GROUPS: TagCategoryGroup[] = [
  {
    category: {
      id: 1,
      name: 'Backchannel',
      description: null,
      color: null,
      sortOrder: 1,
      tagCount: 2,
      createdAt: null,
      updatedAt: null,
    },
    tags: [tag(1, 'Backchannel-好', 1, 'Backchannel'), tag(2, 'Backchannel-嗯', 1, 'Backchannel')],
  },
  {
    category: {
      id: 2,
      name: '情绪',
      description: null,
      color: null,
      sortOrder: 2,
      tagCount: 1,
      createdAt: null,
      updatedAt: null,
    },
    tags: [tag(3, '情绪-高兴', 2, '情绪')],
  },
]

function renderToolbar(overrides: { filters?: Partial<AudioListFilters>; onChange?: (next: AudioListFilters) => void } = {}) {
  const onChange = overrides.onChange ?? vi.fn()
  render(
    <AudioFilterToolbar
      filters={{ ...FILTERS, ...overrides.filters }}
      tags={TAGS}
      tagGroups={TAG_GROUPS}
      onChange={onChange}
      onReset={vi.fn()}
      isFiltered={false}
    />
  )
  return { onChange }
}

async function openTagFacet() {
  await userEvent.click(screen.getByRole('button', { name: /标签/ }))
}

/** 受控包装：onChange 回写 filters，便于验证点击三态循环的连续交互 */
function renderStateful(initial: Partial<AudioListFilters> = {}) {
  const onChange = vi.fn()
  function Harness() {
    const [filters, setFilters] = useState<AudioListFilters>({ ...FILTERS, ...initial })
    return (
      <AudioFilterToolbar
        filters={filters}
        tags={TAGS}
        tagGroups={TAG_GROUPS}
        onChange={(next) => {
          onChange(next)
          setFilters(next)
        }}
        onReset={vi.fn()}
        isFiltered={false}
      />
    )
  }
  render(<Harness />)
  return { onChange }
}

describe('AudioFilterToolbar 标签 facet', () => {
  it('按分类分组展示，未命中分类的标签落「未分类」', async () => {
    renderToolbar()
    await openTagFacet()

    expect(screen.getByText('Backchannel')).toBeInTheDocument()
    expect(screen.getByText('情绪')).toBeInTheDocument()
    expect(screen.getByText('未分类')).toBeInTheDocument()
    expect(screen.getByText('孤立标签')).toBeInTheDocument()
  })

  it('搜索框按标签名过滤选项', async () => {
    renderToolbar()
    await openTagFacet()

    await userEvent.type(screen.getByRole('textbox', { name: '搜索标签' }), '高')

    expect(screen.getByText('情绪-高兴')).toBeInTheDocument()
    expect(screen.queryByText('Backchannel-好')).not.toBeInTheDocument()
    expect(screen.queryByText('孤立标签')).not.toBeInTheDocument()
  })

  it('搜索框也可按分类名命中该分类下标签', async () => {
    renderToolbar()
    await openTagFacet()

    await userEvent.type(screen.getByRole('textbox', { name: '搜索标签' }), 'back')

    expect(screen.getByText('Backchannel-好')).toBeInTheDocument()
    expect(screen.getByText('Backchannel-嗯')).toBeInTheDocument()
    expect(screen.queryByText('情绪-高兴')).not.toBeInTheDocument()
  })

  it('无匹配时显示「没有找到匹配的标签」', async () => {
    renderToolbar()
    await openTagFacet()

    await userEvent.type(screen.getByRole('textbox', { name: '搜索标签' }), '不存在')

    expect(screen.getByText('没有找到匹配的标签')).toBeInTheDocument()
  })

  it('点击未选标签加入筛选，默认「满足所有（AND）」并显示徽标', async () => {
    const { onChange } = renderStateful()
    await openTagFacet()

    await userEvent.click(screen.getByRole('button', { name: '情绪-高兴' }))

    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({
        tags: ['情绪-高兴'],
        tagModes: { '情绪-高兴': 'and' },
      })
    )
    expect(screen.getByText('AND')).toBeInTheDocument()
  })

  it('已选标签点击循环：AND → OR → 移除（每标签独立模式）', async () => {
    const { onChange } = renderStateful()
    await openTagFacet()
    const row = () => screen.getByRole('button', { name: '情绪-高兴' })

    await userEvent.click(row())
    await userEvent.click(row())
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({
        tags: ['情绪-高兴'],
        tagModes: { '情绪-高兴': 'or' },
      })
    )
    expect(screen.getByText('OR')).toBeInTheDocument()

    await userEvent.click(row())
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ tags: [], tagModes: {} })
    )
    expect(screen.queryByText('OR')).not.toBeInTheDocument()
    expect(screen.queryByText('AND')).not.toBeInTheDocument()
  })

  it('点击 AND/OR 徽标可单独切换该标签模式', async () => {
    const { onChange } = renderStateful({
      tags: ['情绪-高兴', '孤立标签'],
      tagModes: { '情绪-高兴': 'and', '孤立标签': 'or' },
    })
    await openTagFacet()

    await userEvent.click(
      screen.getByRole('button', { name: /情绪-高兴 匹配模式/ })
    )

    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({
        tags: ['情绪-高兴', '孤立标签'],
        tagModes: { '情绪-高兴': 'or', '孤立标签': 'or' },
      })
    )
  })

  it('保留其他已选标签（多选追加，不改动原有模式）', async () => {
    const { onChange } = renderStateful({
      tags: ['孤立标签'],
      tagModes: { '孤立标签': 'or' },
    })
    await openTagFacet()

    await userEvent.click(screen.getByRole('button', { name: '情绪-高兴' }))

    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({
        tags: ['孤立标签', '情绪-高兴'],
        tagModes: { '孤立标签': 'or', '情绪-高兴': 'and' },
      })
    )
  })
})
