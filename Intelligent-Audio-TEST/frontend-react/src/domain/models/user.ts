/**
 * 用户与会话领域模型（domain 层）。
 * 形态对照 api_gateway/schemas 的用户/权限字段；mock 会话与真实接口对齐，
 * 后续接线时字段不返工（红线④）。
 */

import { ALGORITHM_ACCESS_DENIED_ROLES, roleCodeFromName } from './role'

export type AuthUser = {
  id: string
  username: string
  displayName: string
  roleName: string
  /** 归属角色码（admin/tester/algo_engineer/...；历史持久化缺失时按 roleName 兜底解析） */
  roleCode?: string
  /** 权限码集合；'*' 为超级通配 */
  permissions: string[]
  avatarUrl?: string
}

export const WILDCARD_PERMISSION = '*'

export function hasPermission(
  user: AuthUser | null,
  permission: string
): boolean {
  if (!user) return false
  if (user.permissions.includes(WILDCARD_PERMISSION)) return true
  return user.permissions.includes(permission)
}

export function hasAnyPermission(
  user: AuthUser | null,
  permissions: string[]
): boolean {
  return permissions.some((permission) => hasPermission(user, permission))
}

/**
 * 解析用户角色码：优先会话中的 roleCode；历史持久化/测试 fixture 仅有
 * 中文 roleName 或角色码时按 ROLE_META 归一，避免角色判定丢身份。
 */
export function resolveUserRoleCode(user: AuthUser | null): string {
  if (!user) return ''
  if (user.roleCode) return user.roleCode
  return roleCodeFromName(user.roleName)
}

/** 按角色判定（任一角色码命中）：入口/只读观察等身份判断走角色，不用权限码反推 */
export function hasAnyRole(
  user: AuthUser | null,
  roles: readonly string[]
): boolean {
  const roleCode = resolveUserRoleCode(user)
  return roleCode !== '' && roles.includes(roleCode)
}

/**
 * 组合访问规则（导航项与路由守卫共用）：
 * - 权限码命中按 hasAnyPermission（admin `*` 通配）；
 * - 角色码命中按 hasAnyRole（角色白名单）；
 * - excludeRoles 命中任一即拒绝（如 device_admin 持 algorithm:read 仍不开放算法页/切换）；
 * - match='any'（默认）：权限或角色任一满足；match='all'：两类都满足。
 */
export type AccessRule = {
  permissions?: readonly string[]
  roles?: readonly string[]
  excludeRoles?: readonly string[]
  match?: 'any' | 'all'
}

export function satisfiesAccess(
  user: AuthUser | null,
  rule: AccessRule
): boolean {
  if (
    rule.excludeRoles &&
    rule.excludeRoles.length > 0 &&
    hasAnyRole(user, rule.excludeRoles)
  ) {
    return false
  }
  const permissions = rule.permissions ?? []
  const roles = rule.roles ?? []
  const permOk =
    permissions.length > 0 ? hasAnyPermission(user, [...permissions]) : undefined
  const roleOk = roles.length > 0 ? hasAnyRole(user, roles) : undefined
  if (rule.match === 'all') {
    if (permOk === undefined && roleOk === undefined) return false
    return (permOk ?? true) && (roleOk ?? true)
  }
  if (permOk === undefined && roleOk === undefined) return false
  return Boolean(permOk) || Boolean(roleOk)
}

/**
 * 算法功能访问规则（算法配置页 / 全局算法切换器 / 算法卡片网格共用）：
 * 需持 `algorithm:read`，且不属禁用角色（device_admin 仅设备关联只读，不开放算法切换 UI）；
 * 自定义角色持 algorithm:read 时同样放开（不再被固定系统角色白名单误拒）。
 */
export const ALGORITHM_READ_ACCESS: AccessRule = {
  permissions: ['algorithm:read'],
  excludeRoles: ALGORITHM_ACCESS_DENIED_ROLES,
  match: 'all',
}

export function canAccessAlgorithmFeatures(user: AuthUser | null): boolean {
  return satisfiesAccess(user, ALGORITHM_READ_ACCESS)
}

/**
 * 系统设置工作区入口判定所需的权限码集合（INT-347 §3.2 定稿，INT-417 收窄后四码）：
 * `algorithm:definition_manage`/`evaluation:dim_manage`/`tag:create`/`spl:create`/
 * `digital_spl:create` 五码随「算法配置」「测试配置」两域移出守卫集合。
 */
export const SYSTEM_SETTINGS_PERMISSIONS = [
  'user:read',
  'role:read',
  'auth:manage_provider',
  'log:manage',
] as const

/**
 * 平台用户（用户与角色权限管理域，INT-347 §2.0/§4.4.1）。
 * 形态对照 user_bp.py 契约：角色/附加权限/状态；`roleName` 与附加权限码用于
 * 用户表与权限矩阵渲染，后续接线不返工。
 */
export type PlatformUserStatus = 'active' | 'disabled' | 'locked'

export type PlatformUser = {
  id: string
  username: string
  displayName: string
  email: string
  /** 归属角色 code（admin/tester/algo_engineer/device_admin/guest/test_manager/project_manager/dev_manager） */
  roleCode: string
  roleName: string
  status: PlatformUserStatus
  /** 生效权限码集合（角色基线 ∪ 附加 overrides 合并去重；列表口径） */
  permissions: string[]
  /** 附加权限码（grant/revoke overrides，角色权限之上；详情查询返回） */
  extraPermissions: string[]
  createdAt: string
}

export const USER_STATUS_META: Record<
  PlatformUserStatus,
  { label: string }
> = {
  active: { label: '正常' },
  disabled: { label: '停用' },
  locked: { label: '锁定' },
}
