/**
 * 用户 ID → 显示名 query（application 层）。
 *
 * 列表/卡片接口只回 user_id、不回姓名（任务、用例等列表均如此），统一在此经
 * 真实用户详情接口 GET /auth/users/{id} 解析显示名（display_name 缺省兜底 username，
 * toPlatformUser 已处理）。口径（沿用 INT-2446，E2E-KNOWN-004 修正）：
 * - 无 id / 未登录无 `user:read` 权限 → 不发请求，返回 null（调用方展示「未知用户」）；
 * - 用户不存在（404）→ 视为「无显示名」返回 null，不抛错：React Query 按成功结果缓存
 *   5 分钟，同页/切页复用同一 queryKey 不重复请求 404，也不触发重试；
 * - 其他查询失败（403 / 网络）→ retry 0 不重试，返回 null，不写死任何假名；
 * - queryKey 与用户管理抽屉的详情 query 同形（USERS_QUERY_KEY + 'detail' + id），
 *   共享 5 分钟缓存，同一用户多处展示不重复请求；用户管理变更时随 USERS_QUERY_KEY 失效。
 */
import { useQuery } from '@tanstack/react-query'

import { usePermissions } from '@/application/hooks/use-permissions'
import { ApiError } from '@/infrastructure/api/api-error'
import { getUser, USERS_QUERY_KEY } from '@/infrastructure/api/userApi'
import type { PlatformUser } from '@/domain/models/user'

function isUserNotFoundError(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.httpStatus === 404 || Number(error.code) === 404)
  )
}

/**
 * 拉取展示用用户信息；404（历史数据引用的已不存在用户）归一为 null，
 * 让上层按「无显示名」优雅降级而不是让请求以失败态反复重发。
 */
export async function fetchUserForDisplay(
  userId: string
): Promise<PlatformUser | null> {
  try {
    return await getUser(userId)
  } catch (error) {
    if (isUserNotFoundError(error)) return null
    throw error
  }
}

export function useUserDisplayName(
  userId: number | null | undefined
): string | null {
  const { hasPermission } = usePermissions()
  const id = userId != null ? String(userId) : null
  const { data } = useQuery({
    queryKey: [...USERS_QUERY_KEY, 'detail', id],
    queryFn: () => fetchUserForDisplay(id as string),
    enabled: id != null && hasPermission('user:read'),
    staleTime: 5 * 60_000,
    retry: 0,
  })
  const name = data?.displayName?.trim() || data?.username?.trim()
  return name || null
}
