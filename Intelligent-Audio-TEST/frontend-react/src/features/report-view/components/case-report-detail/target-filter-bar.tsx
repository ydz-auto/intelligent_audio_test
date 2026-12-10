/**
 * 报告顶部资源筛选条：设备/API × 结果类型。
 *
 * 取代原单选 TargetTabBar 的两个盲区：
 * 1. 只能选一个设备/API，无法同时收窄多个目标；
 * 2. 同设备多结果类型（实时 / 最终 / 录音）无法筛选。
 *
 * `undefined` 表示「全部」；空数组表示用户显式取消全部（页面应显示空态）。
 */
import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'
import { DEFAULT_RESULT_TYPE, parseResultType, resultTypeText } from '@/application/report-view/result-type'
import type { ReportResourceHeader } from '@/domain/models/report'
import { resourceColumnLabel } from './case-report-utils'

export interface TargetFilterValue {
  resources?: string[]
  resultTypes?: string[]
}

function toggle(value: string[] | undefined, item: string): string[] {
  const current = value ?? []
  const next = current.includes(item) ? current.filter((v) => v !== item) : [...current, item]
  return next
}

function Chip({
  active,
  children,
  onClick,
}: {
  active: boolean
  children: ReactNode
  onClick: () => void
}) {
  return (
    <button
      type='button'
      aria-pressed={active}
      className={cn(
        'rounded-md px-2.5 py-1 text-xs transition-colors',
        active ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:bg-muted'
      )}
      onClick={onClick}
    >
      {children}
    </button>
  )
}

export function TargetFilterBar({
  resourceKeys,
  headers,
  selected,
  onChange,
  label = '设备/API',
}: {
  resourceKeys: string[]
  headers: ReportResourceHeader[]
  selected: TargetFilterValue
  onChange: (next: TargetFilterValue) => void
  label?: string
}) {
  const types = Array.from(
    new Set(resourceKeys.map((key) => parseResultType(key, headers)))
  ).sort((a, b) => {
    const order = ['realtime', 'final', 'recording', DEFAULT_RESULT_TYPE]
    const ia = order.indexOf(a)
    const ib = order.indexOf(b)
    return (ia < 0 ? order.length : ia) - (ib < 0 ? order.length : ib)
  })
  if (resourceKeys.length <= 1 && types.length <= 1) return null

  const allResources = selected.resources === undefined
  const allTypes = selected.resultTypes === undefined

  // 滚动时固定在报告滚动容器视口顶部（容器 .report-view-container 紧贴全局 Header 下沿，
  // 故 top-0 即 Header 底部；z-30 低于 Header 的 z-40，滚动内容从下方穿过）
  return (
    <div
      className='bg-background/95 supports-[backdrop-filter]:bg-background/80 sticky top-0 z-30 flex flex-col gap-1 rounded-lg border px-2 py-1.5 backdrop-blur'
      data-report-target-filter
    >
      <div className='flex flex-wrap items-center gap-1' role='group' aria-label={`${label}筛选`}>
        <span className='text-muted-foreground mr-1 text-xs'>{label}</span>
        <Chip active={allResources} onClick={() => onChange({ ...selected, resources: undefined })}>
          全部
        </Chip>
        {resourceKeys.map((key) => (
          <Chip
            key={key}
            active={!allResources && (selected.resources ?? []).includes(key)}
            onClick={() => {
              const next = toggle(selected.resources, key)
              onChange({ ...selected, resources: next.length === resourceKeys.length ? undefined : next })
            }}
          >
            {resourceColumnLabel(key, headers, resourceKeys)}
          </Chip>
        ))}
      </div>
      {types.length > 1 && (
        <div className='flex flex-wrap items-center gap-1' role='group' aria-label='结果类型筛选'>
          <span className='text-muted-foreground mr-1 text-xs'>结果类型</span>
          <Chip active={allTypes} onClick={() => onChange({ ...selected, resultTypes: undefined })}>
            全部
          </Chip>
          {types.map((type) => (
            <Chip
              key={type}
              active={!allTypes && (selected.resultTypes ?? []).includes(type)}
              onClick={() => {
                const next = toggle(selected.resultTypes, type)
                onChange({ ...selected, resultTypes: next.length === types.length ? undefined : next })
              }}
            >
              {resultTypeText(type)}
            </Chip>
          ))}
        </div>
      )}
    </div>
  )
}

/** 资源 key 是否命中筛选（未选择 = 全部命中） */
export function matchTargetFilter(
  key: string | undefined,
  headers: ReportResourceHeader[],
  selected: TargetFilterValue
): boolean {
  const resourceKey = String(key ?? '')
  if (selected.resources !== undefined && !selected.resources.includes(resourceKey)) return false
  if (selected.resultTypes !== undefined) {
    const type = parseResultType(resourceKey, headers)
    if (!selected.resultTypes.includes(type)) return false
  }
  return true
}
