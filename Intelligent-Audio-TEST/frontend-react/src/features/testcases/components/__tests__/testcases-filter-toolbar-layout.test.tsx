/**
 * 用例筛选工具栏布局回归（与任务页同源修复）：
 * - 搜索框固定最小宽度，不被相邻 facet 挤压
 * - 「只看收藏 / 回收站」按钮保持单行（whitespace-nowrap + shrink-0），图标不压缩
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { TestCaseGroup } from '@/domain/models/testCaseGroup'
import type { TestCaseListItem } from '@/domain/models/testCase'
import { TestCasesFilterToolbar } from '@/features/testcases/components/testcases-filter-toolbar'
import { useAuthStore } from '@/infrastructure/stores/auth-store'

const GROUPS: TestCaseGroup[] = []
const CASES: TestCaseListItem[] = []

function renderToolbar() {
  useAuthStore.setState({
    user: {
      id: '1',
      username: 'u',
      displayName: 'u',
      roleName: '',
      permissions: ['*'],
    },
  })
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  render(
    <QueryClientProvider client={client}>
      <TestCasesFilterToolbar
        filters={{ page: 1, pageSize: 10 } as never}
        onChange={vi.fn()}
        onReset={vi.fn()}
        isFiltered={false}
        groups={GROUPS}
        tags={[]}
        dimensions={[]}
        tagCategories={[]}
        onUpdateTag={vi.fn().mockResolvedValue(undefined)}
        onDeleteTag={vi.fn().mockResolvedValue(undefined)}
        onCopyTag={vi.fn().mockResolvedValue(undefined)}
        cases={CASES}
        onRestoreAll={vi.fn()}
      />
    </QueryClientProvider>
  )
}

describe('TestCasesFilterToolbar 布局回归', () => {
  it('搜索框有固定最小宽度以完整显示 placeholder', () => {
    renderToolbar()
    const search = screen.getByRole('textbox', { name: '搜索用例' })
    expect(search).toHaveAttribute('placeholder', '搜索用例名称或描述')
    const wrapper = search.parentElement
    expect(wrapper?.className).toContain('sm:w-[240px]')
    expect(wrapper?.className).toContain('sm:shrink-0')
    expect(search.className).toContain('w-full')
    expect(search.className).not.toContain('w-[200px]')
  })

  it('「只看收藏 / 回收站」按钮单行不换行且不压缩', () => {
    renderToolbar()
    const favorite = screen.getByRole('button', { name: '只看收藏' })
    const trash = screen.getByRole('button', { name: '回收站' })
    for (const button of [favorite, trash]) {
      expect(button.className).toContain('whitespace-nowrap')
      expect(button.className).toContain('shrink-0')
      const icon = button.querySelector('svg')
      expect(icon?.getAttribute('class') ?? '').toContain('shrink-0')
    }
    expect(favorite.parentElement?.className).toContain('shrink-0')
  })
})
