/**
 * 站内通知 toast 聚合与去重管理器（application/notifications 层）。
 *
 * 解决的问题（owner 反馈）：
 * - 任务执行大量报错时，原实现按 task_log 日志 id 逐条 toast，每条都是新 id，
 *   右下角持续弹出、关掉一条又来一条；
 * - 长错误文本/堆栈直接作为 description，Sonner 卡片没有高度上限，会占满半屏；
 * - 没有「全部清除」、没有按任务静默/免打扰，也没有折叠上限。
 *
 * 策略：
 * - 稳定 id：同一分组（任务 + 级别 / 报告失败 / 同一 dedupeKey）始终复用同一个
 *   Sonner toast id，计数增长只更新已有 toast 的标题/描述，不新增卡片；
 * - 聚合：任务日志 ERROR/WARNING 按「任务 + 级别」合并，累计条数并保留最近 N 条
 *   消息；默认折叠为最近一条摘要，可「查看全部」展开（限高内部滚动）；
 * - 可关闭：保留 Sonner 原生关闭按钮（aria-label「关闭提示」），任务错误汇总不自动
 *   消失（Infinity），需手动关闭 / 全部清除 / 静默；其他类型按级别定时消失；
 * - 静默：全局免打扰或按任务静默时不再弹 toast（通知中心列表照常记录），并清理该
 *   任务已有的聚合卡片；确认 toast 提供「取消静默」恢复入口。
 */
import { toast } from 'sonner'
import type { Action, ExternalToast } from 'sonner'

import type {
  AppNotification,
  NotificationToastLevel,
} from '@/domain/models/notification'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { useNotificationPreferenceStore } from '@/infrastructure/stores/notification-preference-store'
import {
  NOTIFICATION_MAX_AGGREGATED_MESSAGES,
  NOTIFICATION_PREVIEW_MAX_CHARS,
  NOTIFICATION_TOAST_DURATION,
  isNotificationToastId,
} from '@/lib/notification-toast-config'

type ToastGroupMode = 'aggregate' | 'replace'

type ToastGroup = {
  key: string
  toastId: string
  mode: ToastGroupMode
  level: NotificationToastLevel
  taskId?: string
  taskLabel: string
  baseTitle: string
  count: number
  /** 最新在前；最多保留 NOTIFICATION_MAX_AGGREGATED_MESSAGES 条 */
  messages: string[]
  expanded: boolean
}

/** 当前活跃的通知聚合组（模块级单例：跨 AppHeader/PublicHeader 挂载保持计数连续） */
const groups = new Map<string, ToastGroup>()

const TASK_LOG_GROUP_PREFIX = 'task-log:'

function resolveLevel(item: AppNotification): NotificationToastLevel {
  if (item.level) return item.level
  if (item.kind === 'error') return 'error'
  if (item.kind === 'report') return 'success'
  return 'info'
}

function resolveTaskLabel(item: AppNotification): string {
  if (item.taskName?.trim()) return item.taskName.trim()
  if (item.taskId) return `任务 #${item.taskId}`
  return '当前任务'
}

function formatTaskLabel(taskLabel: string): string {
  return taskLabel.startsWith('任务 #') ? taskLabel : `任务「${taskLabel}」`
}

/** 兜底标签「任务 #id」与后续动词/「的通知」之间补空格，避免「任务 #5执行报错」粘连 */
function formatTaskLabelWithSeparator(taskLabel: string): string {
  const label = formatTaskLabel(taskLabel)
  return taskLabel.startsWith('任务 #') ? `${label} ` : label
}

function resolveGroupKey(item: AppNotification): string {
  return item.toastGroupKey || item.dedupeKey || item.id
}

function isTaskLogGroup(group: ToastGroup): boolean {
  return group.key.startsWith(TASK_LOG_GROUP_PREFIX)
}

function truncateText(text: string, maxChars: number): string {
  if (text.length <= maxChars) return text
  return `${text.slice(0, maxChars)}…`
}

function buildTitle(group: ToastGroup): string {
  if (isTaskLogGroup(group)) {
    const verb = group.level === 'warning' ? '执行警告' : '执行报错'
    return `${formatTaskLabelWithSeparator(group.taskLabel)}${verb}（共 ${group.count} 条）`
  }
  if (group.mode === 'aggregate' && group.count > 1) {
    return `${group.baseTitle}（共 ${group.count} 条）`
  }
  return group.baseTitle
}

function resolveDuration(group: ToastGroup): number {
  if (isTaskLogGroup(group) && group.level === 'error') {
    return NOTIFICATION_TOAST_DURATION.aggregatedTaskError
  }
  return NOTIFICATION_TOAST_DURATION[group.level]
}

function shouldShowExpandAction(group: ToastGroup): boolean {
  if (group.mode === 'aggregate') return true
  const latest = group.messages[0] ?? ''
  return latest.length > NOTIFICATION_PREVIEW_MAX_CHARS
}

function NotificationToastSummary(props: { group: ToastGroup }) {
  const group = props.group
  const latest = group.messages[0] ?? ''

  if (!group.expanded) {
    return (
      <div
        data-testid='notification-toast-summary'
        className='flex min-w-0 flex-col gap-1'
      >
        <p className='line-clamp-2 text-xs leading-5 break-words'>
          {truncateText(latest, NOTIFICATION_PREVIEW_MAX_CHARS)}
        </p>
        {group.count > 1 ? (
          <p className='text-muted-foreground text-[11px] leading-4'>
            最近一条 · 共 {group.count} 条
            {group.messages.length < group.count
              ? `（仅保留最近 ${group.messages.length} 条）`
              : ''}
          </p>
        ) : null}
      </div>
    )
  }

  return (
    <div
      data-testid='notification-toast-details'
      className='notification-toast-details flex min-w-0 flex-col gap-1'
    >
      <p className='text-muted-foreground text-[11px] leading-4'>
        最近 {group.messages.length} 条
        {group.messages.length < group.count ? `（共 ${group.count} 条）` : ''}
      </p>
      <ul
        aria-label='通知明细'
        className='flex max-h-40 flex-col gap-1.5 overflow-y-auto pr-1'
      >
        {group.messages.map((message, index) => (
          <li
            key={`${group.toastId}:${index}`}
            className='bg-background/60 rounded-md px-2 py-1 text-xs leading-5 break-words whitespace-pre-wrap'
          >
            {message}
          </li>
        ))}
      </ul>
    </div>
  )
}

function buildAction(group: ToastGroup): Action | undefined {
  if (!shouldShowExpandAction(group)) return undefined
  return {
    label: group.expanded ? '收起' : '查看全部',
    onClick: (event) => {
      // Sonner 的 action 点击后默认 deleteToast；阻止默认以保留卡片做展开/收起
      event.preventDefault()
      toggleAggregateExpanded(group.key)
    },
  }
}

function buildCancel(group: ToastGroup): Action | undefined {
  if (!isTaskLogGroup(group) || !group.taskId) return undefined
  const taskId = group.taskId
  return {
    label: '静默该任务',
    onClick: () => {
      silenceTaskNotification(taskId, group.taskLabel)
    },
  }
}

function removeGroupIfCurrent(group: ToastGroup): void {
  if (groups.get(group.key) === group) {
    groups.delete(group.key)
  }
}

function renderGroupToast(group: ToastGroup): void {
  const title = buildTitle(group)
  const options: ExternalToast = {
    id: group.toastId,
    description: <NotificationToastSummary group={group} />,
    duration: resolveDuration(group),
    closeButton: true,
    dismissible: true,
    onDismiss: () => removeGroupIfCurrent(group),
    onAutoClose: () => removeGroupIfCurrent(group),
    action: buildAction(group),
    cancel: buildCancel(group),
  }

  switch (group.level) {
    case 'error':
      toast.error(title, options)
      break
    case 'warning':
      toast.warning(title, options)
      break
    case 'success':
      toast.success(title, options)
      break
    default:
      toast.info(title, options)
  }
}

/**
 * 推送一条通知到右下角 toast。
 * 返回 toast id；被免打扰/按任务静默拦截时返回 null（调用方仍会把通知记入列表）。
 */
export function pushNotificationToast(item: AppNotification): string | null {
  const preferences = useNotificationPreferenceStore.getState()
  if (preferences.isMuted(item.taskId)) return null

  const key = resolveGroupKey(item)
  const mode: ToastGroupMode = item.toastGroupKey ? 'aggregate' : 'replace'
  const level = resolveLevel(item)
  // 正文前缀「任务：X · 用例：Y — 」只给通知中心列表用；toast 标题已含任务名，摘要取原文
  const content = item.rawContent || item.content || item.title || '新通知'
  const existing = groups.get(key)

  if (existing) {
    existing.mode = mode
    existing.level = level
    existing.baseTitle = item.title || existing.baseTitle
    existing.taskId = item.taskId ?? existing.taskId
    if (item.taskName?.trim()) existing.taskLabel = item.taskName.trim()
    if (mode === 'aggregate') {
      existing.count += 1
      existing.messages = [content, ...existing.messages].slice(
        0,
        NOTIFICATION_MAX_AGGREGATED_MESSAGES
      )
    } else {
      existing.count = 1
      existing.messages = [content]
    }
    renderGroupToast(existing)
    return existing.toastId
  }

  const group: ToastGroup = {
    key,
    toastId: `notify:${key}`,
    mode,
    level,
    taskId: item.taskId,
    taskLabel: resolveTaskLabel(item),
    baseTitle: item.title || '新通知',
    count: 1,
    messages: [content],
    expanded: false,
  }
  groups.set(key, group)
  renderGroupToast(group)
  return group.toastId
}

/** 展开/收起聚合通知的明细（同一 toast id 原地更新，不新增卡片） */
export function toggleAggregateExpanded(groupKey: string): void {
  const group = groups.get(groupKey)
  if (!group) return
  group.expanded = !group.expanded
  renderGroupToast(group)
}

function dismissGroups(predicate: (group: ToastGroup) => boolean): void {
  for (const [key, group] of [...groups.entries()]) {
    if (!predicate(group)) continue
    groups.delete(key)
    toast.dismiss(group.toastId)
  }
}

/**
 * 仅关闭通知层 toast（`notify:` 前缀：聚合分组、静默/免打扰确认、日志计数），
 * 不触碰登录失败/保存成功/表单校验等非通知 toast。
 */
function dismissNotificationLayerToasts(): void {
  const ids = new Set<string>()
  for (const group of groups.values()) ids.add(group.toastId)
  try {
    for (const item of toast.getToasts()) {
      if (isNotificationToastId(item.id)) ids.add(item.id)
    }
  } catch {
    // getToasts 不可用时仍按分组 id 清理
  }
  for (const id of ids) toast.dismiss(id)
}

/** 仅关闭某一任务的聚合通知卡片（静默/取消静默时用） */
export function dismissTaskNotificationToasts(taskId: string): void {
  dismissGroups((group) => group.taskId === taskId)
}

/** 静默某任务：后续同任务错误/警告只进通知中心不再弹；并给出「取消静默」恢复入口 */
export function silenceTaskNotification(taskId: string, label?: string): void {
  if (!taskId) return
  const preferences = useNotificationPreferenceStore.getState()
  preferences.silenceTask(taskId, label)
  const display = formatTaskLabelWithSeparator(
    label?.trim() || `任务 #${taskId}`
  )
  dismissTaskNotificationToasts(taskId)
  toast.info(`已静默${display}的通知`, {
    id: `notify:silence:${taskId}`,
    description: '该任务后续的错误与警告只记录到通知中心，不再弹出提示。',
    duration: NOTIFICATION_TOAST_DURATION.silenceConfirm,
    closeButton: true,
    action: {
      label: '取消静默',
      onClick: (event) => {
        event.preventDefault()
        unsilenceTaskNotification(taskId)
      },
    },
  })
}

/** 取消任务静默：后续通知恢复弹出 */
export function unsilenceTaskNotification(taskId: string): void {
  if (!taskId) return
  useNotificationPreferenceStore.getState().unsilenceTask(taskId)
  toast.dismiss(`notify:silence:${taskId}`)
  toast.success('已取消静默，该任务通知将恢复弹出', {
    id: `notify:unsilence:${taskId}`,
    duration: 4000,
    closeButton: true,
  })
}

/** 切换全局免打扰；开启时清理当前通知聚合卡片（动作类反馈 toast 不受影响） */
export function toggleDndNotifications(): void {
  const preferences = useNotificationPreferenceStore.getState()
  const next = !preferences.dndEnabled
  preferences.setDndEnabled(next)
  if (next) {
    dismissGroups(() => true)
    toast.info('已开启免打扰', {
      id: 'notify:dnd',
      description: '站内通知仍会记录到通知中心，但不再自动弹出。',
      duration: 4000,
      closeButton: true,
    })
  } else {
    toast.dismiss('notify:dnd')
    toast.success('已关闭免打扰', {
      id: 'notify:dnd-off',
      duration: 4000,
      closeButton: true,
    })
  }
}

/** 一键清除当前通知层 toast（`notify:` 前缀；并清空聚合计数状态，不误清其他 toast） */
export function clearAllNotificationToasts(): void {
  dismissNotificationLayerToasts()
  groups.clear()
}

/** 测试用：重置聚合状态与偏好（不触发任何 toast） */
export function resetNotificationToastManager(): void {
  groups.clear()
  trackedUserId = resolveCurrentUserId()
  useNotificationPreferenceStore.setState({
    dndEnabled: false,
    silencedTasks: [],
  })
}

/**
 * 账号切换/登出清理（订阅 auth-store）：
 * 清空聚合分组与通知层 toast（只 dismiss `notify:` 前缀，不误伤登录页提示），
 * 并按新账号重新载入免打扰/静默偏好（登出复位为空，旧账号偏好留在其分键下）。
 */
function handleAccountChange(nextUserId: string | null): void {
  dismissNotificationLayerToasts()
  groups.clear()
  useNotificationPreferenceStore.getState().switchAccount(nextUserId)
}

function resolveCurrentUserId(): string | null {
  const id = useAuthStore.getState().user?.id
  if (id == null) return null
  const normalized = String(id).trim()
  return normalized || null
}

let trackedUserId: string | null = resolveCurrentUserId()

// 模块加载时按当前登录账号对齐偏好（persist 已按账号分键恢复，此处兜底复位）
useNotificationPreferenceStore.getState().switchAccount(trackedUserId)

useAuthStore.subscribe((state) => {
  const nextUserId = state.user?.id == null ? null : String(state.user.id).trim() || null
  if (nextUserId === trackedUserId) return
  trackedUserId = nextUserId
  handleAccountChange(nextUserId)
})

export function getNotificationToastGroupCount(): number {
  return groups.size
}
