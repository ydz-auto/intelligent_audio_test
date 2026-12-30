/**
 * 全局算法切换器测试（接线·壳 INT-607，02_导航栏.md §3.4）：
 * 无 algorithm:read 整钮隐藏（隐藏而非置灰）；真实 options 渲染替换 mock；
 * 持久化值不在 options（算法下线/删除）→ 静默回落「全部算法」；选中写回全局 store。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { fetchAlgorithmOptions } from '@/infrastructure/api/algorithm-api'
import { useAlgorithmStore } from '@/infrastructure/stores/algorithm-store'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { GlobalAlgorithmSwitcher } from '@/components/layout/components/global-algorithm-switcher'

vi.mock('@/infrastructure/api/authApi', () => ({
  authApi: {
    login: vi.fn(),
    getMe: vi.fn(),
    logout: vi.fn(),
    getAuthMode: vi.fn(),
  },
}))

vi.mock('@/infrastructure/api/algorithm-api', () => ({
  fetchAlgorithmOptions: vi.fn(),
}))

function makeUser(permissions: string[], roleCode = 'tester') {
  return {
    id: '1',
    username: 'u',
    displayName: 'u',
    roleName: roleCode,
    roleCode,
    permissions,
  }
}

const REAL_OPTIONS = [
  { value: 'asr-v3', name: '通用识别引擎' },
  { value: 'asr-stream', name: '流式识别引擎' },
]

function renderSwitcher() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return render(<GlobalAlgorithmSwitcher />, { wrapper })
}

const triggerName = '切换全局算法'

describe('GlobalAlgorithmSwitcher', () => {
  beforeEach(() => {
    useAuthStore.setState({ user: null })
    useAlgorithmStore.setState({ algorithmId: '' })
    vi.clearAllMocks()
  })

  it('无 algorithm:read（guest 等）：整钮隐藏', () => {
    useAuthStore.setState({ user: makeUser(['report:read'], 'guest') })
    renderSwitcher()
    expect(screen.queryByRole('button', { name: triggerName })).not.toBeInTheDocument()
  })

  it('device_admin 持 algorithm:read（仅设备关联只读）：整钮隐藏，不开放全局算法切换', () => {
    vi.mocked(fetchAlgorithmOptions).mockResolvedValue(REAL_OPTIONS)
    useAuthStore.setState({
      user: makeUser(['algorithm:read', 'device:read'], 'device_admin'),
    })
    renderSwitcher()
    expect(screen.queryByRole('button', { name: triggerName })).not.toBeInTheDocument()
  })

  it('自定义角色持 algorithm:read：正常显示（不被固定角色白名单误拒）', async () => {
    useAuthStore.setState({
      user: makeUser(['algorithm:read'], 'custom_role'),
    })
    vi.mocked(fetchAlgorithmOptions).mockResolvedValue(REAL_OPTIONS)
    useAlgorithmStore.setState({ algorithmId: 'asr-v3' })
    renderSwitcher()
    await waitFor(() => {
      expect(screen.getByRole('button', { name: triggerName })).toHaveTextContent('通用识别引擎')
    })
  })

  it('有 algorithm:read：渲染真实 options 数据（替代 mock 常量）', async () => {
    useAuthStore.setState({ user: makeUser(['algorithm:read']) })
    vi.mocked(fetchAlgorithmOptions).mockResolvedValue(REAL_OPTIONS)
    // 持久化值命中真实 options → 触发钮显示算法名
    useAlgorithmStore.setState({ algorithmId: 'asr-v3' })
    renderSwitcher()
    await waitFor(() => {
      expect(screen.getByRole('button', { name: triggerName })).toHaveTextContent('通用识别引擎')
    })
  })

  it('持久化值不在当前 options → 静默回落「全部算法」', async () => {
    useAuthStore.setState({ user: makeUser(['algorithm:read']) })
    vi.mocked(fetchAlgorithmOptions).mockResolvedValue(REAL_OPTIONS)
    // 持久化值为已下线算法
    useAlgorithmStore.setState({ algorithmId: 'asr-offline-old' })
    renderSwitcher()
    await waitFor(() => {
      expect(screen.getByRole('button', { name: triggerName })).toHaveTextContent('全部算法')
    })
  })

  it('长算法名不被顶栏挤掉：触发钮保留完整名称并给出 title，宽度上限够放 7 字名', async () => {
    useAuthStore.setState({ user: makeUser(['algorithm:read']) })
    vi.mocked(fetchAlgorithmOptions).mockResolvedValue([
      { value: 'xiao-yi', name: '小艺语音大模型' },
    ])
    useAlgorithmStore.setState({ algorithmId: 'xiao-yi' })
    renderSwitcher()

    const trigger = await screen.findByRole('button', { name: triggerName })
    await waitFor(() => {
      expect(trigger).toHaveTextContent('小艺语音大模型')
    })
    // 截断兜底：hover 可看到完整名（title 与按钮文案同源）
    expect(trigger).toHaveAttribute('title', '小艺语音大模型')
    // 尺寸契约：max-w-40(160px) 时「算法 + 名字 + 箭头」只够 6 字，
    // 必须放宽，否则长名会被截成「小艺语音大模…」
    expect(trigger.className).toContain('max-w-52')
  })

  it('打开面板选中算法 → 写回全局 store（跨组件同步点）', async () => {
    const user = userEvent.setup()
    useAuthStore.setState({ user: makeUser(['algorithm:read']) })
    vi.mocked(fetchAlgorithmOptions).mockResolvedValue(REAL_OPTIONS)
    useAlgorithmStore.setState({ algorithmId: '' })
    renderSwitcher()

    await user.click(await screen.findByRole('button', { name: triggerName }))

    await user.click(await screen.findByRole('button', { name: /通用识别引擎/ }))
    await waitFor(() => {
      expect(useAlgorithmStore.getState().algorithmId).toBe('asr-v3')
    })
  })

  it('打开面板选「全部算法」→ 清空 store（algorithmId 空串）', async () => {
    const user = userEvent.setup()
    useAuthStore.setState({ user: makeUser(['algorithm:read']) })
    vi.mocked(fetchAlgorithmOptions).mockResolvedValue(REAL_OPTIONS)
    useAlgorithmStore.setState({ algorithmId: 'asr-v3' })
    renderSwitcher()

    await user.click(await screen.findByRole('button', { name: triggerName }))

    await user.click(await screen.findByRole('button', { name: /全部算法/ }))
    await waitFor(() => {
      expect(useAlgorithmStore.getState().algorithmId).toBe('')
    })
  })
})
