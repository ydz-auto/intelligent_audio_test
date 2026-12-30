/**
 * 工作台查询降级提示条：区分 429 限流与普通错误，统一提供「重试」按钮。
 * 加载态仍由调用方卡片/面板骨架承接（不渲染本提示条）。
 */
import { CircleAlert } from 'lucide-react'

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { getDashboardErrorCopy } from '@/features/dashboard/lib/query-error'
import { cn } from '@/lib/utils'

export interface DashboardQueryErrorProps {
  error: unknown
  onRetry?: () => void
  retrying?: boolean
  /** 错误主语文案（默认「统计」） */
  subject?: string
  className?: string
}

export function DashboardQueryError(props: DashboardQueryErrorProps) {
  const copy = getDashboardErrorCopy(props.error, props.subject)
  return (
    <Alert className={cn('bg-muted/30', props.className)}>
      <CircleAlert aria-hidden='true' />
      <AlertTitle>{copy.title}</AlertTitle>
      <AlertDescription>
        <div className='flex flex-wrap items-center justify-between gap-2'>
          <span>{copy.description}</span>
          {props.onRetry && (
            <Button
              variant='outline'
              size='sm'
              disabled={props.retrying}
              onClick={props.onRetry}
            >
              {props.retrying ? '重试中…' : '重试'}
            </Button>
          )}
        </div>
      </AlertDescription>
    </Alert>
  )
}
