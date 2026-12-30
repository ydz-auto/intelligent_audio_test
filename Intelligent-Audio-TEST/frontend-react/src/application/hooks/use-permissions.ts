import { useCallback } from 'react'

import {
  hasAnyPermission,
  hasAnyRole,
  hasPermission,
  resolveUserRoleCode,
} from '@/domain/models/user'
import { useAuthStore } from '@/infrastructure/stores/auth-store'

/**
 * 权限判定 hook（application 层）。
 * RBAC 口径：'*' 通配；hasAnyPermission 用于「任一设置域权限」类入口判定；
 * hasRole 用于按角色判定的入口（如 algo_engineer 只读观察），不用权限码反推角色。
 */
export function usePermissions() {
  const user = useAuthStore((s) => s.user)

  const check = useCallback(
    (permission: string) => hasPermission(user, permission),
    [user]
  )
  const checkAny = useCallback(
    (permissions: string[]) => hasAnyPermission(user, permissions),
    [user]
  )
  const checkRole = useCallback(
    (roles: readonly string[]) => hasAnyRole(user, roles),
    [user]
  )

  return {
    user,
    roleCode: resolveUserRoleCode(user),
    hasPermission: check,
    hasAnyPermission: checkAny,
    hasRole: checkRole,
  }
}
