import { createFileRoute, useNavigate, useSearch } from '@tanstack/react-router'
import { z } from 'zod'

import { requireAnyPermission } from '@/application/auth/route-guards'
import { TestExecutionPage } from '@/features/test-execution'
import { navigateWithSearch } from '@/features/test-execution/lib/navigate-search'

/**
 * 开始测试 /start-test（INT-486 合并入口：端到端+API 合并单入口，单流程——2026-10-16
 * 追加口径不再分 E2E/API 模式，步骤二同屏选设备+API）。
 * 10_测试执行.md §3.1.1/§3.2；不再有「选择算法」步骤（算法切换已全局化 INT-436/442）。
 * beforeLoad 守卫分支按实际权限：持有 task:execute 走完整交互态；持有
 * task:read_execute_view（INT-449）走只读观察态；device_admin 等无上述权限码角色
 * 仍整页 /403（algorithm:read 不推导入口）。
 * validateSearch：step（0-3 白名单 catch 0）+ view（表格/卡片，zod .catch('table')）。
 */
export const startTestSearchSchema = z
  .object({
    step: z.coerce.number().int().min(0).max(3).catch(0),
    view: z.enum(['table', 'card']).catch('table'),
  })
  .partial()
  .catch({})

function StartTestPageRoute() {
  const navigate = useNavigate()
  const search = useSearch({ strict: false }) as unknown as {
    step?: number
    view?: 'table' | 'card'
  }
  return (
    <TestExecutionPage
      initialView={search.view ?? 'table'}
      onViewChange={(view) => navigateWithSearch(navigate, { view })}
    />
  )
}

export const Route = createFileRoute('/_authenticated/start-test')({
  validateSearch: startTestSearchSchema,
  beforeLoad: ({ location }) => {
    // task:execute 完整交互态 / task:read_execute_view 只读观察（实际权限，非角色推导）；
    // 其余无权限角色（device_admin/guest，即便持 algorithm:read）整页 /403?from
    requireAnyPermission(['task:execute', 'task:read_execute_view'], location)
  },
  component: StartTestPageRoute,
})
