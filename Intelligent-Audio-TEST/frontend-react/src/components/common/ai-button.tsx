/**
 * AI 主题按钮（灵犀能力统一入口视觉，components/common 页级通用件）。
 * 视觉口径：按钮底保持中性（ghost，可被调用方覆盖为 outline），只把**图标**染成
 * 平台 AI 流动渐变（`.ai-icon-flow` 引用 ai-icon-gradient 的描边渐变），
 * 避免整块渐变底在列表行里过于抢眼。凡触发 AI 能力的按钮统一用它。
 */
import type { ComponentProps } from 'react'

import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

export function AiButton(props: ComponentProps<typeof Button>) {
  return (
    <Button
      variant='ghost'
      {...props}
      className={cn('ai-icon-flow font-semibold', props.className)}
    />
  )
}
