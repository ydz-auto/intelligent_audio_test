/**
 * 全局算法必选守卫单测（评审 P2）：
 * 只有「有 algorithm:read 权限 + 选项已就绪 + 命中在线算法」才放行；
 * 无权限 / 请求失败 / 加载中 / 陈旧不在线算法一律按未选处理（与任务列表页口径一致），
 * 避免音频列表筛空、设备抽屉预填无效算法。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useAlgorithmGuard } from '@/application/hooks/use-algorithm-guard'
import type { AlgorithmSwitchOption } from '@/domain/models/algorithm'
import type { AuthUser } from '@/domain/models/user'
import { useAlgorithmStore } from '@/infrastructure/stores/algorithm-store'
import { useAuthStore } from '@/infrastructure/stores/auth-store'

const fetchMock = vi.hoisted(() => vi.fn())
const toastWarningMock = vi.hoisted(() => vi.fn())

vi.mock('@/infrastructure/api/algorithm-api', () => ({
  fetchAlgorithmOptions: fetchMock,
}))

vi.mock('sonner', () => ({
  toast: {
    warning: toastWarningMock,
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}))

const OPTIONS: AlgorithmSwitchOption[] = [
  { value: 'voice_llm', name: '语音大模型' },
  { value: 'audio_sep', name: '音频分离' },
]

function makeUser(permissions: string[]): AuthUser {
  return {
    id: '7',
    username: 'tester',
    displayName: '测试用户',
    roleName: 'tester',
    permissions,
  }
}

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return { client, wrapper }
}

function queryStatus(client: QueryClient): string | undefined {
  const query = client
    .getQueryCache()
    .findAll()
    .find((q) => q.queryKey.join('/') === 'shell/algorithm/options')
  return query?.state.status
}

describe('useAlgorithmGuard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    fetchMock.mockResolvedValue(OPTIONS)
    useAuthStore.setState({ user: makeUser(['algorithm:read']) })
    useAlgorithmStore.setState({ algorithmId: 'voice_llm' })
  })

  it('有权限且选项已加载命中在线算法 → 放行并返回算法 ID', async () => {
    const { client, wrapper } = createWrapper()
    const { result } = renderHook(() => useAlgorithmGuard(), { wrapper })
    await waitFor(() => expect(result.current.algorithmId).toBe('voice_llm'))
    expect(result.current.requireAlgorithm('开始测试')).toBe('voice_llm')
    expect(toastWarningMock).not.toHaveBeenCalled()
    expect(queryStatus(client)).toBe('success')
  })

  it('已加载但持久化算法不在线（陈旧值）→ 按未选处理并提示', async () => {
    useAlgorithmStore.setState({ algorithmId: 'legacy_algo' })
    const { client, wrapper } = createWrapper()
    const { result } = renderHook(() => useAlgorithmGuard(), { wrapper })
    await waitFor(() => expect(queryStatus(client)).toBe('success'))
    expect(result.current.algorithmId).toBe('')
    expect(result.current.requireAlgorithm('开始测试')).toBeNull()
    expect(toastWarningMock).toHaveBeenCalledWith('请先在右上角选择算法后再开始测试')
  })

  it('已加载但选项为空 → 不放行任意非空 algorithmId', async () => {
    fetchMock.mockResolvedValue([])
    const { client, wrapper } = createWrapper()
    const { result } = renderHook(() => useAlgorithmGuard(), { wrapper })
    await waitFor(() => expect(queryStatus(client)).toBe('success'))
    expect(result.current.algorithmId).toBe('')
    expect(result.current.requireAlgorithm('上传音频')).toBeNull()
  })

  it('无 algorithm:read 权限（选项恒空）→ 不无条件放行，且不发起选项请求', async () => {
    useAuthStore.setState({ user: makeUser(['device:read']) })
    const { wrapper } = createWrapper()
    const { result } = renderHook(() => useAlgorithmGuard(), { wrapper })
    await new Promise((resolve) => setTimeout(resolve, 30))
    expect(fetchMock).not.toHaveBeenCalled()
    expect(result.current.algorithmId).toBe('')
    expect(result.current.requireAlgorithm('添加设备')).toBeNull()
    expect(toastWarningMock).toHaveBeenCalledWith('请先在右上角选择算法后再添加设备')
  })

  it('选项请求失败 → 校验不通过，不携带持久化值', async () => {
    fetchMock.mockRejectedValue(new Error('network'))
    const { client, wrapper } = createWrapper()
    const { result } = renderHook(() => useAlgorithmGuard(), { wrapper })
    await waitFor(() => expect(queryStatus(client)).toBe('error'))
    expect(result.current.algorithmId).toBe('')
    expect(result.current.requireAlgorithm('新增用例')).toBeNull()
    expect(toastWarningMock).toHaveBeenCalled()
  })

  it('选项加载中 → 校验不通过（不提前按非空放行）', async () => {
    fetchMock.mockReturnValue(new Promise(() => undefined))
    const { client, wrapper } = createWrapper()
    const { result } = renderHook(() => useAlgorithmGuard(), { wrapper })
    await waitFor(() => expect(queryStatus(client)).toBe('pending'))
    expect(result.current.algorithmId).toBe('')
    expect(result.current.requireAlgorithm('新增设备')).toBeNull()
  })

  it('store 为空串（全部算法）→ 统一拦截且不发起请求校验', async () => {
    useAlgorithmStore.setState({ algorithmId: '' })
    const { client, wrapper } = createWrapper()
    const { result } = renderHook(() => useAlgorithmGuard(), { wrapper })
    await waitFor(() => expect(queryStatus(client)).toBe('success'))
    expect(result.current.algorithmId).toBe('')
    expect(result.current.requireAlgorithm()).toBeNull()
    expect(toastWarningMock).toHaveBeenCalledWith('请先在右上角选择算法后再继续操作')
  })
})
