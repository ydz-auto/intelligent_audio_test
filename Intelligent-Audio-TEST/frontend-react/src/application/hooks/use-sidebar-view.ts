import { useLocation } from '@tanstack/react-router'
import { useMemo } from 'react'

import { ROOT_SIDEBAR_NAV } from '@/components/layout/config/sidebar-nav.config'
import { resolveSidebarView } from '@/components/layout/lib/sidebar-view-registry'
import type {
  NavGroup,
  NavItem,
  ResolvedSidebarView,
} from '@/components/layout/types'
import { usePermissions } from '@/application/hooks/use-permissions'
import {
  hasAnyPermission,
  hasPermission,
  satisfiesAccess,
  type AuthUser,
} from '@/domain/models/user'

/** 根导航在动画 key 上的哨兵值 */
const ROOT_VIEW_KEY = '__root'

/**
 * 单条导航项可见性判定（application 层，INT-347 §7：SidebarView 与根导航共用）：
 * - 传统 requiredPermission / requiredPermissions 按权限码过滤；
 * - access 走 satisfiesAccess：权限码 / 角色码组合规则（按角色判定的入口与路由守卫同口径，
 *   如开始测试「task:execute 或 algo_engineer 角色」、算法配置「算法角色白名单 + algorithm:read」）。
 */
function isNavItemVisible(item: NavItem, user: AuthUser | null): boolean {
  if (item.requiredPermission && !hasPermission(user, item.requiredPermission)) {
    return false
  }
  if (
    item.requiredPermissions &&
    !hasAnyPermission(user, item.requiredPermissions)
  ) {
    return false
  }
  if (item.access && !satisfiesAccess(user, item.access)) return false
  return true
}

/**
 * 导航项过滤：不满足者整项隐藏（不是置灰），子项全过滤掉时父折叠项整组隐藏。
 * NavCollapsible 子项逐项独立过滤。
 */
function filterNavItems(items: NavItem[], user: AuthUser | null): NavItem[] {
  const result: NavItem[] = []
  for (const item of items) {
    if (!isNavItemVisible(item, user)) continue

    if (item.items) {
      const subItems = item.items.filter((sub) =>
        isNavItemVisible(sub as NavItem, user)
      )
      if (subItems.length === 0) continue
      result.push({ ...item, items: subItems })
      continue
    }
    result.push(item)
  }
  return result
}

/**
 * 解析当前侧栏视图（drill-in 机制，application 层）。
 * - URL 命中注册的嵌套视图（如系统设置）→ 返回该视图导航组（同样按权限/角色过滤）；
 * - 否则返回根导航，按权限/角色过滤，空组整组隐藏（04_控制台.md §5 guest 行为）。
 * 权限码与角色码取自真实会话数据（useAuthStore.user；壳 INT-607 接线确认）。
 */
export function useSidebarView(): ResolvedSidebarView {
  const pathname = useLocation({ select: (l) => l.pathname })
  const { user } = usePermissions()

  const rootNavGroups = useMemo<NavGroup[]>(() => {
    return ROOT_SIDEBAR_NAV.map((group) => ({
      ...group,
      items: filterNavItems(group.items, user),
    })).filter((group) => group.items.length > 0)
  }, [user])

  const view = resolveSidebarView(pathname)

  if (view) {
    const navGroups = view
      .getNavGroups()
      .map((group) => ({
        ...group,
        items: filterNavItems(group.items, user),
      }))
      .filter((group) => group.items.length > 0)
    return {
      key: view.id,
      view,
      navGroups,
    }
  }

  return {
    key: ROOT_VIEW_KEY,
    view: null,
    navGroups: rootNavGroups,
  }
}
