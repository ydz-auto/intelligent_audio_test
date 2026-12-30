/**
 * 工作台查询错误降级文案（429 限流 / 普通错误分流）。
 * 429 单独给出中文限流提示，其余错误给通用加载失败提示；页面据此渲染显式降级 UI
 * （错误提示 + 「重试」按钮），不显示误导性的 0 值。
 */
import { isRateLimitError } from '@/infrastructure/api/api-error'

export interface DashboardErrorCopy {
  title: string
  description: string
}

export function getDashboardErrorCopy(
  error: unknown,
  subject = '统计'
): DashboardErrorCopy {
  if (isRateLimitError(error)) {
    return {
      title: '请求过于频繁，请稍后重试',
      description: `${subject}暂不可用，请稍后重试`,
    }
  }
  return {
    title: `${subject}加载失败`,
    description: '请检查网络或后端服务后重试',
  }
}

/** 多个查询同时失败时优先展示 429 限流语义，否则取首个错误 */
export function pickDashboardError(errors: unknown[]): unknown {
  const rateLimited = errors.find((error) => isRateLimitError(error))
  if (rateLimited) return rateLimited
  return errors.find((error) => error != null)
}
