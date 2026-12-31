/**
 * 站内通知 toast 策略常量（lib 层；无 React 依赖，供 Toaster 与通知聚合管理器共用）。
 * 与 Sonner 的 visibleToasts / 聚合数量保持一致，避免两处魔法数字漂移。
 */

/** 右下角同时可见的 toast 上限（超出由 Sonner 折叠，工具栏显示「已折叠 N 条」） */
export const NOTIFICATION_VISIBLE_TOAST_LIMIT = 3

/** 单条聚合通知保留的最近错误条数（计数仍为全量；展开详情仅展示最近 N 条） */
export const NOTIFICATION_MAX_AGGREGATED_MESSAGES = 20

/** 折叠摘要里最近一条消息的最大展示字符数（完整内容在展开详情内查看） */
export const NOTIFICATION_PREVIEW_MAX_CHARS = 120

/** 各类 toast 自动消失时长（ms）；任务错误汇总为 Infinity（需手动关闭/全部清除/静默） */
export const NOTIFICATION_TOAST_DURATION = {
  success: 4000,
  info: 4000,
  warning: 8000,
  error: 8000,
  aggregatedTaskError: Number.POSITIVE_INFINITY,
} as const
