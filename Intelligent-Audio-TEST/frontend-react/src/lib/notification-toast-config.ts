/**
 * 站内通知 toast 策略常量（lib 层；无 React 依赖，供 Toaster 与通知聚合管理器共用）。
 * 与 Sonner 的 visibleToasts / 聚合数量保持一致，避免两处魔法数字漂移。
 */

/** 通知层 toast id 前缀（工具条统计/清除、账号切换清理只作用于该前缀，不误伤其他 toast） */
export const NOTIFICATION_TOAST_ID_PREFIX = 'notify:'

/** 判断 toast id 是否属于通知层（聚合通知/静默确认/日志计数等） */
export function isNotificationToastId(id: unknown): id is string {
  return typeof id === 'string' && id.startsWith(NOTIFICATION_TOAST_ID_PREFIX)
}

/** 右下角同时可见的 toast 上限（超出由 Sonner 折叠，工具栏显示「已折叠 N 条」） */
export const NOTIFICATION_VISIBLE_TOAST_LIMIT = 3

/** 单条聚合通知保留的最近错误条数（计数仍为全量；展开详情仅展示最近 N 条） */
export const NOTIFICATION_MAX_AGGREGATED_MESSAGES = 20

/** 按任务静默列表上限（超出丢弃最旧条目，避免 localStorage 无界增长） */
export const NOTIFICATION_MAX_SILENCED_TASKS = 50

/** 折叠摘要里最近一条消息的最大展示字符数（完整内容在展开详情内查看） */
export const NOTIFICATION_PREVIEW_MAX_CHARS = 120

/** 各类 toast 自动消失时长（ms）；任务错误汇总为 Infinity（需手动关闭/全部清除/静默） */
export const NOTIFICATION_TOAST_DURATION = {
  success: 4000,
  info: 4000,
  warning: 8000,
  error: 8000,
  /** 静默确认 toast（带「取消静默」恢复入口，停留更久便于操作） */
  silenceConfirm: 8000,
  aggregatedTaskError: Number.POSITIVE_INFINITY,
} as const
