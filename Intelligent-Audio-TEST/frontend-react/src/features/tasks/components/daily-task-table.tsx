/**
 * 日常任务表格（09_任务域.md §3.6，DataTablePage 骨架的轻量语义表格实现）。
 * 列：选择/任务名称/任务 ID/执行状态/评估状态/用例进度/预计完成/设备·API/标签/创建时间/操作。
 * 单元格 `py-2`、字号 13px；数值列 mono tabular-nums；回收站行 DISABLED_ROW（muted 底 + 左标线）。
 * INT-932：排序头为客户端排序（后端 /tasks TaskListQuery 无 sort 参数，FEAT 见后端）；
 * 服务端 sortBy/sortOrder 落地后切换为 URL 化参数。
 */
import { ArrowDown, ArrowUp, ChevronsUpDown, ClipboardList, RefreshCw, Sparkles, Star, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { useNavigate } from '@tanstack/react-router'

import { usePermissions } from '@/application/hooks/use-permissions'
import { UserDisplayName } from '@/components/common/user-display-name'
import { CopyButton } from '@/components/copy-button'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from '@/components/ui/empty'
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover'
import { Skeleton } from '@/components/ui/skeleton'
import { cn } from '@/lib/utils'
import { AiButton } from '@/components/common/ai-button'
import { StatusBadge } from '@/features/dashboard/components/ui/status-badge'
import { TaskAnalysisDialog } from '@/features/ai-analysis/components/task-analysis-dialog'
import type { TaskListItem } from '@/domain/models/task'
import {
  formatDateTime,
  getEvaluationStatusMeta,
  getExecutionStatusMeta,
} from '@/features/tasks/constants'
import { formatLocalWallClock } from '@/features/tasks/lib/date-time'
import { Progress } from '@/features/tasks/components/ui/progress'
import { TaskBulkActions } from '@/features/tasks/components/task-bulk-actions'
import { TaskRowActions } from '@/features/tasks/components/task-row-actions'
import { MERGE_TYPE_LABELS } from '@/features/tasks/cherry-pick/constants'

/** 列显隐选项（视图下拉，§3.5；任务类型概念已移除——INT-1241，不再有「类型」列） */
const COLUMN_OPTIONS = [
  { key: 'name', label: '任务名称' },
  { key: 'id', label: '任务 ID' },
  { key: 'execution', label: '执行状态' },
  { key: 'evaluation', label: '评估状态' },
  { key: 'progress', label: '用例进度' },
  { key: 'expectedComplete', label: '预计完成' },
  { key: 'resources', label: '设备/API' },
  { key: 'tags', label: '标签' },
  { key: 'createdAt', label: '创建时间' },
  { key: 'creator', label: '创建人' },
  { key: 'updatedBy', label: '更新人' },
] as const

type ColumnKey = (typeof COLUMN_OPTIONS)[number]['key']

const DEFAULT_VISIBLE: ColumnKey[] = [
  'name',
  'id',
  'execution',
  'evaluation',
  'progress',
  'expectedComplete',
  'tags',
  'createdAt',
  'creator',
  'updatedBy',
]

/** 预计完成列单元格：主行墙钟时刻 + 次行预计总时长（后端已按执行域给值） */
function ExpectedCompleteCell({ task }: { task: TaskListItem }) {
  if (task.deleted) {
    return <td className='text-muted-foreground px-3 py-2'>—</td>
  }
  return (
    <td className='px-3 py-2 whitespace-nowrap'>
      <span className='font-mono text-xs tabular-nums'>
        {formatLocalWallClock(task.expectedCompleteTime)}
      </span>
      <span className='text-muted-foreground block text-[11px]'>
        预计总时长 {task.expectedTotalTime ?? '—'}
      </span>
    </td>
  )
}

function FavoriteUsers({ userIds }: { userIds: number[] }) {
  if (userIds.length === 0) return null
  const shown = userIds.slice(0, 2)
  return (
    <span
      className='text-muted-foreground inline-flex max-w-56 items-center gap-1 text-[11px]'
      title={`收藏人（${userIds.length}）`}
    >
      <Star aria-hidden='true' className='text-warning size-3 shrink-0 fill-current' />
      <span className='truncate'>
        收藏：
        {shown.map((id, idx) => (
          <span key={id}>
            {idx > 0 ? '、' : ''}
            <UserDisplayName userId={id} />
          </span>
        ))}
        {userIds.length > shown.length ? ` +${userIds.length - shown.length}` : ''}
      </span>
    </span>
  )
}

function TagCell({ tags }: { tags: string[] }) {  if (tags.length === 0) return <span className='text-muted-foreground'>—</span>
  const visible = tags.slice(0, 2)
  return (
    <div className='flex flex-wrap items-center gap-1'>
      {visible.map((tag) => (
        <Badge key={tag} variant='outline' className='rounded-md px-1.5'>
          {tag}
        </Badge>
      ))}
      {tags.length > 2 && (
        <Badge variant='secondary' className='rounded-md px-1.5'>
          +{tags.length - 2}
        </Badge>
      )}
    </div>
  )
}

/** 可排序列键（INT-932 客户端排序；服务端 sort_by/sort_order 落地后切换） */
type SortKey = 'name' | 'execution' | 'createdAt'

type SortState = { key: SortKey; dir: 'asc' | 'desc' } | null

/** 表头文案 → 排序键映射（仅三列可排序，与 SORT_VALUE 对齐） */
const SORT_KEY_BY_LABEL: Record<string, SortKey> = {
  任务名称: 'name',
  执行状态: 'execution',
  创建时间: 'createdAt',
}

/** 排序取值器（name/createdAt 字符串比较，execution 按原始枚举排序） */
const SORT_VALUE: Record<SortKey, (t: TaskListItem) => string> = {
  name: (t) => t.name ?? '',
  execution: (t) => t.executionStatus ?? '',
  createdAt: (t) => t.createdAt ?? '',
}

function compareTasks(a: TaskListItem, b: TaskListItem, sort: NonNullable<SortState>): number {
  const va = SORT_VALUE[sort.key](a)
  const vb = SORT_VALUE[sort.key](b)
  const cmp = va.localeCompare(vb, 'zh-Hans-CN')
  return sort.dir === 'asc' ? cmp : -cmp
}

function SortableHeader({
  label,
  sort,
  onSort,
}: {
  label: string
  sort: SortState
  onSort: (key: SortKey) => void
}) {
  const active = sort?.key === SORT_KEY_BY_LABEL[label]
  const dir = active ? sort!.dir : null
  return (
    <button
      type='button'
      className={cn(
        'hover:text-foreground inline-flex shrink-0 items-center gap-1 text-xs font-medium whitespace-nowrap transition-colors',
        active ? 'text-foreground' : 'text-muted-foreground'
      )}
      title={dir ? (dir === 'asc' ? '升序排列（点击切换降序）' : '降序排列（点击切换升序）') : '点击排序'}
      onClick={() => onSort(SORT_KEY_BY_LABEL[label])}
    >
      {label}
      {dir === 'asc' ? (
        <ArrowUp aria-hidden='true' className='text-muted-foreground/70 size-3' />
      ) : dir === 'desc' ? (
        <ArrowDown aria-hidden='true' className='text-muted-foreground/70 size-3' />
      ) : (
        <ChevronsUpDown aria-hidden='true' className='text-muted-foreground/50 size-3' />
      )}
    </button>
  )
}

function ViewOptions({
  visible,
  onChange,
}: {
  visible: Set<ColumnKey>
  onChange: (visible: Set<ColumnKey>) => void
}) {
  return (
    <Popover>
      <PopoverTrigger
        render={
          <Button variant='outline' size='sm' className='h-8 gap-1.5 px-2.5 font-normal' />
        }
      >
        <span className='text-muted-foreground'>视图</span>
        <span className='font-medium'>切换列</span>
      </PopoverTrigger>
      <PopoverContent align='end' className='min-w-40 p-1.5'>
        {COLUMN_OPTIONS.map((option) => {
          const checked = visible.has(option.key)
          return (
            <label
              key={option.key}
              className='hover:bg-accent flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm transition-colors'
            >
              <Checkbox
                checked={checked}
                onCheckedChange={() => {
                  const next = new Set(visible)
                  if (checked) next.delete(option.key)
                  else next.add(option.key)
                  onChange(next)
                }}
              />
              {option.label}
            </label>
          )
        })}
      </PopoverContent>
    </Popover>
  )
}

export function DailyTaskTable({
  tasks,
  loading,
  error,
  onRetry,
  trash,
  onQuickView,
  onPublish,
  onBatchPublish,
  onJoinPick,
  onReexecute,
  onRename,
  onEditTags,
  onManageTags,
  onExport,
  onCompare,
  selected,
  onSelectionChange,
  onCreate,
}: {
  tasks: TaskListItem[]
  loading: boolean
  /** 列表请求失败（P1-3：错误态 + 重试，不再渲染空态） */
  error?: boolean
  onRetry?: () => void
  trash: boolean
  onQuickView: (task: TaskListItem) => void
  onPublish: (task: TaskListItem) => void
  onBatchPublish: (tasks: TaskListItem[]) => void
  /** 加入挑选（§2.2 裁定②） */
  onJoinPick?: (tasks: TaskListItem[]) => void
  /** 重新执行/重新评估 → §5.7 范围选择弹窗 */
  onReexecute: (task: TaskListItem, actionType: 'retry' | 'reevaluate') => void
  /** 重命名（INT-1290：行菜单「重命名」→ 名称编辑弹窗） */
  onRename?: (task: TaskListItem) => void
  /** 编辑任务标签（行菜单） */
  onEditTags?: (task: TaskListItem) => void
  /** 批量管理任务标签（勾选浮条） */
  onManageTags?: (tasks: TaskListItem[]) => void
  /** 导出数据 → §5.12 导出弹窗 */
  onExport: (tasks: TaskListItem[]) => void
  /** 任务对比（≥2）：生成对比报告后跳转报告页（INT-932 接线） */
  onCompare?: (tasks: TaskListItem[]) => void
  /** 勾选任务 id 集（受控：18 §3.8.1 工具栏「开始挑选」读取预选） */
  selected: Set<number>
  onSelectionChange: (next: Set<number>) => void
  onCreate: () => void
}) {
  const { hasPermission } = usePermissions()
  const navigate = useNavigate()
  const [visible, setVisible] = useState<Set<ColumnKey>>(
    () => new Set(DEFAULT_VISIBLE)
  )
  const [sort, setSort] = useState<SortState>(null)
  /** 灵犀分析弹窗目标任务（任务名旁开关入口，null=关闭） */
  const [analysisTask, setAnalysisTask] = useState<TaskListItem | null>(null)

  /** 客户端排序（INT-932；当前页已加载行内排序，服务端 sort 落地后切换） */
  const sortedTasks = sort
    ? [...tasks].sort((a, b) => compareTasks(a, b, sort))
    : tasks

  const handleSort = (key: SortKey) => {
    setSort((prev) =>
      prev?.key === key
        ? prev.dir === 'asc'
          ? { key, dir: 'desc' }
          : null
        : { key, dir: 'asc' }
    )
  }

  const toggleRow = (id: number, checked: boolean) => {
    const next = new Set(selected)
    if (checked) next.add(id)
    else next.delete(id)
    onSelectionChange(next)
  }

  const toggleAll = (checked: boolean) => {
    onSelectionChange(checked ? new Set(tasks.map((t) => t.id)) : new Set())
  }

  const allChecked = tasks.length > 0 && tasks.every((t) => selected.has(t.id))
  const col = (key: ColumnKey) => visible.has(key)

  if (loading) {
    return (
      <div className='rounded-xl border'>
        <Skeleton className='h-10 w-full rounded-none border-b' />
        {Array.from({ length: 6 }).map((_, i) => (
          <Skeleton key={i} className='h-12 w-full rounded-none border-b' />
        ))}
      </div>
    )
  }

  // P1-3：请求失败渲染错误态 + 重试（不再误示为空态）
  if (error) {
    return (
      <div className='bg-card ring-foreground/10 rounded-xl py-8 ring-1'>
        <Empty className='h-[400px]'>
          <EmptyMedia variant='icon'>
            <RefreshCw aria-hidden='true' className='size-4' />
          </EmptyMedia>
          <EmptyHeader>
            <EmptyTitle>任务列表加载失败</EmptyTitle>
            <EmptyDescription>请检查网络或后端服务后重试</EmptyDescription>
            {onRetry && (
              <EmptyContent>
                <Button variant='outline' size='sm' onClick={onRetry}>
                  重试
                </Button>
              </EmptyContent>
            )}
          </EmptyHeader>
        </Empty>
      </div>
    )
  }

  if (tasks.length === 0) {
    return (
      <div className='bg-card ring-foreground/10 rounded-xl py-8 ring-1'>
        <Empty className='h-[400px]'>
          <EmptyMedia variant='icon'>
            {trash ? <Trash2 aria-hidden='true' /> : <ClipboardList aria-hidden='true' />}
          </EmptyMedia>
          <EmptyHeader>
            <EmptyTitle>{trash ? '回收站为空' : '暂无测试任务'}</EmptyTitle>
            <EmptyDescription>
              {trash
                ? '回收站中的任务会显示在这里'
                : '点击右上角「创建新任务」发起第一次测试，或调整筛选条件'}
            </EmptyDescription>
          </EmptyHeader>
          {!trash && hasPermission('task:create') && (
            <EmptyContent>
              <Button size='sm' onClick={onCreate}>
                + 创建新任务
              </Button>
            </EmptyContent>
          )}
        </Empty>
      </div>
    )
  }

  return (
    <div className='bg-card ring-foreground/10 overflow-hidden rounded-xl ring-1'>
      {/* 工具栏（搜索已并入筛选栏，此处仅视图选项与选择计数） */}
      <div className='flex items-center justify-between gap-2 border-b px-3 py-2'>
        <p className='text-muted-foreground text-xs'>
          {selected.size > 0 ? `已选择 ${selected.size} 个任务` : '全选以进行批量操作'}
        </p>
        <ViewOptions visible={visible} onChange={setVisible} />
      </div>

      <div className='overflow-x-auto'>
        <table className='w-full min-w-[1080px] text-[13px]'>
          <thead>
            <tr className='bg-[var(--table-header)] text-xs'>
              <th className='w-11 px-3 py-2'>
                <Checkbox
                  checked={allChecked}
                  aria-label='全选'
                  onCheckedChange={toggleAll}
                />
              </th>
              {col('name') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>
                  <SortableHeader label='任务名称' sort={sort} onSort={handleSort} />
                </th>
              )}
              {col('id') && <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>任务 ID</th>}
              {col('execution') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>
                  <SortableHeader label='执行状态' sort={sort} onSort={handleSort} />
                </th>
              )}
              {col('evaluation') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>评估状态</th>
              )}
              {col('progress') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>用例进度</th>
              )}
              {col('expectedComplete') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>预计完成</th>
              )}
              {col('resources') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>设备/API</th>
              )}
              {col('tags') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>标签</th>
              )}
              {col('createdAt') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>
                  <SortableHeader label='创建时间' sort={sort} onSort={handleSort} />
                </th>
              )}
              {col('creator') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>创建人</th>
              )}
              {col('updatedBy') && (
                <th className='px-3 py-2 text-left font-medium whitespace-nowrap'>更新人</th>
              )}
              <th className='w-28 px-3 py-2 text-right font-medium whitespace-nowrap'>操作</th>
            </tr>
          </thead>
          <tbody>
            {sortedTasks.map((task) => {
              const execMeta = getExecutionStatusMeta(task.executionStatus)
              const evalMeta = getEvaluationStatusMeta(task.evaluationStatus)
              const disabled = task.deleted
              const completed = task.completedCases ?? 0
              const total = task.totalCases ?? 0
              const execFailed = task.executionFailedCases ?? 0
              const evalFailed = task.evaluationFailedCases ?? 0
              const running = task.runningCases ?? 0
              const evaluating = task.evaluatingCases ?? 0
              const queued = task.queuedCases ?? 0
              const progress =
                total > 0 ? Math.round((completed / total) * 100) : 0
              const runningProgress =
                total > 0 ? Math.round((running / total) * 100) : 0
              const execFailedProgress =
                total > 0 ? Math.round((execFailed / total) * 100) : 0
              const evalFailedProgress =
                total > 0 ? Math.round((evalFailed / total) * 100) : 0
              // INT-1498：挑选合并容器标识（merge_type 为准；旧后端仅返 is_cherry_pick 时按结果挑选）
              const mergeType = task.mergeType ?? (task.isCherryPick ? 'picked' : null)
              const sourceCount = task.sourceTaskCount ?? task.sourceTasks.length
              const mergeDesc = mergeType
                ? [
                    MERGE_TYPE_LABELS[mergeType],
                    sourceCount > 0 ? `来源 ${sourceCount} 个任务` : null,
                    task.sourceResultCount != null ? `结果 ${task.sourceResultCount} 条` : null,
                  ]
                    .filter(Boolean)
                    .join(' · ')
                : null

              return (
                <tr
                  key={task.id}
                  data-state={selected.has(task.id) ? 'selected' : undefined}
                  className={cn(
                    'hover:bg-muted/40 border-border/60 border-b transition-colors',
                    selected.has(task.id) && 'bg-accent/40',
                    disabled && 'bg-[var(--table-disabled)] text-muted-foreground',
                    disabled && '[&>td:first-child]:border-l-4 [&>td:first-child]:border-l-[var(--table-disabled-border)]'
                  )}
                >
                  <td className='px-3 py-2'>
                    <Checkbox
                      checked={selected.has(task.id)}
                      aria-label={`选择 ${task.name}`}
                      onCheckedChange={(c) => toggleRow(task.id, c)}
                    />
                  </td>
                  {col('name') && (
                    <td className='max-w-72 px-3 py-2'>
                      <div className='flex items-center gap-2'>
                        <button
                          type='button'
                          className='block min-w-0 flex-1 text-left'
                          onClick={() =>
                            void navigate({
                              to: '/tasks/$tab',
                              params: { tab: String(task.id) },
                              search: true,
                            })
                          }
                          title='查看详情'
                        >
                        <span className='flex items-center gap-1.5 font-medium truncate'>
                          {(task.favoriteUserIds?.length ?? 0) > 0 && (
                            <FavoriteUsers userIds={task.favoriteUserIds ?? []} />
                          )}
                          <span className='truncate'>{task.name}</span>
                          {mergeType && (
                            <Badge
                              variant={mergeType === 'whole' ? 'secondary' : 'outline'}
                              className='shrink-0'
                              title={mergeDesc ?? undefined}
                            >
                              挑选合并
                            </Badge>
                          )}
                        </span>
                        <span className='text-muted-foreground block truncate'>
                          {disabled ? (
                            <>
                              删除时间 {formatDateTime(task.deletedAt)} · 删除人{' '}
                              {task.deletedByUserId ? (
                                <UserDisplayName userId={task.deletedByUserId} />
                              ) : (
                                '—'
                              )}
                            </>
                          ) : mergeDesc ? (
                            `${mergeDesc}${task.description ? ` · ${task.description}` : ''}`
                          ) : (
                            (task.description ?? '')
                          )}
                        </span>
                      </button>
                        {/* 灵犀分析按钮（点开该任务的灵犀分析：任务总结 + 用例分析，可追问） */}
                        <AiButton
                          size='xs'
                          className='text-foreground h-6 shrink-0 px-1.5 text-[11px]'
                          aria-label={`灵犀分析：${task.name}`}
                          title='灵犀分析：查看该任务的分析结论'
                          onClick={() => setAnalysisTask(task)}
                        >
                          <Sparkles aria-hidden='true' className='size-3' />
                          灵犀分析
                        </AiButton>
                      </div>
                    </td>
                  )}
                  {col('id') && (
                    <td className='px-3 py-2'>
                      <span className='bg-muted text-muted-foreground inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 font-mono text-xs tabular-nums'>
                        {task.id}
                        <CopyButton
                          value={String(task.id)}
                          aria-label='复制任务 ID'
                          successTooltip='任务 ID 已复制'
                          className='-mr-1 size-4 [&_svg]:size-2.5'
                        />
                      </span>
                    </td>
                  )}
                  {col('execution') && (
                    <td className='px-3 py-2'>
                      {disabled ? (
                        <StatusBadge label='已删除' variant='danger' />
                      ) : (
                        <StatusBadge
                          label={execMeta.label}
                          variant={execMeta.variant}
                          pulse={execMeta.pulse}
                        />
                      )}
                    </td>
                  )}
                  {col('evaluation') && (
                    <td className='px-3 py-2'>
                      <StatusBadge
                        label={evalMeta.label}
                        variant={evalMeta.variant}
                        pulse={evalMeta.pulse}
                      />
                    </td>
                  )}
                  {col('progress') && (
                    <td
                      className='min-w-52 px-3 py-2'
                      title={`已完成 ${completed} · 执行中 ${running} · 评估中 ${evaluating} · 排队中 ${queued} · 执行失败 ${execFailed} · 评估失败 ${evalFailed} · 共 ${total} 条用例`}
                    >
                      <div className='flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] leading-4 whitespace-nowrap tabular-nums'>
                        <span className='text-primary'>{completed}</span>
                        <span className='text-info'>{running}</span>
                        <span className='text-destructive'>{execFailed}</span>
                        <span className='text-warning'>{evalFailed}</span>
                      </div>
                      <Progress
                        value={progress}
                        runningValue={runningProgress}
                        failedValue={execFailedProgress}
                        evaluationFailedValue={evalFailedProgress}
                        size='xs'
                        className='mt-1'
                      />
                    </td>
                  )}
                  {col('expectedComplete') && <ExpectedCompleteCell task={task} />}
                  {col('resources') && (
                    <td className='px-3 py-2 text-muted-foreground whitespace-nowrap'>
                      {task.deviceCount ? `${task.deviceCount} 设备` : ''}
                      {task.deviceCount && task.apiCount ? ' · ' : ''}
                      {task.apiCount ? `${task.apiCount} API` : ''}
                      {!task.deviceCount && !task.apiCount ? '—' : ''}
                    </td>
                  )}
                  {col('tags') && (
                    <td className='px-3 py-2'>
                      <TagCell tags={task.tags} />
                    </td>
                  )}
                  {col('createdAt') && (
                    <td className='px-3 py-2 font-mono text-xs whitespace-nowrap tabular-nums'>
                      {formatDateTime(task.createdAt)}
                    </td>
                  )}
                  {col('creator') && (
                    <td className='px-3 py-2 text-xs whitespace-nowrap'>
                      <UserDisplayName userId={task.createdByUserId} />
                    </td>
                  )}
                  {col('updatedBy') && (
                    <td className='px-3 py-2 text-xs whitespace-nowrap'>
                      <UserDisplayName userId={task.updatedByUserId} />
                    </td>
                  )}
                  <td className='px-3 py-2 text-right'>
                    <TaskRowActions
                      task={task}
                      onQuickView={onQuickView}
                      onPublish={onPublish}
                      onReexecute={onReexecute}
                      onRename={onRename}
                      onEditTags={onEditTags}
                    />
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      <TaskBulkActions
        tasks={tasks}
        selected={selected}
        onClear={() => onSelectionChange(new Set())}
        trash={trash}
        onBatchPublish={onBatchPublish}
        onJoinPick={onJoinPick}
        onManageTags={onManageTags}
        onExport={onExport}
        onCompare={onCompare}
      />

      {/* 灵犀分析（任务名旁按钮入口：任务总结 + 用例分析预览，默认全勾） */}
      {analysisTask && (
        <TaskAnalysisDialog
          open
          onOpenChange={(open) => !open && setAnalysisTask(null)}
          taskId={analysisTask.id}
          taskName={analysisTask.name}
        />
      )}
    </div>
  )
}
