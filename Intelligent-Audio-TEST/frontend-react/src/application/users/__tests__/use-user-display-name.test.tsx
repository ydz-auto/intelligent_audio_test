/**
 * 用户显示名解析（application 层）回归：
 * - 正常解析 displayName；
 * - 历史数据引用已删除用户（404）→ 归一为 null，且同 queryKey 复用缓存不反复请求；
 * - 非 404 失败 → 不重试（retry: 0），仍优雅降级为 null。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { PlatformUser } from '@/domain/models/user'
import { ApiError } from '@/infrastructure/api/api-error'
import { getUser, USERS_QUERY_KEY } from '@/infrastructure/api/userApi'

import { useUserDisplayName } from '../use-user-display-name'

vi.mock('@/application/hooks/use-permissions', () => ({
  usePermissions: () => ({ hasPermission: () => true }),
}))

vi.mock('@/infrastructure/api/userApi', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('@/infrastructure/api/userApi')>()
  return { ...actual, getUser: vi.fn() }
})

const getUserMock = vi.mocked(getUser)

const USER: PlatformUser = {
  id: '7',
  username: 'zhangsan',
  displayName: '张三',
  email: 'zhangsan@example.com',
  roleCode: 'user',
  roleName: '普通用户',
  status: 'active',
  permissions: [],
  extraPermissions: [],
  createdAt: '2026-01-01T00:00:00Z',
}

function makeWrapper(client: QueryClient) {
  return function Wrapper(props: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>{props.children}</QueryClientProvider>
    )
  }
}

function detailState(client: QueryClient, id: string) {
  return client.getQueryState([...USERS_QUERY_KEY, 'detail', id])
}

describe('useUserDisplayName', () => {
  beforeEach(() => {
    getUserMock.mockReset()
  })

  it('查到用户时返回 displayName', async () => {
    getUserMock.mockResolvedValue(USER)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useUserDisplayName(7), {
      wrapper: makeWrapper(client),
    })
    await waitFor(() => expect(result.current).toBe('张三'))
    expect(getUserMock).toHaveBeenCalledWith('7')
  })

  it('用户不存在（404）返回 null，并按成功结果缓存不再反复请求', async () => {
    getUserMock.mockRejectedValue(
      new ApiError({ httpStatus: 404, message: '用户不存在' })
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const first = renderHook(() => useUserDisplayName(14), {
      wrapper: makeWrapper(client),
    })
    await waitFor(() => expect(detailState(client, '14')?.status).toBe('success'))
    expect(detailState(client, '14')?.data).toBeNull()
    expect(first.result.current).toBeNull()
    first.unmount()

    // 重新挂载（例如切页回来）命中 5 分钟新鲜缓存，不再发 404 请求
    const second = renderHook(() => useUserDisplayName(14), {
      wrapper: makeWrapper(client),
    })
    expect(second.result.current).toBeNull()
    expect(getUserMock).toHaveBeenCalledTimes(1)
  })

  it('非 404 失败不重试且优雅返回 null', async () => {
    getUserMock.mockRejectedValue(
      new ApiError({ httpStatus: 500, message: '服务异常' })
    )
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useUserDisplayName(9), {
      wrapper: makeWrapper(client),
    })
    await waitFor(() => expect(detailState(client, '9')?.status).toBe('error'))
    expect(result.current).toBeNull()
    expect(getUserMock).toHaveBeenCalledTimes(1)
  })
})
