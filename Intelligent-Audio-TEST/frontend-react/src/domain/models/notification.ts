/**
 * 通知中心领域模型（domain 层）。
 * 形态对照 api_gateway 通知/公告通道：通知页签 = SSE 事件流（task_progress /
 * report_generated / import_progress / task_log），公告页签 = 站点公告
 * （system_options.site.notice，option API 真实读取）。
 */

export type NotificationTab = 'notice' | 'announcement'

/** 通知行语义类型（色点/图标映射；02_导航栏.md §3.6 定稿） */
export type NotificationKind = 'task' | 'report' | 'import' | 'error'

/** 通知 toast 语义级别（图标与停留时长；与 Sonner toast 类型对齐） */
export type NotificationToastLevel = 'success' | 'info' | 'warning' | 'error'

export type AppNotification = {
  id: string
  tab: NotificationTab
  title: string
  content: string
  /** ISO 时间串 */
  createdAt: string
  read: boolean
  /** 通知行语义类型（色点：任务=info、报告=success、导入=chart-3、错误=destructive） */
  kind?: NotificationKind
  /** 关联任务/报告 id（名称解析与跳转用） */
  taskId?: string
  /** 关联用例 id（任务日志通知写明「哪个用例」） */
  testCaseId?: string
  reportId?: string
  /** 业务去重 key（同 key 事件只保留最新一条；use-notifications 按此替换旧行） */
  dedupeKey?: string
  /**
   * toast 聚合分组键（同 key 的多条事件合并为一条带计数的 toast，只更新不新增；
   * 缺省时 toast 仍按 dedupeKey 复用同一条 id 原地更新，但不累计计数）。
   */
  toastGroupKey?: string
  /** toast 语义级别（错误/警告/成功/信息；缺省按 kind 推断） */
  level?: NotificationToastLevel
  /** 任务展示名（名称解析回填；任务错误汇总标题使用） */
  taskName?: string
  /** 原始正文（名称解析加「任务：X · 用例：Y — 」前缀前的原文；toast 摘要用，避免与标题重复） */
  rawContent?: string
}
