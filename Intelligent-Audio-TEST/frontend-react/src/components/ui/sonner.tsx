/*
Copyright (C) 2023-2026 QuantumNous

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

For commercial licensing, please contact support@quantumnous.com
*/
'use client'

import {
  CheckmarkCircle02Icon,
  InformationCircleIcon,
  Alert02Icon,
  MultiplicationSignCircleIcon,
  Loading03Icon,
} from '@hugeicons/core-free-icons'
import { HugeiconsIcon } from '@hugeicons/react'
import { Toaster as Sonner, type ToasterProps } from 'sonner'

import { useTheme } from '@/context/theme-provider'
import { NOTIFICATION_VISIBLE_TOAST_LIMIT } from '@/lib/notification-toast-config'

// sonner 2.x 默认无障碍文案为英文（关闭按钮「Close toast」、容器「Notifications」），
// 全中文界面下统一改为中文（E2E-KNOWN-008）。
const TOAST_OPTIONS = {
  closeButtonAriaLabel: '关闭提示',
  duration: 4000,
  classNames: {
    toast: 'notification-toast',
    title: 'notification-toast-title',
    description: 'notification-toast-description',
    closeButton: 'notification-toast-close',
  },
}
const CONTAINER_ARIA_LABEL = '通知'
/** 右下角固定位置：底部留出 76px 给「全部清除」工具条，避免遮挡关闭按钮 */
const TOAST_OFFSET = { bottom: 76, right: 24 }
const MOBILE_TOAST_OFFSET = { bottom: 72, right: 16 }
/** 通知卡片限宽（窄屏自适应），配合 index.css 的高度/滚动约束避免长文本占满半屏 */
const TOAST_WIDTH = 'min(22rem, calc(100vw - 2rem))'

const Toaster = (props: ToasterProps) => {
  const { resolvedTheme } = useTheme()

  return (
    <Sonner
      theme={resolvedTheme}
      className='toaster group'
      position='bottom-right'
      closeButton
      richColors
      visibleToasts={NOTIFICATION_VISIBLE_TOAST_LIMIT}
      gap={12}
      offset={TOAST_OFFSET}
      mobileOffset={MOBILE_TOAST_OFFSET}
      toastOptions={TOAST_OPTIONS}
      containerAriaLabel={CONTAINER_ARIA_LABEL}
      icons={{
        success: (
          <HugeiconsIcon
            icon={CheckmarkCircle02Icon}
            strokeWidth={2}
            className='size-4'
          />
        ),
        info: (
          <HugeiconsIcon
            icon={InformationCircleIcon}
            strokeWidth={2}
            className='size-4'
          />
        ),
        warning: (
          <HugeiconsIcon
            icon={Alert02Icon}
            strokeWidth={2}
            className='size-4'
          />
        ),
        error: (
          <HugeiconsIcon
            icon={MultiplicationSignCircleIcon}
            strokeWidth={2}
            className='size-4'
          />
        ),
        loading: (
          <HugeiconsIcon
            icon={Loading03Icon}
            strokeWidth={2}
            className='size-4 animate-spin'
          />
        ),
      }}
      style={
        {
          '--width': TOAST_WIDTH,
          '--normal-bg': 'var(--popover)',
          '--normal-text': 'var(--popover-foreground)',
          '--normal-border': 'var(--border)',
          '--success-bg':
            'color-mix(in oklch, var(--success) 16%, var(--popover))',
          '--success-border':
            'color-mix(in oklch, var(--success) 35%, var(--border))',
          '--success-text': 'var(--success)',
          '--info-bg': 'color-mix(in oklch, var(--info) 16%, var(--popover))',
          '--info-border':
            'color-mix(in oklch, var(--info) 35%, var(--border))',
          '--info-text': 'var(--info)',
          '--warning-bg':
            'color-mix(in oklch, var(--warning) 18%, var(--popover))',
          '--warning-border':
            'color-mix(in oklch, var(--warning) 38%, var(--border))',
          '--warning-text': 'var(--warning)',
          '--error-bg':
            'color-mix(in oklch, var(--destructive) 16%, var(--popover))',
          '--error-border':
            'color-mix(in oklch, var(--destructive) 35%, var(--border))',
          '--error-text': 'var(--destructive)',
          '--border-radius': 'var(--radius)',
        } as React.CSSProperties
      }
      {...props}
    />
  )
}

export { Toaster }
