/**
 * 任务行菜单收藏态（收藏全局可见）：
 * 菜单星标实心/空心与收藏/取消收藏文案按「当前用户是否已收藏」判定
 * （favorite_user_ids 命中当前用户），不能按 isFavorite（任一用户收藏）或列表非空。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { TaskListItem } from '@/domain/models/task'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { TaskRowActions } from '@/features/tasks/components/task-row-actions'

const favoriteMutate = vi.hoisted(() => vi.fn())
const unfavoriteMutate = vi.hoisted(() => vi.fn())

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
}))

vi.mock('@/application/hooks/use-permissions', () => ({
  usePermissions: () => ({ hasPermission: (p: string) => p === 'task:read' }),
}))

vi.mock('@/application/tasks/use-task-actions', () => ({
  useTaskActions: () => ({
    remove: { mutateAsync: vi.fn(), isPending: false },
    favorite: { mutate: favoriteMutate, isPending: false },
    unfavorite: { mutate: unfavoriteMutate, isPending: false },
    restore: { mutateAsync: vi.fn(), isPending: false },
    purge: { mutateAsync: vi.fn(), isPending: false },
    control: { mutateAsync: vi.fn(), isPending: false },
    stop: { mutateAsync: vi.fn(), isPending: false },
  }),
}))

function makeTask(overrides: Partial<TaskListItem> = {}): TaskListItem {
  return {
    id: 11,
    name: '收藏任务',
    description: null,
    status: 'completed',
    executionStatus: 'completed',
    evaluationStatus: 'completed',
    deviceTypes: [],
    config: {},
    algorithmType: null,
    algorithmParams: null,
    startedAt: null,
    completedAt: null,
    totalCases: 1,
    caseCount: 1,
    deviceCount: 0,
    completedCases: 1,
    failedCases: 0,
    apiCount: 0,
    tags: [],
    createdAt: '2026-12-30T02:00:00',
    updatedAt: '2026-12-30T02:01:00',
    isFavorite: true,
    favoriteUserIds: [8],
    isCherryPick: false,
    mergeType: null,
    sourceTaskCount: null,
    sourceResultCount: null,
    deleted: false,
    deletedAt: null,
    deletedByUserId: null,
    reports: null,
    devices: [],
    apis: [],
    sourceTasks: [],
    ...overrides,
  }
}

function renderActions(task: TaskListItem) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return render(
    <QueryClientProvider client={client}>
      <TaskRowActions
        task={task}
        onQuickView={vi.fn()}
        onReexecute={vi.fn()}
      />
    </QueryClientProvider>
  )
}

async function openMenu() {
  fireEvent.click(screen.getByRole('button', { name: '任务操作' }))
  return screen.findByRole('menuitem', { name: /收藏/ })
}

describe('TaskRowActions 收藏菜单按本人收藏态', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAuthStore.setState({
      user: {
        id: '7',
        username: 'u7',
        displayName: '用户7',
        roleName: 'tester',
        permissions: ['task:read'],
      },
    })
  })

  it('仅他人收藏（isFavorite=true）→ 显示「收藏」与空心星', async () => {
    renderActions(makeTask({ isFavorite: true, favoriteUserIds: [8] }))
    const item = await openMenu()
    expect(item).toHaveTextContent('收藏')
    expect(item).not.toHaveTextContent('取消收藏')
    expect(item.querySelector('svg')?.getAttribute('class') ?? '').not.toContain(
      'fill-current'
    )
  })

  it('本人已收藏 → 显示「取消收藏」与实心星，点击调用取消收藏', async () => {
    renderActions(makeTask({ isFavorite: true, favoriteUserIds: [7, 8] }))
    const item = await openMenu()
    expect(item).toHaveTextContent('取消收藏')
    expect(item.querySelector('svg')?.getAttribute('class') ?? '').toContain(
      'fill-current'
    )
    fireEvent.click(item)
    await waitFor(() => expect(unfavoriteMutate).toHaveBeenCalledWith(11))
    expect(favoriteMutate).not.toHaveBeenCalled()
  })

  it('缺 favoriteUserIds 即使 isFavorite=true 也按未收藏显示「收藏」并调用收藏', async () => {
    renderActions(makeTask({ isFavorite: true, favoriteUserIds: undefined }))
    const item = await openMenu()
    expect(item).toHaveTextContent('收藏')
    expect(item).not.toHaveTextContent('取消收藏')
    fireEvent.click(item)
    await waitFor(() => expect(favoriteMutate).toHaveBeenCalledWith(11))
    expect(unfavoriteMutate).not.toHaveBeenCalled()
  })
})
