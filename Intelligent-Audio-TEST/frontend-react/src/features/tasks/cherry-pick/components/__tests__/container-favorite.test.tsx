/**
 * 挑选合并容器收藏全局可见：
 * - 列表星标只在当前用户已收藏（favorite_user_ids 命中当前用户）时显示；
 * - 行菜单收藏/取消收藏按本人收藏态切换（is_favorite 为「任一用户收藏」，不得回退）。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ContainerFavoriteStar } from '@/features/tasks/cherry-pick/components/container-favorite-star'
import { ContainerRowActions } from '@/features/tasks/cherry-pick/components/container-row-actions'
import type { CherryPickContainer } from '@/domain/models/cherryPick'
import { useAuthStore } from '@/infrastructure/stores/auth-store'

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
    rename: { mutate: vi.fn(), isPending: false },
  }),
}))

function makeContainer(overrides: Partial<CherryPickContainer> = {}): CherryPickContainer {
  return {
    id: 601,
    name: '挑选合并容器A',
    description: null,
    executionStatus: 'completed',
    evaluationStatus: 'completed',
    totalCases: 2,
    caseCount: 2,
    failedCases: 0,
    mergeType: 'picked',
    sourceTaskCount: 1,
    sourceResultCount: 2,
    sourceTaskIds: [419],
    sourceTasks: [],
    createdAt: '2026-12-30 10:00:00',
    isFavorite: true,
    favoriteUserIds: [8],
    reports: null,
    ...overrides,
  }
}

function makeUser(id: string) {
  return {
    id,
    username: `u${id}`,
    displayName: `用户${id}`,
    roleName: 'tester',
    permissions: ['task:read'],
  }
}

describe('ContainerFavoriteStar 本人收藏星标', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('当前用户已收藏 → 显示星标', () => {
    useAuthStore.setState({ user: makeUser('7') })
    render(<ContainerFavoriteStar favoriteUserIds={[7, 8]} />)
    expect(screen.getByLabelText('已收藏')).toBeInTheDocument()
  })

  it('仅其他用户收藏 → 不显示星标（is_favorite 全局语义不参与判定）', () => {
    useAuthStore.setState({ user: makeUser('9') })
    render(<ContainerFavoriteStar favoriteUserIds={[8]} />)
    expect(screen.queryByLabelText('已收藏')).not.toBeInTheDocument()
  })

  it('缺 favorite_user_ids → 不显示星标', () => {
    useAuthStore.setState({ user: makeUser('7') })
    render(<ContainerFavoriteStar favoriteUserIds={undefined} />)
    expect(screen.queryByLabelText('已收藏')).not.toBeInTheDocument()
  })
})

function renderRowActions(container: CherryPickContainer) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return render(
    <QueryClientProvider client={client}>
      <ContainerRowActions container={container} onQuickView={vi.fn()} />
    </QueryClientProvider>
  )
}

describe('ContainerRowActions 收藏切换按本人收藏态', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAuthStore.setState({ user: makeUser('7') })
  })

  it('他人收藏（isFavorite=true 但本人不在 favoriteUserIds）→ 菜单显示「收藏」，点击调用收藏', async () => {
    renderRowActions(makeContainer({ isFavorite: true, favoriteUserIds: [8] }))
    fireEvent.click(screen.getByRole('button', { name: '挑选合并任务操作' }))
    const item = await screen.findByRole('menuitem', { name: '收藏' })
    fireEvent.click(item)
    await waitFor(() => expect(favoriteMutate).toHaveBeenCalledWith(601))
    expect(unfavoriteMutate).not.toHaveBeenCalled()
  })

  it('本人已收藏 → 菜单显示「取消收藏」，点击调用取消收藏', async () => {
    renderRowActions(makeContainer({ isFavorite: true, favoriteUserIds: [7, 8] }))
    fireEvent.click(screen.getByRole('button', { name: '挑选合并任务操作' }))
    const item = await screen.findByRole('menuitem', { name: '取消收藏' })
    fireEvent.click(item)
    await waitFor(() => expect(unfavoriteMutate).toHaveBeenCalledWith(601))
    expect(favoriteMutate).not.toHaveBeenCalled()
  })
})
