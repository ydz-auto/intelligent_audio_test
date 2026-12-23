/**
 * 上下文根 / 子路径部署（BASE_PATH）前端基础工具。
 *
 * 构建期由 rsbuild.config.ts 通过 source.define 注入 `__APP_BASE_PATH__`
 * （来自环境变量 BASE_PATH，例如 `/agent`）；未配置时为空字符串，保持根路径
 * 部署行为不变。所有需要拼接站内绝对路径的地方统一走本模块，禁止再写死
 * 以 `/` 开头的路径。
 */

declare const __APP_BASE_PATH__: string | undefined

/** 规范化前缀：''（根路径）或 `/agent` 形态（无尾斜杠） */
export function normalizeBasePath(value: string | undefined | null): string {
  let path = (value ?? '').trim()
  if (!path || path === '/') return ''
  if (!path.startsWith('/')) path = `/${path}`
  path = path.replace(/\/+$/, '')
  return path === '/' ? '' : path
}

const configuredBasePath =
  typeof __APP_BASE_PATH__ === 'string' ? __APP_BASE_PATH__ : ''

/** 当前构建生效的部署前缀；'' 表示根路径部署 */
export const APP_BASE_PATH = normalizeBasePath(configuredBasePath)

function resolveBasePath(basePath?: string): string {
  return basePath === undefined ? APP_BASE_PATH : normalizeBasePath(basePath)
}

/**
 * 给站内路径加上部署前缀（幂等；绝对 URL / 协议相对 URL 原样返回）。
 * withBasePath('/api/v1/tasks') → '/agent/api/v1/tasks'。
 */
export function withBasePath(path: string, basePath?: string): string {
  const base = resolveBasePath(basePath)
  if (!base || !path) return path
  if (/^(?:[a-z][a-z0-9+.-]*:)?\/\//i.test(path)) return path
  if (
    path === base ||
    path.startsWith(`${base}/`) ||
    path.startsWith(`${base}?`) ||
    path.startsWith(`${base}#`)
  ) {
    return path
  }
  return path.startsWith('/') ? `${base}${path}` : `${base}/${path}`
}

/**
 * 去掉部署前缀（幂等；非前缀路径原样返回）。
 * stripBasePath('/agent/dashboard') → '/dashboard'。
 */
export function stripBasePath(path: string, basePath?: string): string {
  const base = resolveBasePath(basePath)
  if (!base || !path) return path
  if (path === base) return '/'
  if (path.startsWith(`${base}/`)) return path.slice(base.length)
  if (path.startsWith(`${base}?`) || path.startsWith(`${base}#`)) {
    return `/${path.slice(base.length)}`
  }
  return path
}

/**
 * 站内跳转地址 → 路由导航可用的路径（去部署前缀；保留 query/hash）。
 * 用于消费后端/地址栏回传的 redirect 参数，避免 router basepath 二次拼接。
 */
export function toRouterPath(path: string, basePath?: string): string {
  const stripped = stripBasePath(path, basePath)
  return stripped || '/'
}

/** 站点根地址（含部署前缀，不含尾斜杠）：https://host/agent */
export function appBaseUrl(origin?: string): string {
  const baseOrigin =
    origin ?? (typeof window !== 'undefined' ? window.location.origin : '')
  return `${baseOrigin}${APP_BASE_PATH}`
}
