/**
 * 右下角通知操作条（components 层）：存在通知层 toast（notify: 前缀）时显示
 * 「共 N 条通知」与「全部清除」。
 *
 * 位置固定在 Sonner 通知栈下方（Toaster 底部偏移 76px 留位），不与卡片重叠；
 * 超过可见上限（3 条）时 Sonner 自动折叠，这里明确告知「已折叠 N 条」并提供一键清除；
 * 统计与清除只作用于通知层，不误伤登录失败/保存成功/表单校验等非通知 toast。
 */
import { useSonner } from 'sonner'

import { Button } from '@/components/ui/button'
import { clearAllNotificationToasts } from '@/application/notifications/notification-toast-manager'
import {
  NOTIFICATION_VISIBLE_TOAST_LIMIT,
  isNotificationToastId,
} from '@/lib/notification-toast-config'

export function NotificationToastToolbar() {
  const { toasts } = useSonner()
  // 只统计通知层 toast（notify: 前缀）：登录失败/保存成功/表单校验等非通知 toast 不显示工具条
  const activeToasts = toasts.filter(
    (item) => !item.delete && isNotificationToastId(item.id)
  )
  if (activeToasts.length === 0) return null

  const hiddenCount = Math.max(
    0,
    activeToasts.length - NOTIFICATION_VISIBLE_TOAST_LIMIT
  )

  return (
    <div
      role='group'
      aria-label='通知操作'
      // z-50：与 Dialog/Sheet/Popover 弹层同层，弹层 portal 后挂载可覆盖工具条；
      // 远低于 Sonner toaster（999999999）且不与其重叠（Toaster 底部偏移 76px）
      className='bg-popover text-popover-foreground border-border fixed right-20 bottom-4 z-50 flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs shadow-md sm:right-24 sm:bottom-6'
    >
      <span className='text-muted-foreground tabular-nums' aria-live='polite'>
        {hiddenCount > 0
          ? `共 ${activeToasts.length} 条通知（已折叠 ${hiddenCount} 条）`
          : `共 ${activeToasts.length} 条通知`}
      </span>
      <Button
        size='xs'
        variant='outline'
        className='h-6 rounded-full px-2 text-xs'
        onClick={() => clearAllNotificationToasts()}
      >
        全部清除
      </Button>
    </div>
  )
}
