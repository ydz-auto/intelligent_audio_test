/**
 * 排行页算法访问收敛（P3）：device_admin 仅因设备关联持 algorithm:read，
 * 排行榜算法卡片只读降级；其它算法角色/自定义角色持码正常放开。
 */
import { beforeEach, describe, expect, it } from 'vitest'
import { renderHook } from '@testing-library/react'

import { useBenchmarkAccess } from '@/application/rankings/useBenchmarkAccess'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import type { AuthUser } from '@/domain/models/user'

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

function canReadAlgorithmWith(user: AuthUser | null): boolean {
  useAuthStore.setState({ user })
  const { result } = renderHook(() => useBenchmarkAccess())
  return result.current.canReadAlgorithm
}

describe('useBenchmarkAccess.canReadAlgorithm', () => {
  beforeEach(() => {
    useAuthStore.setState({ user: null })
  })

  it('device_admin 持 algorithm:read → false（排行榜算法卡片只读，不开放切换）', () => {
    expect(
      canReadAlgorithmWith(makeUser('device_admin', ['algorithm:read', 'device:read']))
    ).toBe(false)
  })

  it('tester / algo_engineer / project_manager / 自定义角色持 algorithm:read → true', () => {
    for (const role of ['tester', 'algo_engineer', 'project_manager', 'custom_role']) {
      expect(
        canReadAlgorithmWith(makeUser(role, ['algorithm:read'])),
        role
      ).toBe(true)
    }
  })

  it('无 algorithm:read（guest/匿名）→ false', () => {
    expect(canReadAlgorithmWith(makeUser('guest', ['report:read']))).toBe(false)
    expect(canReadAlgorithmWith(null)).toBe(false)
  })
})
