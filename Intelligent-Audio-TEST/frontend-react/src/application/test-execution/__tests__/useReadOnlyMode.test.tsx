/**
 * 测试执行页只读观察态判定单测（INT-449）：
 * 按实际权限判定——持 task:execute 为完整交互态；无 task:execute 且持
 * task:read_execute_view 为只读观察态；仅持 algorithm:read 不再被误判为观察者。
 */
import { beforeEach, describe, expect, it } from 'vitest'
import { renderHook } from '@testing-library/react'

import { useReadOnlyMode } from '@/application/test-execution/useReadOnlyMode'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import type { AuthUser } from '@/domain/models/user'

function makeUser(
  roleCode: string,
  permissions: string[],
  roleName = roleCode
): AuthUser {
  return {
    id: '1',
    username: roleCode,
    displayName: roleCode,
    roleName,
    roleCode,
    permissions,
  }
}

function readOnlyWith(user: AuthUser | null): boolean {
  useAuthStore.setState({ user })
  const { result } = renderHook(() => useReadOnlyMode())
  return result.current
}

describe('useReadOnlyMode（task:execute / task:read_execute_view 实际权限）', () => {
  beforeEach(() => {
    useAuthStore.setState({ user: null })
  })

  it('无 task:execute 且持 task:read_execute_view → 只读观察态', () => {
    expect(
      readOnlyWith(
        makeUser('custom_role', ['task:read', 'task:read_execute_view'])
      )
    ).toBe(true)
  })

  it('algo_engineer 按 DB 实际持 task:execute → 完整交互态（不再按角色硬做只读）', () => {
    expect(
      readOnlyWith(
        makeUser('algo_engineer', [
          'task:read',
          'task:execute',
          'task:read_execute_view',
          'algorithm:read',
        ])
      )
    ).toBe(false)
  })

  it('device_admin 仅持 algorithm:read → 非只读观察者（也不是入口）', () => {
    expect(
      readOnlyWith(makeUser('device_admin', ['algorithm:read', 'device:read']))
    ).toBe(false)
  })

  it('仅持 algorithm:read（无 task:read_execute_view）→ 不推导为只读观察者', () => {
    expect(
      readOnlyWith(makeUser('algo_engineer', ['algorithm:read', 'report:read']))
    ).toBe(false)
  })

  it('tester 持 task:execute → 完整交互态', () => {
    expect(
      readOnlyWith(makeUser('tester', ['task:execute', 'algorithm:read']))
    ).toBe(false)
  })

  it('guest/匿名 → 非只读（无权限由路由守卫整页 403 兜底）', () => {
    expect(readOnlyWith(makeUser('guest', ['algorithm:read']))).toBe(false)
    expect(readOnlyWith(null)).toBe(false)
  })
})
