/**
 * 任务筛选「被测用例」弹窗（TaskCaseFilterDialog）：
 * - 按全局算法/关键字加载用例，平铺/标签/分组三视图；
 * - 勾选、全选、分组整组勾选、确认回写与已选计数；
 * - 加载失败态可重试。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { TestCaseListItem } from '@/domain/models/testCase'
import { fetchTestCases } from '@/infrastructure/api/testcases-api'
import { TaskCaseFilterDialog } from '@/features/tasks/components/task-case-filter-dialog'

vi.mock('@/infrastructure/api/testcases-api', () => ({
  fetchTestCases: vi.fn(),
}))

function makeCase(overrides: Partial<TestCaseListItem>): TestCaseListItem {
  return {
    id: 'case-1',
    name: '用例一',
    description: null,
    groupId: 'g-1',
    groupName: '拒识组',
    tags: ['远场'],
    algorithmType: 'voice_llm',
    createdAt: null,
    updatedAt: null,
    isFavorite: false,
    deleted: false,
    deletedAt: null,
    deletedByUserId: null,
    totalDuration: 10,
    rounds: 1,
    ...overrides,
  }
}

const CASES = [
  makeCase({ id: 'case-1', name: '用例一', groupName: '拒识组', tags: ['远场'] }),
  makeCase({ id: 'case-2', name: '用例二', groupName: '唤醒组', tags: ['车载'] }),
]

function renderDialog(props: {
  open?: boolean
  value?: string[]
  algorithmType?: string | null
  onChange?: (caseIds: string[]) => void
  onOpenChange?: (open: boolean) => void
}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return render(
    <QueryClientProvider client={client}>
      <TaskCaseFilterDialog
        open={props.open ?? true}
        onOpenChange={props.onOpenChange ?? vi.fn()}
        algorithmType={props.algorithmType === undefined ? 'voice_llm' : props.algorithmType}
        value={props.value ?? []}
        onChange={props.onChange ?? vi.fn()}
      />
    </QueryClientProvider>
  )
}

describe('TaskCaseFilterDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(fetchTestCases).mockResolvedValue({
      items: CASES,
      total: 2,
      page: 1,
      pages: 1,
      perPage: 200,
    })
  })

  it('打开时按全局算法加载用例并显示已选数量', async () => {
    renderDialog({ value: ['case-1'] })
    expect(await screen.findByText('用例一')).toBeInTheDocument()
    expect(screen.getByText('用例二')).toBeInTheDocument()
    expect(screen.getByText('筛选包含所选用例的任务（可多选；已选 1 个）')).toBeInTheDocument()
    expect(fetchTestCases).toHaveBeenCalledWith(
      expect.objectContaining({ algorithmType: 'voice_llm', page: 1, perPage: 200 })
    )
  })

  it('勾选用例后确认回写并关闭弹窗', async () => {
    const onChange = vi.fn()
    const onOpenChange = vi.fn()
    renderDialog({ onChange, onOpenChange })
    await screen.findByText('用例一')

    fireEvent.click(screen.getByText('用例二'))
    expect(screen.getByRole('button', { name: /确认（已选 1 项）/ })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /确认（已选 1 项）/ }))

    expect(onChange).toHaveBeenCalledWith(['case-2'])
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it('全选当前结果并确认回写全部用例 ID', async () => {
    const onChange = vi.fn()
    renderDialog({ onChange })
    await screen.findByText('用例一')

    fireEvent.click(screen.getByRole('checkbox', { name: '全选' }))
    fireEvent.click(screen.getByRole('button', { name: /确认（已选 2 项）/ }))

    expect(onChange).toHaveBeenCalledWith(['case-1', 'case-2'])
  })

  it('搜索关键字防抖后发起查询并透传 search', async () => {
    renderDialog({})
    await screen.findByText('用例一')

    fireEvent.change(screen.getByLabelText('搜索被测用例'), {
      target: { value: '拒识' },
    })
    await waitFor(
      () =>
        expect(fetchTestCases).toHaveBeenCalledWith(
          expect.objectContaining({ search: '拒识' })
        ),
      { timeout: 3000 }
    )
  })

  it('标签视图按首个标签分组，分组头可整组勾选', async () => {
    const onChange = vi.fn()
    renderDialog({ onChange })
    await screen.findByText('用例一')

    fireEvent.click(screen.getByRole('tab', { name: '标签' }))
    expect(screen.getByText('远场')).toBeInTheDocument()
    expect(screen.getByText('车载')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('checkbox', { name: '全选 车载' }))
    expect(screen.getByRole('button', { name: /确认（已选 1 项）/ })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /确认（已选 1 项）/ }))
    expect(onChange).toHaveBeenCalledWith(['case-2'])
  })

  it('分组视图按分组名分组并统计条数', async () => {
    renderDialog({})
    await screen.findByText('用例一')

    fireEvent.click(screen.getByRole('tab', { name: '分组' }))
    expect(screen.getByText('拒识组')).toBeInTheDocument()
    expect(screen.getByText('唤醒组')).toBeInTheDocument()
    expect(screen.getAllByText('(1)')).toHaveLength(2)
    // 分组头整组勾选
    fireEvent.click(screen.getByRole('checkbox', { name: '全选 拒识组' }))
    expect(screen.getByRole('button', { name: /确认（已选 1 项）/ })).toBeInTheDocument()
  })

  it('加载失败显示错误态，点击重试重新请求', async () => {
    vi.mocked(fetchTestCases).mockRejectedValueOnce(new Error('boom'))
    renderDialog({})
    expect(await screen.findByText('用例列表加载失败，请重试')).toBeInTheDocument()

    vi.mocked(fetchTestCases).mockResolvedValue({
      items: CASES,
      total: 2,
      page: 1,
      pages: 1,
      perPage: 200,
    })
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(await screen.findByText('用例一')).toBeInTheDocument()
  })

  it('空结果展示空态文案', async () => {
    vi.mocked(fetchTestCases).mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      pages: 0,
      perPage: 200,
    })
    renderDialog({})
    expect(await screen.findByText('没有匹配的用例')).toBeInTheDocument()
  })
})
