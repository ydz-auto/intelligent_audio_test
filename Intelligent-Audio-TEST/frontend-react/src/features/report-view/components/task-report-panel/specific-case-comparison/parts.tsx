/**
 * 具体用例（SpecificCaseComparison）的纯展示子组件 / 口径工具（从主文件拆出，行为不变）：
 * 资源筛选作用域裁剪、节点分页、状态归一与徽章、分组头、以及筛选项常量与视图态类型。
 */
import { useEffect, useState, type ReactNode } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { caseResourceKeys, type MergedReportCase, type ReportCaseView } from '@/application/report-view/report-case-view-model'
import type { CaseFilters } from '@/application/report-view/use-report-cases'
import type { ReportCaseItem, ReportDetailData } from '@/domain/models/report'
import { cn } from '@/lib/utils'

import {
  matchTargetFilter,
  type TargetFilterValue,
} from '../../case-report-detail/target-filter-bar'
import type { ReportCaseSubGroup } from '../specific-case-grouping'

/** 日志下载进度视图态（§4.10b：进度 Dialog 受控数据，由真实下载流计算） */
export interface LogDownloadViewState {
  /** 所选文件数（正在下载日志（{n} 个文件）） */
  fileCount: number
  /**
   * 传输总字节（进度分母；INT-1905 P3-5：取 Content-Length / presigned 信封 size，
   * 与分子 downloaded 同为压缩后的 zip 字节；未知为 0 → 不确定进度条）
   */
  totalSize: number
  /** 已下载字节（传输层，压缩后的 zip 字节） */
  downloaded: number
  /** 下载速度（bytes/s，500ms 采样） */
  speed: number
  /** 是否完成 */
  done: boolean
}

/** 组织维度（INT-1125：分组视图/标签视图，照 18_挑选合并 §3.8.3 用例层组织语义） */
export type OrgDimension = 'group' | 'tag'

/** 节点内 / 视图内一次加载的用例数（「加载更多（剩余 {n}）」） */
export const NODE_PAGE_SIZE = 20

/** 非导出态不计算导出内筛选选项（空引用稳定，避免 memo 抖动） */
export const EMPTY_EXPORT_FILTER_DATA = {
  groups: [] as { name: string; count: number }[],
  tagCounts: {} as Record<string, number>,
  metricNames: [] as string[],
}

/** 选项值兜底：真实库聚合行存在缺名项（all_metrics.name / tag_name 为空） */
export function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0
}

/** 三视图档位定义（结果类型视图按数据显隐） */
export const VIEW_LABELS: Record<ReportCaseView, string> = {
  case: '用例视图',
  resource: '设备视图',
  resultType: '结果类型视图',
}

/** 状态筛选哨兵值（照任务详情「关联用例」全部状态口径） */
export const STATUS_FILTER_ALL = 'all'

/** 资源排序哨兵值：全部资源（平均） */
export const SORT_RESOURCE_ALL = 'all'

/**
 * 排序方式选项：Select 根 items 与弹层共用同一份，
 * 让 Base UI SelectValue 用中文 label 回显（否则回退显示 name/createdat/metric 原始 value）。
 */
export const SORT_BY_OPTIONS: Array<{
  value: NonNullable<CaseFilters['sortBy']>
  label: string
}> = [
  { value: 'name', label: '按名称' },
  { value: 'createdat', label: '按创建时间' },
  { value: 'metric', label: '按评估维度' },
]

/** 结果状态筛选选项（匹配 overallStatusOf 归一值） */
export const CASE_RESULT_STATUS_OPTIONS: Array<{ value: string; label: string }> = [
  { value: STATUS_FILTER_ALL, label: '全部状态' },
  { value: 'pass', label: '通过' },
  { value: 'fail', label: '失败' },
  { value: 'warning', label: '警告' },
  { value: 'skip', label: '跳过' },
  { value: 'unknown', label: '未知' },
]

/** 叶表渲染上下文（按视图给行集锚点） */
export interface LeafContext {
  view: ReportCaseView
  resourceKey?: string
  resultType?: string
}

/**
 * 报告级资源筛选作用域：按设备/API × 结果类型收窄用例的 metrics / results / resourceLogs。
 * 用例原有资源全部被筛掉时返回 null（该用例不再出现在具体用例列表）。
 */
export function scopeCaseItemByTarget(
  caseItem: ReportCaseItem,
  headers: ReportDetailData['summary']['resource_headers'],
  filter: TargetFilterValue
): ReportCaseItem | null {
  const keep = (resource: string | null | undefined) =>
    matchTargetFilter(String(resource ?? ''), headers ?? [], filter)
  const metrics: ReportCaseItem['metrics'] = Array.isArray(caseItem.metrics)
    ? caseItem.metrics.filter((group) => keep(group.resource))
    : Object.fromEntries(
        Object.entries(caseItem.metrics ?? {}).filter(([resource]) => keep(resource))
      )
  const results = (caseItem.results ?? []).filter((result) => keep(result.resource))
  const hadResources = caseResourceKeys(caseItem).length > 0
  if (hadResources && caseResourceKeys({ ...caseItem, metrics, results }).length === 0) {
    return null
  }
  const resourceLogs = (caseItem as ReportCaseItem & { resourceLogs?: Record<string, string> })
    .resourceLogs
  const scopedLogs = resourceLogs
    ? Object.fromEntries(Object.entries(resourceLogs).filter(([resource]) => keep(resource)))
    : resourceLogs
  const scoped: ReportCaseItem & { resourceLogs?: Record<string, string> } = {
    ...caseItem,
    metrics,
    results,
    resourceLogs: scopedLogs,
  }
  return scoped
}

export function NodeCases({
  cases,
  leaf,
  renderOrgLayer,
}: {
  cases: MergedReportCase[]
  leaf: LeafContext
  renderOrgLayer: (cases: MergedReportCase[]) => ReactNode
}) {
  const [limit, setLimit] = useState(NODE_PAGE_SIZE)
  useEffect(() => {
    setLimit(NODE_PAGE_SIZE)
  }, [leaf.view, leaf.resourceKey, leaf.resultType])
  const shown = cases.slice(0, limit)
  return (
    <div className='space-y-2'>
      {renderOrgLayer(shown)}
      {cases.length > shown.length && (
        <div className='flex justify-center'>
          <Button
            variant='outline'
            size='sm'
            className='h-7 px-3 text-xs'
            onClick={() => setLimit((n) => n + NODE_PAGE_SIZE)}
          >
            加载更多（剩余 {cases.length - shown.length}）
          </Button>
        </div>
      )}
    </div>
  )
}

/** 用例整体状态（后端枚举未归一：completed/成功 同义，§10-11） */
export function overallStatusOf(c: ReportCaseItem): 'pass' | 'fail' | 'warning' | 'skip' | 'unknown' {
  const statuses = c.results.map((r) => r.status ?? '')
  const has = (...values: string[]) => statuses.some((s) => values.includes(s))
  if (has('failed', '失败', '执行失败')) return 'fail'
  if (has('skipped', '跳过', '已跳过')) return 'skip'
  if (has('warning', '警告')) return 'warning'
  return statuses.length > 0 ? 'pass' : 'unknown'
}

/** 资源执行状态 → 语义点（completed/成功、failed/失败、warning/警告、其余 neutral） */
export function resourceStatus(status?: string): string {
  const s = status ?? ''
  if (s === 'completed' || s === '成功' || s === 'success' || s === '已完成') return 'pass'
  if (s === 'failed' || s === '失败' || s === '执行失败') return 'fail'
  if (s === 'warning' || s === '警告') return 'warning'
  return 'unknown'
}

/** 资源执行状态中文（§3.3.4 STATUS_LABELS 同源；中英文枚举都归一为中文） */
export function resourceStatusLabel(status?: string): string {
  const map: Record<string, string> = {
    completed: '成功',
    success: '成功',
    成功: '成功',
    已完成: '成功',
    failed: '失败',
    失败: '失败',
    执行失败: '失败',
    warning: '警告',
    警告: '警告',
    running: '执行中',
    'in-progress': '执行中',
    执行中: '执行中',
    pending: '排队中',
    排队中: '排队中',
    skipped: '已跳过',
    跳过: '已跳过',
    已跳过: '已跳过',
  }
  return map[status ?? ''] ?? (status ?? '未知')
}

export function resourceStatusVariant(status?: string): 'secondary' | 'destructive' | 'warning' | 'outline' {
  const normalized = resourceStatus(status)
  if (normalized === 'pass') return 'secondary'
  if (normalized === 'fail') return 'destructive'
  if (normalized === 'warning') return 'warning'
  return 'outline'
}

export function StatusDot({ status, className }: { status: string; className?: string }) {
  const color =
    status === 'pass' || status === 'completed'
      ? 'bg-success'
      : status === 'fail' || status === 'failed'
        ? 'bg-destructive'
        : status === 'warning'
          ? 'bg-warning'
          : status === 'skip'
            ? 'bg-muted'
            : 'bg-muted-foreground/40'
  return <span aria-hidden='true' className={cn('size-2 shrink-0 rounded-full', color, className)} />
}

/**
 * 报告用例分组头（§3.3.7 用例卡片组织 INT-1125：组头 = 组名 + 计数「{n} 个用例」；
 * 照 case-sub-group-header 形态——按标签子组带色点 + 分类角标，「未分类 / 未设置标签」兜底组末尾弱化）。
 */
export function ReportGroupHeader({
  group,
  muted = false,
  trailing,
}: {
  group: ReportCaseSubGroup
  /** 未分类/未设置标签桶：弱化（末尾） */
  muted?: boolean
  /** 行尾附加（导出态的展开/收起箭头） */
  trailing?: ReactNode
}) {
  return (
    <div
      className={cn(
        'flex flex-wrap items-center gap-2 px-1 py-1.5',
        muted && 'bg-muted/40 rounded-md px-2'
      )}
    >
      {group.color && (
        <span
          aria-hidden='true'
          className='size-2 shrink-0 rounded-full'
          style={{ backgroundColor: group.color }}
        />
      )}
      <span className={cn('text-sm font-medium', muted && 'text-muted-foreground')}>
        {group.label}
      </span>
      {group.categoryName && (
        <span className='text-muted-foreground text-xs'>{group.categoryName}</span>
      )}
      <Badge
        variant='secondary'
        className='rounded-md px-1.5 font-mono text-[11px] tabular-nums'
        data-export-group-count=''
      >
        {group.cases.length} 个用例
      </Badge>
      {trailing}
    </div>
  )
}
