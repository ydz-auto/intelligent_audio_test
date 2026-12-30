import { useUserDisplayName } from '@/application/users/use-user-display-name'

/** 用户显示名无法解析（不存在/无权限/查询失败）时的统一中文占位，不暴露内部用户 ID */
export const UNKNOWN_USER_LABEL = '未知用户'

interface UserDisplayNameProps {
  userId?: number | null
  className?: string
}

/**
 * 用户 ID → 显示名（创建人/更新人等卡片元信息统一入口）。
 * 姓名经 application 层 useUserDisplayName 解析；无权限/用户不存在/失败统一展示「未知用户」，
 * 空 id 显示「—」。
 */
export function UserDisplayName({ userId, className }: UserDisplayNameProps) {
  const name = useUserDisplayName(userId)
  if (userId == null) return <span className={className}>—</span>
  return <span className={className}>{name ?? UNKNOWN_USER_LABEL}</span>
}
