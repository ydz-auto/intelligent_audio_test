/**
 * 任务筛选工具栏布局回归（约 1000px 宽缺陷修复）：
 * - 筛选行使用 flex-wrap 整齐换行（不再用固定最小列宽的网格挤压子项）
 * - 搜索框固定最小宽度，placeholder「搜索任务名称、描述或标签」完整可见
 * - 「只看收藏 / 回收站」按钮保持单行（whitespace-nowrap + shrink-0），图标不压缩
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { TasksFilterToolbar } from '@/features/tasks/components/tasks-filter-toolbar'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { fetchTaskDomainStats } from '@/infrastructure/api/tasks-api'
import { fetchAlgorithmOptions } from '@/infrastructure/api/algorithm-api'
import { fetchTestDevices } from '@/infrastructure/api/devicesApi'
import { fetchTestCases } from '@/infrastructure/api/testcases-api'

vi.mock('@/infrastructure/api/tasks-api', () => ({
  fetchTaskDomainStats: vi.fn(),
}))
vi.mock('@/infrastructure/api/algorithm-api', () => ({
  fetchAlgorithmOptions: vi.fn(),
}))
vi.mock('@/infrastructure/api/devicesApi', () => ({
  fetchTestDevices: vi.fn(),
}))
vi.mock('@/infrastructure/api/testcases-api', () => ({
  fetchTestCases: vi.fn(),
}))
vi.mock('@/infrastructure/api/tags-api', () => ({
  fetchTagsByCategory: vi.fn().mockResolvedValue([]),
}))

function renderDailyToolbar() {
  useAuthStore.setState({
    user: {
      id: '1',
      username: 'u',
      displayName: 'u',
      roleName: '',
      permissions: ['task:read', 'device:read', 'testcase:read', 'task:cherry_pick'],
    },
  })
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  render(
    <TasksFilterToolbar
      tab='daily'
      filters={{ page: 1, pageSize: 10 }}
      tagOptions={['远场', '车载']}
      onChange={() => undefined}
      onReset={() => undefined}
      onSearch={() => undefined}
      isFiltered={false}
      onStartPick={() => undefined}
    />,
    { wrapper }
  )
}

describe('TasksFilterToolbar 布局回归', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(fetchTaskDomainStats).mockResolvedValue({
      total: 0,
      status_counts: {},
      deleted_total: 0,
    } as never)
    vi.mocked(fetchAlgorithmOptions).mockResolvedValue([] as never)
    vi.mocked(fetchTestDevices).mockResolvedValue([] as never)
    vi.mocked(fetchTestCases).mockResolvedValue({ items: [], total: 0 } as never)
  })

  it('筛选行使用 flex-wrap 换行且各控件间距一致', () => {
    renderDailyToolbar()
    const search = screen.getByRole('textbox', { name: '搜索任务' })
    const searchWrapper = search.parentElement
    const filterRow = searchWrapper?.parentElement
    expect(filterRow).not.toBeNull()
    expect(filterRow?.className).toContain('flex-wrap')
    expect(filterRow?.className).toContain('gap-2')
    expect(filterRow?.className).not.toContain('grid-cols-[repeat(auto-fit')
  })

  it('搜索框有固定最小宽度以完整显示 placeholder，不被相邻筛选器挤压', () => {
    renderDailyToolbar()
    const search = screen.getByRole('textbox', { name: '搜索任务' })
    expect(search).toHaveAttribute('placeholder', '搜索任务名称、描述或标签')
    const wrapper = search.parentElement
    expect(wrapper?.className).toContain('sm:w-[240px]')
    expect(wrapper?.className).toContain('sm:shrink-0')
    expect(search.className).toContain('w-full')
    expect(search.className).not.toContain('w-[200px]')
  })

  it('「只看收藏 / 回收站」按钮单行不换行且不压缩', () => {
    renderDailyToolbar()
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
