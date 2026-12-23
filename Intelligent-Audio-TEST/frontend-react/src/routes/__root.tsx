import { Outlet, createRootRoute, redirect } from '@tanstack/react-router'

import { GeneralError } from '@/features/errors/general-error'
import { NotFoundError } from '@/features/errors/not-found-error'
import { readOAuthHashSearch } from '@/features/auth/lib/oauth-hash-bridge'

/**
 * 根路由双兜底接线（12_登录与错误页.md §4.7）：
 * 未匹配路径 → 404 版式；未捕获渲染异常 → 500 版式。
 * 同时优先消化 OAuth 回调 hash（`#/login?oauth_token=…`），先于首页
 * beforeLoad 跳转，避免 token 在重定向中丢失。
 */
export const Route = createRootRoute({
  beforeLoad: () => {
    const search = readOAuthHashSearch()
    if (!search) return
    throw redirect({ to: '/login', search, replace: true, hash: '' })
  },
  component: () => <Outlet />,
  notFoundComponent: () => <NotFoundError />,
  errorComponent: ({ error }) => <GeneralError error={error} />,
})
