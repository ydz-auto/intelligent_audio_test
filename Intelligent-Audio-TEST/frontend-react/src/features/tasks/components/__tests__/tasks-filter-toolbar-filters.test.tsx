/**
 * 任务筛选工具栏：被测设备/被测用例入口、页签裁剪、自定义时间受控回写、搜索框态同步。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState, type ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { TasksFilterToolbar } from '@/features/tasks/components/tasks-filter-toolbar'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { fetchTaskDomainStats } from '@/infrastructure/api/tasks-api'
import { fetchAlgorithmOptions } from '@/infrastructure/api/algorithm-api'
import { fetchTestDevices } from '@/infrastructure/api/devicesApi'
import { fetchTestCases } from '@/infrastructure/api/testcases-api'
import type { TaskListFilters } from '@/application/tasks/use-tasks-list'
import type { TasksTabKey } from '@/features/tasks/constants'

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

function makeUser(permissions: string[]) {
  return { id: '1', username: 'u', displayName: 'u', roleName: '', permissions }
}

function renderToolbar(
  tab: TasksTabKey,
  filters: TaskListFilters,
  permissions: string[],
  onChange: (next: TaskListFilters) => void = () => undefined,
  algorithmType?: string | null
) {
  useAuthStore.setState({ user: makeUser(permissions) })
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return render(
    <TasksFilterToolbar
      tab={tab}
      filters={filters}
      algorithmType={algorithmType}
      tagOptions={['远场', '车载']}
      onChange={onChange}
      onReset={() => undefined}
      onSearch={() => undefined}
      isFiltered={false}
      onStartPick={() => undefined}
    />,
    { wrapper }
  )
}

/** 受控外壳：onChange 回写 filters，便于验证选择时间范围后的联动展开/收起 */
function StatefulToolbar({ initial }: { initial: TaskListFilters }) {
  useAuthStore.setState({ user: makeUser(['task:read']) })
  const [filters, setFilters] = useState(initial)
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return (
    <QueryClientProvider client={client}>
      <TasksFilterToolbar
        tab='daily'
        filters={filters}
        tagOptions={[]}
        onChange={setFilters}
        onReset={() => setFilters({ page: 1, pageSize: 10 })}
        onSearch={() => undefined}
        isFiltered={false}
      />
    </QueryClientProvider>
  )
}

describe('TasksFilterToolbar 筛选扩展', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(fetchTaskDomainStats).mockResolvedValue({
      total: 0,
      status_counts: {},
      deleted_total: 0,
    } as never)
    vi.mocked(fetchAlgorithmOptions).mockResolvedValue([] as never)
    vi.mocked(fetchTestDevices).mockResolvedValue([
      { id: 11, name: '设备A', serialNumber: 'SN-A', supportedAlgorithms: ['voice_llm'] },
      { id: 12, name: '设备B', serialNumber: 'SN-B', supportedAlgorithms: ['other_alg'] },
    ] as never)
    vi.mocked(fetchTestCases).mockResolvedValue({
      items: [
        {
          id: 'case-1',
          name: '用例一',
          groupName: '组一',
          tags: ['标签A'],
        },
      ],
      total: 1,
    } as never)
  })

  it('日常页签显示执行状态/标签/被测设备/被测用例，已发布页签裁剪', () => {
    const { unmount } = renderToolbar('daily', { page: 1, pageSize: 10 }, [
      'task:read',
      'device:read',
      'testcase:read',
    ])
    expect(screen.getByRole('button', { name: /执行状态/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /^标签/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /被测设备/ })).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '按被测用例筛选' })
    ).toBeInTheDocument()
    unmount()

    renderToolbar('published', { page: 1, pageSize: 10 }, [
      'task:read',
      'device:read',
      'testcase:read',
    ])
    expect(screen.queryByRole('button', { name: /执行状态/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^标签/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /被测设备/ })).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '按被测用例筛选' })
    ).not.toBeInTheDocument()
  })

  it('自定义时间日期输入受控并回写 startDate/endDate', () => {
    const onChange = vi.fn()
    renderToolbar(
      'daily',
      {
        page: 1,
        pageSize: 10,
        timeRange: 'custom',
        startDate: '2026-10-01',
        endDate: '2026-10-15',
      },
      ['task:read'],
      onChange
    )
    // 自定义时间范围渲染即自动展开高级区，无需手动点「展开」
    expect(screen.getByRole('button', { name: /收起/ })).toHaveAttribute('aria-expanded', 'true')
    const start = screen.getByLabelText('开始日期') as HTMLInputElement
    const end = screen.getByLabelText('结束日期') as HTMLInputElement
    expect(start.value).toBe('2026-10-01')
    expect(end.value).toBe('2026-10-15')

    fireEvent.change(start, { target: { value: '2026-10-05' } })
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ startDate: '2026-10-05', endDate: '2026-10-15' })
    )
  })

  it('开始日期晚于结束日期时禁用查询并提示', () => {
    renderToolbar(
      'daily',
      {
        page: 1,
        pageSize: 10,
        timeRange: 'custom',
        startDate: '2026-10-20',
        endDate: '2026-10-15',
      },
      ['task:read']
    )
    expect(screen.getByText('开始日期不能晚于结束日期')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '查询' })).toBeDisabled()
  })

  it('选择「自定义」时间范围后日期输入自动可见；切回非自定义自动收起', async () => {
    const user = userEvent.setup()
    render(<StatefulToolbar initial={{ page: 1, pageSize: 10 }} />)
    expect(screen.queryByLabelText('开始日期')).not.toBeInTheDocument()

    await user.click(screen.getByRole('combobox', { name: '时间范围' }))
    await user.click(await screen.findByRole('option', { name: '自定义' }))
    expect(screen.getByLabelText('开始日期')).toBeInTheDocument()
    expect(screen.getByLabelText('结束日期')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /收起/ })).toHaveAttribute('aria-expanded', 'true')

    await user.click(screen.getByRole('combobox', { name: '时间范围' }))
    await user.click(await screen.findByRole('option', { name: '全部时间' }))
    expect(screen.queryByLabelText('开始日期')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /展开/ })).toHaveAttribute('aria-expanded', 'false')
  })

  it('自定义态手动收起后保持收起，手动再展开仍可用', async () => {
    const user = userEvent.setup()
    render(<StatefulToolbar initial={{ page: 1, pageSize: 10 }} />)
    await user.click(screen.getByRole('combobox', { name: '时间范围' }))
    await user.click(await screen.findByRole('option', { name: '自定义' }))
    await user.click(screen.getByRole('button', { name: /收起/ }))
    expect(screen.queryByLabelText('开始日期')).not.toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /展开/ }))
    expect(screen.getByLabelText('开始日期')).toBeInTheDocument()
  })

  it('高级筛选徽标计数与高级区实际项数一致（仅自定义日期 1 项），手动展开/收起可用', () => {
    renderToolbar('daily', { page: 1, pageSize: 10 }, ['task:read'])
    const toggle = screen.getByRole('button', { name: /展开/ })
    expect(within(toggle).getByText('1')).toBeInTheDocument()
    expect(toggle).not.toHaveTextContent('2')

    fireEvent.click(toggle)
    expect(
      screen.getByText('选择「自定义」时间范围后，此处显示开始/结束日期')
    ).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /收起/ }))
    expect(
      screen.queryByText('选择「自定义」时间范围后，此处显示开始/结束日期')
    ).not.toBeInTheDocument()
  })

  it('外部 search 变化时同步搜索框文案', () => {
    const { rerender } = renderToolbar(
      'daily',
      { page: 1, pageSize: 10, search: '旧关键字' },
      ['task:read']
    )
    const input = screen.getByLabelText('搜索任务') as HTMLInputElement
    expect(input.value).toBe('旧关键字')

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    useAuthStore.setState({ user: makeUser(['task:read']) })
    rerender(
      <QueryClientProvider client={client}>
        <TasksFilterToolbar
          tab='daily'
          filters={{ page: 1, pageSize: 10 }}
          tagOptions={[]}
          onChange={() => undefined}
          onReset={() => undefined}
          onSearch={() => undefined}
          isFiltered={false}
        />
      </QueryClientProvider>
    )
    expect(
      (screen.getByLabelText('搜索任务') as HTMLInputElement).value
    ).toBe('')
  })

  it('被测设备候选与被测用例候选按当前算法收敛', async () => {
    renderToolbar(
      'daily',
      { page: 1, pageSize: 10 },
      ['task:read', 'device:read', 'testcase:read'],
      () => undefined,
      'voice_llm'
    )
    fireEvent.click(screen.getByRole('button', { name: /被测设备/ }))
    const popover = await screen.findByRole('dialog')
    expect(await within(popover).findByText('设备A')).toBeInTheDocument()
    expect(within(popover).queryByText('设备B')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '按被测用例筛选' }))
    await waitFor(() => {
      expect(vi.mocked(fetchTestCases)).toHaveBeenCalledWith(
        expect.objectContaining({ algorithmType: 'voice_llm' })
      )
    })
  })

  it('被测用例弹窗选择后回写 caseIds', async () => {
    const onChange = vi.fn()
    renderToolbar('daily', { page: 1, pageSize: 10 }, ['task:read', 'testcase:read'], onChange)
    fireEvent.click(screen.getByRole('button', { name: '按被测用例筛选' }))
    await waitFor(() => {
      expect(screen.getByText('用例一')).toBeInTheDocument()
    })
    const checkboxes = screen.getAllByRole('checkbox')
    // 第一个为全选，第二个为用例行
    fireEvent.click(checkboxes[1])
    fireEvent.click(screen.getByRole('button', { name: /确认（已选 1 项）/ }))
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ caseIds: ['case-1'] })
    )
  })
})
