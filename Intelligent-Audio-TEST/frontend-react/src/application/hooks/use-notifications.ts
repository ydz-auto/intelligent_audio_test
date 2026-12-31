import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import {
  isTaskOwnedByUser,
  resolveNotificationNames,
  subscribeNotificationStream,
} from '@/infrastructure/api/notificationApi'
import { useSystemOptions } from '@/application/settings/use-system-options'
import { useSiteConfig } from '@/application/hooks/use-site-config'
import {
  useNotificationReadStore,
} from '@/infrastructure/stores/notification-read-store'
import { useNotificationPreferenceStore } from '@/infrastructure/stores/notification-preference-store'
import { useAuthStore } from '@/infrastructure/stores/auth-store'
import { hasPermission } from '@/domain/models/user'
import { resolveSiteNoticeSettings } from '@/domain/models/option'
import type {
  AppNotification,
  NotificationTab,
} from '@/domain/models/notification'
import type { SseStatus } from '@/infrastructure/realtime/sse'
import {
  clearAllNotificationToasts,
  pushNotificationToast,
  silenceTaskNotification,
  toggleDndNotifications,
  unsilenceTaskNotification,
} from '@/application/notifications/notification-toast-manager'

/** 会话内通知列表上界（SSE 事件流只增不减，防止无界堆积） */
const MAX_NOTICE_ITEMS = 50

/**
 * 站点公告已读 id = 内容哈希（P3-2：内容更新自然生成新 id → 重新提示未读）。
 * 稳定字符串哈希（djb2），非加密用途；空内容不产生公告。
 */
function hashAnnouncement(content: string): string {
  let hash = 5381
  for (let i = 0; i < content.length; i++) {
    hash = ((hash << 5) + hash) ^ content.charCodeAt(i)
  }
  return (hash >>> 0).toString(36)
}

/**
 * 通知中心状态（application 层；INT-731 接线）。
 * 数据源真实化：
 * - 通知页签 = SSE 事件流（subscribeNotificationStream → sse:read）
 * - 公告页签 = 站点公告（system_options.site.notice，option API）
 * - 公共/低权限（未登录或无 option:read，如 guest）不订阅 SSE；公告改读公开
 *   端点 GET /home/site 的 site_notice（经 site-config-store 单次引导，不重复请求）
 * 未读机制照搬 02_导航栏.md §3.6（localStorage 已读标记，两页签之和）。
 */
export function useNotifications() {
  const [popoverOpen, setPopoverOpenState] = useState(false)
  const [activeTab, setActiveTabState] = useState<NotificationTab>('notice')
  const [notice, setNotice] = useState<AppNotification[]>([])
  const [sseStatus, setSseStatus] = useState<SseStatus>('connecting')

  const user = useAuthStore((s) => s.user)
  const userId = user?.id
  const hasSseRead = hasPermission(user, 'sse:read')
  /** option:read 门控：公告私有 KV 链路 + 通知 SSE 均只在具备该权限时启用 */
  const hasOptionRead = hasPermission(user, 'option:read')
  /** 未登录 / 无 option:read（公共访客、guest）不建立 SSE 订阅 */
  const canSubscribeSse = Boolean(user) && hasSseRead && hasOptionRead
  /** INT-1289：名称解析按资源读权限门控——无 task:read / report:read 不发 /tasks、/reports 快照请求 */
  const hasTaskRead = hasPermission(user, 'task:read')
  const hasReportRead = hasPermission(user, 'report:read')

  const {
    lastReadEventSeq,
    readAnnouncementIds,
    markEventsRead,
    markAnnouncementRead,
  } = useNotificationReadStore()

  const dndEnabled = useNotificationPreferenceStore((s) => s.dndEnabled)
  const silencedTasks = useNotificationPreferenceStore((s) => s.silencedTasks)

  /** 会话内事件序号（未读比对：最新事件键；初始以持久已读序号为基线，
   *  P3-1：跨会话单调递增，刷新后新事件 seq 才不会被旧持久值吞掉） */
  const eventSeqRef = useRef(lastReadEventSeq)

  // ===== 通知页签：SSE 事件流 =====
  useEffect(() => {
    if (!canSubscribeSse) return
    const off = subscribeNotificationStream({
      onStatusChange: (status) => setSseStatus(status),
      onEvent: (raw) => {
        // 任务日志通知（ERROR/WARNING）只发给任务创建人/更新人，其他人静默丢弃
        // （不入通知列表、不弹 toast）。归属判定复用最近任务列表快照。
        const handleEvent = async () => {
          let base = raw
          if (raw.kind === 'error' && raw.taskId) {
            if (!hasTaskRead) return
            if (!(await isTaskOwnedByUser(raw.taskId, userId))) return
            // 归属已确认：先解析任务名/用例，保证通知列表与 toast 都写明「哪个任务、哪个用例」
            base = await resolveNotificationNames(raw, { task: true, report: hasReportRead })
          }
          eventSeqRef.current += 1
          const seq = eventSeqRef.current
          const item: AppNotification = { ...base, id: `${seq}:${base.id}` }
          // 按业务去重 key 替换旧行（同任务进度/同日志只保留最新一条，避免刷屏）；
          // 无 dedupeKey 的事件按原追加语义插入
          setNotice((prev) => {
            if (base.dedupeKey) {
              const rest = prev.filter((n) => n.dedupeKey !== base.dedupeKey)
              return [item, ...rest].slice(0, MAX_NOTICE_ITEMS)
            }
            return [item, ...prev].slice(0, MAX_NOTICE_ITEMS)
          })
          // 负责人 2026-10-28：新通知自动弹 toast（不必再点铃铛才看到）。
          // 进度类（kind=task）高频静默不弹；其余交给通知聚合管理器：
          // 稳定 id 原地更新、同任务同类错误合并计数、免打扰/按任务静默拦截。
          if (item.kind !== 'task') {
            pushNotificationToast(item)
          }
          // 任务日志通知前面已同步解析完毕，其余类型不阻塞行渲染：
          // 先以 id 占位，解析完成局部更新（无 task:read / report:read 时跳过快照请求，INT-1289）
          if (base.kind === 'error' && base.taskId) return
          void resolveNotificationNames(item, {
            task: hasTaskRead,
            report: hasReportRead,
          }).then((resolved) => {
            if (resolved.title === item.title && resolved.content === item.content) return
            setNotice((prev) =>
              prev.map((n) =>
                n.id === item.id ? { ...n, title: resolved.title, content: resolved.content } : n
              )
            )
          })
        }
        void handleEvent()
      },
    })
    return off
  }, [canSubscribeSse, hasTaskRead, hasReportRead, userId])

  // ===== 公告页签：站点公告 =====
  // 有 option:read 沿用 system_options.site.notice（option API，5min staleTime）；
  // 未登录/无 option:read 改读公开端点 /home/site 的 site_notice（站点配置 store
  // 已在应用启动时单次引导，不新增请求）。
  const { data: options, isLoading: optionsLoading } = useSystemOptions()
  const { config: siteConfig, loaded: siteConfigLoaded } = useSiteConfig()
  const noticeContent = useMemo(() => {
    if (hasOptionRead && options !== undefined) {
      return resolveSiteNoticeSettings(options).notice.trim()
    }
    return siteConfig.siteNotice.trim()
  }, [hasOptionRead, options, siteConfig.siteNotice])
  /** 公告已读 id = 内容哈希（内容为空 → 无公告，不写已读） */
  const announcementId = useMemo(
    () => (noticeContent ? `site-notice:${hashAnnouncement(noticeContent)}` : ''),
    [noticeContent]
  )

  const announcements = useMemo<AppNotification[]>(() => {
    if (!announcementId) return []
    return [
      {
        id: announcementId,
        tab: 'announcement',
        title: '站点公告',
        content: noticeContent,
        createdAt: '',
        read: readAnnouncementIds.includes(announcementId),
        kind: 'task',
      },
    ]
  }, [announcementId, noticeContent, readAnnouncementIds])

  // ===== 未读数 = 两页签之和 =====
  const unreadCount = useMemo(() => {
    const noticeUnread = notice.filter((n) => {
      const seq = Number.parseInt(n.id.split(':')[0] ?? '0', 10)
      return seq > lastReadEventSeq
    }).length
    const announcementUnread = announcementId && !readAnnouncementIds.includes(announcementId) ? 1 : 0
    return noticeUnread + announcementUnread
  }, [notice, lastReadEventSeq, announcementId, readAnnouncementIds])

  const announcementLoading = hasOptionRead ? optionsLoading : !siteConfigLoaded
  const loading = useMemo(
    () =>
      (canSubscribeSse
        ? sseStatus === 'connecting' || sseStatus === 'reconnecting'
        : false) || announcementLoading,
    [canSubscribeSse, sseStatus, announcementLoading]
  )

  // ===== 已读动作 =====
  const markAllRead = useCallback(() => {
    markEventsRead(eventSeqRef.current)
    if (announcementId) markAnnouncementRead(announcementId)
  }, [markEventsRead, markAnnouncementRead, announcementId])

  const setPopoverOpen = useCallback(
    (open: boolean) => {
      setPopoverOpenState(open)
      if (open) {
        // 打开面板即写当前页签已读（§3.6）
        if (activeTab === 'notice') {
          markEventsRead(eventSeqRef.current)
        } else {
          if (announcementId) markAnnouncementRead(announcementId)
        }
      }
    },
    [activeTab, markEventsRead, markAnnouncementRead, announcementId]
  )

  const setActiveTab = useCallback(
    (tab: NotificationTab) => {
      setActiveTabState(tab)
      // 切换页签即写该页签已读（newAPI handleTabChange 语义）
      if (tab === 'notice') {
        markEventsRead(eventSeqRef.current)
      } else {
        if (announcementId) markAnnouncementRead(announcementId)
      }
    },
    [markEventsRead, markAnnouncementRead, announcementId]
  )

  // ===== 静默 / 免打扰 / 一键清除（toast 层；通知中心列表仍保留） =====
  const silenceTask = useCallback((taskId: string, label?: string) => {
    silenceTaskNotification(taskId, label)
  }, [])

  const unsilenceTask = useCallback((taskId: string) => {
    unsilenceTaskNotification(taskId)
  }, [])

  const toggleDnd = useCallback(() => {
    toggleDndNotifications()
  }, [])

  const clearAllToasts = useCallback(() => {
    clearAllNotificationToasts()
  }, [])

  const clearSilencedTasks = useCallback(() => {
    useNotificationPreferenceStore.getState().clearSilencedTasks()
  }, [])

  return {
    popoverOpen,
    setPopoverOpen,
    activeTab,
    setActiveTab,
    notice,
    announcements,
    unreadCount,
    loading,
    markAllRead,
    dndEnabled,
    silencedTasks,
    silenceTask,
    unsilenceTask,
    clearSilencedTasks,
    toggleDnd,
    clearAllToasts,
  }
}

export type UseNotificationsReturn = ReturnType<typeof useNotifications>
export type { AppNotification, NotificationTab }
