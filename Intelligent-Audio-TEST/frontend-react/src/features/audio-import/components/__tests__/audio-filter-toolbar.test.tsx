/**
 * 音频筛选工具栏 · 标签 facet 测试：搜索过滤、按分类分组（未分类兜底）、多选回调。
 */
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
  tagMode: 'or',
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

  it('勾选标签追加到 filters.tags', async () => {
    const { onChange } = renderToolbar({ filters: { tags: ['孤立标签'] } })
    await openTagFacet()

    await userEvent.click(screen.getByRole('checkbox', { name: '情绪-高兴' }))

    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({ tags: ['孤立标签', '情绪-高兴'] })
    )
  })
})
