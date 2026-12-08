/**
 * Progress 进度条（features/tasks 页面级 UI 件；基座 components/ui/ 未提供，
 * 照 09_任务域.md §7 token 口径实现——指示 `bg-primary`、执行中 `bg-info`、
 * 执行失败 `bg-destructive`、评估失败 `bg-warning` 顺排叠加）。
 * 纯 token 驱动，深浅色/多主题自动成立，无硬编码品牌色。
 */
import * as React from 'react'

import { cn } from '@/lib/utils'

export interface ProgressProps extends React.ComponentProps<'div'> {
  /** 进度 0-100 */
  value?: number
  /** 执行中进度（0-100，可选；接在已完成段之后） */
  runningValue?: number
  /** 执行失败进度（0-100，可选；接在执行中段之后，§4.3） */
  failedValue?: number
  /** 评估失败进度（0-100，可选；接在执行失败段之后，四段进度） */
  evaluationFailedValue?: number
  /** 尺寸 h-1（列表）| h-2（详情总进度） */
  size?: 'xs' | 'sm' | 'md'
}

export function Progress({
  value = 0,
  runningValue = 0,
  failedValue = 0,
  evaluationFailedValue = 0,
  size = 'sm',
  className,
  ...props
}: ProgressProps) {
  const clamped = Math.min(100, Math.max(0, value))
  // 四段顺排，累计不超过 100%：已完成 → 执行中 → 执行失败 → 评估失败
  const running = Math.min(100 - clamped, Math.max(0, runningValue))
  const failed = Math.min(100 - clamped - running, Math.max(0, failedValue))
  const evaluationFailed = Math.min(
    100 - clamped - running - failed,
    Math.max(0, evaluationFailedValue)
  )

  return (
    <div
      data-slot='progress'
      role='progressbar'
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(clamped)}
      className={cn(
        'bg-muted/60 flex w-full overflow-hidden rounded-full',
        size === 'xs' && 'h-1',
        size === 'sm' && 'h-1.5',
        size === 'md' && 'h-2',
        className
      )}
      {...props}
    >
      <div
        className='bg-primary h-full transition-all'
        style={{ width: `${clamped}%` }}
      />
      <div
        className='bg-info h-full transition-all'
        style={{ width: `${running}%` }}
      />
      <div
        className='bg-destructive h-full transition-all'
        style={{ width: `${failed}%` }}
      />
      <div
        className='bg-warning h-full transition-all'
        style={{ width: `${evaluationFailed}%` }}
      />
    </div>
  )
}
