/**
 * 算法卡片网格访问收敛（P3）：
 * - 持 algorithm:read 且非 device_admin → 展示算法卡片并可点击切换全局算法；
 * - device_admin 仅因设备关联持 algorithm:read → 只读降级、不可切换、不拉取定义；
 * - 无 algorithm:read（guest）→ 只读降级、不拉取定义。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { AlgorithmCardGrid } from '@/components/algorithm-card-grid'
import { fetchAlgorithmDefinitions } from '@/infrastructure/api/reports-api'
import { useAlgorithmStore } from '@/infrastructure/stores/algorithm-store'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import type { AuthUser } from '@/domain/models/user'
import type { ReportAlgorithmDefinition } from '@/domain/models/report'

vi.mock('@/infrastructure/api/reports-api', () => ({
  fetchAlgorithmDefinitions: vi.fn(),
}))

function makeUser(roleCode: string, permissions: string[]): AuthUser {
  return {
    id: '1',
    username: roleCode,
    displayName: roleCode,
    roleName: roleCode,
    roleCode,
    permissions,
  }
}

const DEFINITIONS: ReportAlgorithmDefinition[] = [
  {
    type: 'asr-v3',
    name: '通用识别引擎',
    groupName: '识别',
    description: '默认识别算法',
    status: 'online',
  },
]

function renderGrid() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return render(<AlgorithmCardGrid title='当前算法' />, { wrapper })
}

describe('AlgorithmCardGrid 算法访问收敛', () => {
  beforeEach(() => {
    useAuthStore.setState({ user: null })
    useAlgorithmStore.setState({ algorithmId: '' })
    vi.mocked(fetchAlgorithmDefinitions).mockReset()
    vi.mocked(fetchAlgorithmDefinitions).mockResolvedValue(DEFINITIONS)
  })

  it('device_admin 持 algorithm:read → 只读降级、不显示可切换卡片、不拉取定义', async () => {
    useAuthStore.setState({
      user: makeUser('device_admin', ['algorithm:read', 'device:read']),
    })
    renderGrid()

    expect(
      screen.getByText('当前账号不开放算法切换，仅显示存储值')
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /全部算法/ })).not.toBeInTheDocument()
    await waitFor(() => expect(fetchAlgorithmDefinitions).not.toHaveBeenCalled())
  })

  it('tester 持 algorithm:read → 展示定义卡片，点击切换全局算法', async () => {
    const user = userEvent.setup()
    useAuthStore.setState({
      user: makeUser('tester', ['algorithm:read']),
    })
    renderGrid()

    const card = await screen.findByRole('button', { name: /通用识别引擎/ })
    await user.click(card)
    expect(useAlgorithmStore.getState().algorithmId).toBe('asr-v3')
    expect(fetchAlgorithmDefinitions).toHaveBeenCalledTimes(1)
  })

  it('自定义角色持 algorithm:read → 同样可切换（不被固定角色白名单误拒）', async () => {
    useAuthStore.setState({
      user: makeUser('custom_role', ['algorithm:read']),
    })
    renderGrid()
    expect(
      await screen.findByRole('button', { name: /通用识别引擎/ })
    ).toBeInTheDocument()
  })

  it('guest 无 algorithm:read → 只读降级、不拉取定义', async () => {
    useAuthStore.setState({ user: makeUser('guest', ['report:read']) })
    renderGrid()
    expect(
      screen.getByText('当前账号不开放算法切换，仅显示存储值')
    ).toBeInTheDocument()
    await waitFor(() => expect(fetchAlgorithmDefinitions).not.toHaveBeenCalled())
  })
})
