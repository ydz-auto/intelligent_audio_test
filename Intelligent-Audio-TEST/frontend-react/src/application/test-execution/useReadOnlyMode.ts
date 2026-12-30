/**
 * 任务执行页只读观察判定（application 层；10_测试执行.md §3.1.1/§7）。
 * 进入与守卫按实际权限判定：持有 task:execute 走完整交互态；持有
 * task:read_execute_view（INT-449）且无 task:execute 走只读观察态。
 * 不再以 algorithm:read 或角色推导观察者身份：DB 中 algo_engineer 实际持有
 * task:execute，device_admin 仅持 algorithm:read 不因此进入本页。
 * 只读态随会话快照响应式更新，全页动作钮/控制/提交投影隐藏。
 */
import { usePermissions } from '@/application/hooks/use-permissions'

export function useReadOnlyMode(): boolean {
  const { hasPermission } = usePermissions()
  const hasExecute = hasPermission('task:execute')
  const hasReadOnlyView = hasPermission('task:read_execute_view')
  return !hasExecute && hasReadOnlyView
}
