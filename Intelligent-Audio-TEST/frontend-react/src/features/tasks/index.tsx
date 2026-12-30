/**
 * 任务域页（09_任务域.md §3 + 18_挑选合并交互重设计.md §2.2，SectionPageLayout fixedContent + 三页签 + DataTablePage 骨架）。
 * 装配：Title「任务管理」/ Actions（创建新任务·导入数据·查看统计图表）/
 * Content（Tabs → 筛选工具栏 → 页签表格 → 批量浮条）/ Footer（分页 Portal）。
 * 页签路径式 /tasks/$tab（白名单校验在路由层）；「挑选合并」页签由 CherryPickTab 自持
 * （统一容器列表 + 四步向导），旧「合并」页签已收编（§2.2 裁定①）。
 * 模态窗群：任务类型/发布/快速查看 + §5.7 重新执行·重新评估范围 + §5.12 导出/导入数据
 * + 链路 2 增量导出 / 增量导入（INT-1765：单任务两段子集导出、合并回原任务不回灌副本）。
 */
import { Link, useNavigate, useSearch } from '@tanstack/react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ChartLine, FileDown, FileUp, Plus } from 'lucide-react'
import { useEffect, useMemo, useState, useCallback } from 'react'
import { toast } from 'sonner'

import { usePermissions } from '@/application/hooks/use-permissions'
import { useAlgorithmOptions } from '@/application/hooks/use-algorithm-options'
import { useTasksList, type TaskListFilters } from '@/application/tasks/use-tasks-list'
import { useCherryPickContainers } from '@/application/tasks/cherry-pick/use-cherry-pick-containers'
import { SectionPageLayout } from '@/components/layout/components/section-page-layout'
import { Button } from '@/components/ui/button'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { ApiError } from '@/infrastructure/api/api-error'
import { useAlgorithmStore } from '@/infrastructure/stores/algorithm-store'
import { fetchPublishedTaskList, publishTask as publishTaskRequest } from '@/infrastructure/api/tasks-list-api'
import { compareReports } from '@/infrastructure/api/reports-api'
import type { PublishedTaskItem, TaskListItem } from '@/domain/models/task'
import {
  TASKS_TABS,
  type TasksTabKey,
} from '@/features/tasks/constants'
import { TasksFilterToolbar } from '@/features/tasks/components/tasks-filter-toolbar'
import { DailyTaskTable } from '@/features/tasks/components/daily-task-table'
import { PublishedTaskTable } from '@/features/tasks/components/published-task-table'
import { CherryPickTab } from '@/features/tasks/cherry-pick'
import type { WizardStepKey } from '@/features/tasks/cherry-pick/constants'
import { TasksPagination } from '@/features/tasks/components/tasks-pagination'
import { QuickViewDialog } from '@/features/tasks/components/quick-view-dialog'
import { PublishTaskDialog } from '@/features/tasks/components/publish-task-dialog'
import { TaskTypeDialog } from '@/features/tasks/components/task-type-dialog'
import { ReexecuteScopeDialog } from '@/features/tasks/components/reexecute-scope-dialog'
import { RenameTaskDialog, type RenameTaskTarget } from '@/features/tasks/components/rename-task-dialog'
import { TaskTagsDialog } from '@/features/tasks/components/task-tags-dialog'
import { fetchTagNames } from '@/infrastructure/api/tags-api'
import { DataExportDialog } from '@/features/tasks/components/data-export-dialog'
import { DataImportDialog } from '@/features/tasks/components/data-import-dialog'
import type { ReexecuteActionType } from '@/features/tasks/components/task-row-actions'

export interface WizardState {
  step: WizardStepKey
  taskIds?: number[]
}

/** URL 搜索态（与 routes/_authenticated/tasks/$tab.tsx validateSearch 对齐） */
interface TasksUrlSearch {
  page?: number
  pageSize?: number
  search?: string
  status?: string
  executionStatus?: string
  evaluationStatus?: string
  tag?: string | string[]
  tags?: string[]
  timeRange?: string
  startDate?: string
  endDate?: string
  ptStatus?: string
  favorite?: boolean
  trash?: boolean
  deviceIds?: string[]
  caseIds?: string[]
  wizard?: WizardStepKey
}

function normalizeTagList(raw: TasksUrlSearch): string[] | undefined {
  const list = Array.isArray(raw.tags)
    ? raw.tags
    : Array.isArray(raw.tag)
      ? raw.tag
      : typeof raw.tag === 'string' && raw.tag
        ? [raw.tag]
        : []
  const cleaned = list.map((t) => String(t).trim()).filter(Boolean)
  return cleaned.length > 0 ? Array.from(new Set(cleaned)) : undefined
}

function normalizeIdList(raw: string[] | undefined): string[] | undefined {
  if (!raw || raw.length === 0) return undefined
  const cleaned = raw.map((v) => String(v).trim()).filter(Boolean)
  return cleaned.length > 0 ? Array.from(new Set(cleaned)) : undefined
}

export function TasksPage({ tab }: { tab: TasksTabKey }) {
  const { hasPermission } = usePermissions()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const algorithmId = useAlgorithmStore((s) => s.algorithmId)
  const { options: algorithmOptions } = useAlgorithmOptions()

  const rawSearch = useSearch({ strict: false }) as TasksUrlSearch
  const rawSearchKey = JSON.stringify(rawSearch)
  /** 筛选/分页态统一存 URL search：进入任务详情再返回、刷新或浏览器回退均保留 */
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const filters = useMemo<TaskListFilters>(() => {
    const raw = JSON.parse(rawSearchKey || '{}') as TasksUrlSearch
    return {
      page: typeof raw.page === 'number' ? raw.page : 1,
      pageSize: typeof raw.pageSize === 'number' ? raw.pageSize : 10,
      search: raw.search || undefined,
      executionStatus: raw.executionStatus ?? raw.status ?? null,
      evaluationStatus: raw.evaluationStatus ?? null,
      tags: normalizeTagList(raw),
      timeRange: raw.timeRange ?? 'all',
      startDate: raw.startDate || undefined,
      endDate: raw.endDate || undefined,
      ptStatus: raw.ptStatus ?? null,
      favorite: raw.favorite ?? false,
      trash: raw.trash ?? false,
      deviceIds: normalizeIdList(raw.deviceIds),
      caseIds: normalizeIdList(raw.caseIds),
    }
  }, [rawSearchKey])

  const navigateSearch = useCallback(
    (patch: Record<string, unknown>, replace = true) => {
      void navigate({
        to: '/tasks/$tab',
        params: { tab },
        search: (prev) => {
          const next: Record<string, unknown> = {
            ...(prev as Record<string, unknown>),
            ...patch,
          }
          for (const key of [
            'search',
            'status',
            'executionStatus',
            'evaluationStatus',
            'tag',
            'tags',
            'timeRange',
            'startDate',
            'endDate',
            'ptStatus',
            'favorite',
            'trash',
            'deviceIds',
            'caseIds',
          ]) {
            const value = next[key]
            if (
              value === undefined ||
              value === null ||
              value === '' ||
              value === false ||
              (Array.isArray(value) && value.length === 0)
            ) {
              delete next[key]
            }
          }
          return next as never
        },
        replace,
      })
    },
    [navigate, tab]
  )

  const [quickViewTask, setQuickViewTask] = useState<TaskListItem | null>(null)
  const [typeDialogOpen, setTypeDialogOpen] = useState(false)
  const [publishTask, setPublishTask] = useState<TaskListItem | null>(null)
  const [wizard, setWizard] = useState<WizardState | null>(null)
  const [reexecuteState, setReexecuteState] = useState<{
    task: TaskListItem
    actionType: ReexecuteActionType
  } | null>(null)
  const [exportTasks, setExportTasks] = useState<TaskListItem[] | null>(null)
  const [importOpen, setImportOpen] = useState(false)
  /** 增量导出（链路 2，INT-1765）：单任务的「新评估 + 最新报告」子集导出 */
  const [incrementalExportTasks, setIncrementalExportTasks] =
    useState<TaskListItem[] | null>(null)
  /** 增量回导（链路 2，INT-1765）：把增量包合并到本侧原任务 */
  const [incrementalImportOpen, setIncrementalImportOpen] = useState(false)
  /** 重命名（INT-1290：行菜单「重命名」→ 名称编辑弹窗） */
  const [renameTask, setRenameTask] = useState<RenameTaskTarget | null>(null)
  /** 标签编辑/批量管理（单个任务 / 多选任务） */
  const [tagTasks, setTagTasks] = useState<TaskListItem[] | null>(null)
  /** 日常列表勾选任务 id 集（§3.8.1 工具栏「开始挑选」预选直达阶段 2 的数据源） */
  const [selectedTaskIds, setSelectedTaskIds] = useState<Set<number>>(new Set())

  // 页签切换清空勾选（筛选态由新页签 URL 无筛选自然清空）
  useEffect(() => {
    setSelectedTaskIds(new Set())
  }, [tab])

  /**
   * 跨页打开挑选向导（18 §5.5.5）：容器详情「开始挑选」与合并清单「去复核」跳
   * `/tasks/cherry-picks?wizard=pick|review`，本页消费后立即从 search 清掉，
   * 避免刷新 / 回退时又弹一次向导（replace 不新增历史记录）。
   */
  const wizardParam = rawSearch.wizard
  useEffect(() => {
    if (tab !== 'cherry-picks' || !wizardParam) return
    if (hasPermission('task:cherry_pick')) setWizard({ step: wizardParam })
    void navigate({
      to: '/tasks/$tab',
      params: { tab },
      search: (prev) => ({ ...prev, wizard: undefined }) as unknown as typeof prev,
      replace: true,
    })
  }, [tab, wizardParam, navigate, hasPermission])

  // 全局算法不在真实 /algorithm/options 内时视为无效——不继承、按「全部算法」查询
  // （对齐评估页 globalAlgorithmValid 口径；持久化陈旧算法值会让列表带着无效
  // algorithm_type 请求而筛空，见 INT-1033）
  const globalAlgorithmValid = Boolean(
    algorithmId && algorithmOptions.some((o) => o.value === algorithmId)
  )
  const algorithmType = globalAlgorithmValid ? algorithmId : null
  const listQuery = useTasksList(tab, {
    ...filters,
    algorithmType: filters.algorithmType ?? algorithmType,
  })
  // 「挑选合并」页签计数 = 两类合并容器总数（§2.3/§11-1；各页签常取，供角标）
  const cherryContainers = useCherryPickContainers({ algorithmType })
  const cherryTotal = cherryContainers.data?.total ?? 0
  // 「已发布」页签计数 = published 列表 total（各页签常取，供角标；无权限隐藏页签不取）。
  // 本页签直接复用列表 query 的 total（与列表条数同源，口径一致）；其他页签由独立 count
  // query 提供（per_page=1 取 total，staleTime 与列表 query 对齐）。
  const publishedCountQuery = useQuery({
    queryKey: ['tasks', 'count', 'published', algorithmType],
    queryFn: async () =>
      (await fetchPublishedTaskList({ perPage: 1, algorithmType })).total,
    enabled: hasPermission('published_task:read'),
    staleTime: 15_000,
  })
  const publishedTotal =
    tab === 'published'
      ? (listQuery.data?.total ?? publishedCountQuery.data ?? 0)
      : (publishedCountQuery.data ?? 0)

  const items = listQuery.data?.items ?? []
  const total = listQuery.data?.total ?? 0

  const isFiltered = useMemo(
    () =>
      Object.entries(filters).some(([key, value]) => {
        if (key === 'algorithmType' || key === 'page' || key === 'pageSize') return false
        if (Array.isArray(value)) return value.length > 0
        return value != null && value !== '' && value !== false && value !== 'all'
      }),
    [filters]
  )

  /** 标签 facet 数据源：全量标签名（GET /tags/names）+ 本页任务标签兜底 */
  const tagNamesQuery = useQuery({
    queryKey: ['tags', 'names', 'task-filter'],
    queryFn: () => fetchTagNames(),
    enabled: tab === 'daily' && hasPermission('tag:read'),
    staleTime: 30_000,
  })
  const tagOptions = useMemo(() => {
    if (tab !== 'daily') return []
    const set = new Set<string>(tagNamesQuery.data ?? [])
    ;(items as TaskListItem[]).forEach((t) => t.tags.forEach((tag) => set.add(tag)))
    return Array.from(set).sort()
  }, [items, tab, tagNamesQuery.data])

  const handleQuickView = (task: TaskListItem) => {
    setQuickViewTask(task)
  }

  /** 已勾选任务（增量导出要求恰好 1 个；按当前列表项还原名称/状态） */
  const selectedTasks = useMemo(
    () => (items as TaskListItem[]).filter((t) => selectedTaskIds.has(t.id)),
    [items, selectedTaskIds]
  )
  /** 增量导出入参单任务（0 或多个时给出禁用原因） */
  const incrementalExportTask =
    selectedTaskIds.size === 1 ? selectedTasks[0] : undefined
  const incrementalExportHint =
    selectedTaskIds.size === 0
      ? '请先在任务列表勾选 1 个任务，再导出增量'
      : selectedTaskIds.size > 1
        ? '增量导出只支持单个任务，请仅勾选 1 个'
        : incrementalExportTask
          ? '导出该任务的新评估与最新报告（合并回原任务，不产生副本）'
          : '所选任务不在当前列表页，请重新勾选'

  /**
   * 增量回导成功后刷新（INT-1765 跨组件同步点）：
   * 任务列表行（报告数 / 更新时间）、任务详情报告页签、报告列表页与统计卡片
   * 全部走 TanStack Query 前缀失效（['tasks'] / ['reports']），禁止只改本地 state。
   */
  const refreshAfterIncrementalImport = () => {
    void queryClient.invalidateQueries({ queryKey: ['tasks'] })
    void queryClient.invalidateQueries({ queryKey: ['reports'] })
    void queryClient.invalidateQueries({ queryKey: ['home'] })
  }

  /** 重命名（INT-1290：行菜单「重命名」→ 名称编辑弹窗，保存后列表/详情经 ['tasks'] 前缀刷新） */
  const handleRename = (task: TaskListItem) => {
    setRenameTask({ id: task.id, name: task.name })
  }

  const handlePublish = (task: TaskListItem) => {
    setPublishTask(task)
  }

  const handleBatchPublish = async (tasks: TaskListItem[]) => {
    // §5.3 批量发布（对齐旧 Vue batchPublish）：名称沿用源任务名，逐任务 POST /published-tasks，
    // 统计成功/失败聚合 toast；完成后失效 ['tasks'] 前缀刷新列表与已发布计数。
    // 单任务 §5.2 发布弹窗（带自定义字段）保留 handlePublish 入口不变。
    let successCount = 0
    const failedNames: string[] = []
    for (const task of tasks) {
      try {
        await publishTaskRequest({
          sourceTaskId: task.id,
          name: task.name || `任务${task.id}`,
          description: task.description ?? undefined,
        })
        successCount += 1
      } catch {
        failedNames.push(task.name || `#${task.id}`)
      }
    }
    if (successCount > 0) {
      toast.success(
        `批量发布完成：成功 ${successCount} 个${failedNames.length > 0 ? `，失败 ${failedNames.length} 个` : ''}`
      )
      await queryClient.invalidateQueries({ queryKey: ['tasks'] })
    } else {
      toast.error('批量发布失败，请确认任务状态是否可发布')
    }
  }

  /** 批量浮条「加入挑选」（§2.2 裁定②：原「合并任务」钮撤销，吸收为任务级挑选） */
  const handleJoinPick = (tasks: TaskListItem[]) => {
    setWizard({ step: 'pick', taskIds: tasks.map((t) => t.id) })
    void navigate({ to: '/tasks/$tab', params: { tab: 'cherry-picks' } })
  }

  /** 重新执行/重新评估 → §5.7 范围选择弹窗 */
  const handleReexecute = (task: TaskListItem, actionType: ReexecuteActionType) => {
    setReexecuteState({ task, actionType })
  }

  /** 批量浮条「导出数据」→ §5.12 导出弹窗 */
  const handleExport = (tasks: TaskListItem[]) => {
    setExportTasks(tasks)
  }

  /** 批量浮条「任务对比」（≥2，report:compare）：POST /reports/compare 生成对比报告后跳转报告页 */
  const handleCompare = async (tasks: TaskListItem[]) => {
    try {
      const taskNames = tasks.map((t) => t.name).join('_')
      const result = await compareReports({
        task_ids: tasks.map((t) => t.id),
        name: `任务对比报告_${taskNames}_${Date.now()}`,
      })
      toast.success('对比报告生成成功')
      void navigate({
        to: '/report/$reportId',
        params: { reportId: String(result.report_id) },
      })
    } catch (error) {
      const msg =
        error instanceof ApiError ? error.userMessage || error.message : '任务对比失败，请稍后重试'
      toast.error(msg)
    }
  }

  /** 日常 tab 工具栏「开始挑选」（18 §3.8.1 裁定①：打开向导落在阶段 1 选任务；
   *  日常列表已勾选任务时预选该批直达阶段 2） */
  const handleStartPick = () => {
    // 仅在日常页签渲染（daily 页签 items 为 TaskListItem）
    const dailyItems = items as TaskListItem[]
    const checkedTasks = dailyItems.filter((t) => selectedTaskIds.has(t.id))
    if (checkedTasks.length > 0) {
      handleJoinPick(checkedTasks)
    } else {
      setWizard({ step: 'pick' })
      void navigate({ to: '/tasks/$tab', params: { tab: 'cherry-picks' } })
    }
  }

  /** 筛选变化/查询：回到第 1 页（分页与筛选共用 URL query） */
  const handleFiltersChange = (next: TaskListFilters) => {
    navigateSearch({
      page: 1,
      pageSize: next.pageSize ?? filters.pageSize ?? 10,
      search: next.search?.trim() || undefined,
      status: undefined,
      tag: undefined,
      executionStatus: next.executionStatus ?? undefined,
      evaluationStatus: next.evaluationStatus ?? undefined,
      tags: next.tags?.length ? next.tags : undefined,
      timeRange:
        next.timeRange && next.timeRange !== 'all' ? next.timeRange : undefined,
      startDate:
        next.timeRange === 'custom' ? next.startDate || undefined : undefined,
      endDate: next.timeRange === 'custom' ? next.endDate || undefined : undefined,
      ptStatus: next.ptStatus && next.ptStatus !== 'all' ? next.ptStatus : undefined,
      favorite: next.favorite || undefined,
      trash: next.trash || undefined,
      deviceIds: next.deviceIds?.length ? next.deviceIds : undefined,
      caseIds: next.caseIds?.length ? next.caseIds : undefined,
    })
  }

  const handleResetFilters = () => {
    navigateSearch({
      page: 1,
      pageSize: filters.pageSize ?? 10,
      search: undefined,
      status: undefined,
      tag: undefined,
      executionStatus: undefined,
      evaluationStatus: undefined,
      tags: undefined,
      timeRange: undefined,
      startDate: undefined,
      endDate: undefined,
      ptStatus: undefined,
      favorite: undefined,
      trash: undefined,
      deviceIds: undefined,
      caseIds: undefined,
    })
  }

  const tabCount = (t: TasksTabKey) => {
    if (t === 'cherry-picks') return cherryTotal
    if (t === 'published') return publishedTotal
    return 0
  }

  return (
    <>
      <SectionPageLayout fixedContent>
      <SectionPageLayout.Breadcrumb>
        <nav aria-label='面包屑' className='text-sm'>
          <ol className='flex flex-wrap items-center gap-1.5'>
            <li>
              <Link to='/dashboard' className='text-muted-foreground hover:text-foreground transition-colors'>
                工作台
              </Link>
            </li>
            <li aria-hidden='true' className='text-muted-foreground/50'>/</li>
            <li aria-current='page' className='text-foreground font-medium'>
              任务管理
            </li>
          </ol>
        </nav>
      </SectionPageLayout.Breadcrumb>

      <SectionPageLayout.Title>任务管理</SectionPageLayout.Title>

      <SectionPageLayout.Actions>
        {hasPermission('task:create') && (
          <Button size='sm' className='h-7 gap-1.5' onClick={() => setTypeDialogOpen(true)}>
            <Plus aria-hidden='true' className='size-3.5' />
            创建新任务
          </Button>
        )}
        {hasPermission('task:import') && (
          <Button
            size='sm'
            variant='outline'
            className='h-7 gap-1.5'
            onClick={() => setImportOpen(true)}
          >
            <FileDown aria-hidden='true' className='size-3.5' />
            导入数据
          </Button>
        )}
        {hasPermission('task:import') && (
          <Button
            size='sm'
            variant='outline'
            className='h-7 gap-1.5'
            onClick={() => setIncrementalImportOpen(true)}
          >
            <FileUp aria-hidden='true' className='size-3.5' />
            导入增量
          </Button>
        )}
        {hasPermission('task:export') && (
          <Tooltip>
            {/* 触发器用 span 包住按钮：按钮 disabled 时自身不派发鼠标事件，
                包一层才能让「未勾选的原因」提示照常显示 */}
            <TooltipTrigger render={<span className='inline-flex' />}>
              <Button
                size='sm'
                variant='outline'
                className='h-7 gap-1.5'
                disabled={!incrementalExportTask}
                onClick={() =>
                  incrementalExportTask &&
                  setIncrementalExportTasks([incrementalExportTask])
                }
              >
                <FileDown aria-hidden='true' className='size-3.5' />
                导出增量
              </Button>
            </TooltipTrigger>
            <TooltipContent>{incrementalExportHint}</TooltipContent>
          </Tooltip>
        )}
        {hasPermission('task:read') && (
          <Button
            size='sm'
            variant='link'
            className='h-7 gap-1.5'
            render={<Link to='/dashboard' hash='task-charts' />}
          >
            <ChartLine aria-hidden='true' className='size-3.5' />
            查看任务统计图表
          </Button>
        )}
      </SectionPageLayout.Actions>

      <SectionPageLayout.Content>
        <div className='flex h-full min-h-0 flex-col gap-3'>
          <Tabs
            value={tab}
            onValueChange={(value) =>
              void navigate({ to: '/tasks/$tab', params: { tab: value }, search: {} })
            }
          >
            <TabsList variant='default' className='max-w-full flex-wrap justify-start'>
              {TASKS_TABS.filter((t) => {
                if (t.key === 'published') return hasPermission('published_task:read')
                return hasPermission('task:read')
              }).map((t) => (
                <TabsTrigger key={t.key} value={t.key} className='px-3'>
                  {t.label}
                  {t.key !== 'daily' && <span className='text-muted-foreground font-mono text-[11px] tabular-nums'>{tabCount(t.key) > 0 ? tabCount(t.key) : 0}</span>}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>

          {tab !== 'cherry-picks' && (
            <TasksFilterToolbar
              tab={tab}
              filters={filters}
              algorithmType={algorithmType}
              tagOptions={tagOptions}
              onChange={handleFiltersChange}
              onReset={handleResetFilters}
              onSearch={() => listQuery.refetch()}
              isFiltered={isFiltered}
              onStartPick={handleStartPick}
            />
          )}

          <div className='min-h-0 flex-1 overflow-auto'>
            {tab === 'published' ? (
              <PublishedTaskTable
                tasks={items as PublishedTaskItem[]}
                loading={listQuery.isLoading}
                error={listQuery.isError}
                onRetry={() => listQuery.refetch()}
              />
            ) : tab === 'cherry-picks' ? (
              <CherryPickTab
                wizard={wizard}
                algorithmType={algorithmType}
                onWizardOpen={(step, taskIds) => setWizard({ step, taskIds })}
                onWizardClose={() => setWizard(null)}
              />
            ) : (
              <DailyTaskTable
                tasks={items as TaskListItem[]}
                loading={listQuery.isLoading}
                error={listQuery.isError}
                onRetry={() => listQuery.refetch()}
                trash={filters.trash ?? false}
                onQuickView={handleQuickView}
                onPublish={handlePublish}
                onBatchPublish={handleBatchPublish}
                onJoinPick={handleJoinPick}
                onReexecute={handleReexecute}
                onRename={handleRename}
                onEditTags={(task) => setTagTasks([task])}
                onManageTags={(tasks) => setTagTasks(tasks)}
                onExport={handleExport}
                onCompare={handleCompare}
                selected={selectedTaskIds}
                onSelectionChange={setSelectedTaskIds}
                onCreate={() => setTypeDialogOpen(true)}
              />
            )}
          </div>
        </div>

        {tab !== 'cherry-picks' && (
          <TasksPagination
            total={total}
            page={filters.page ?? 1}
            pageSize={filters.pageSize ?? 10}
            onPageChange={(page) => navigateSearch({ page }, false)}
            onPageSizeChange={(pageSize) => navigateSearch({ pageSize, page: 1 }, false)}
          />
        )}
      </SectionPageLayout.Content>
    </SectionPageLayout>

    <QuickViewDialog
        task={quickViewTask}
        open={quickViewTask != null}
        onOpenChange={(open) => !open && setQuickViewTask(null)}
      />
      <TaskTypeDialog open={typeDialogOpen} onOpenChange={setTypeDialogOpen} />
      <PublishTaskDialog
        key={publishTask?.id ?? 'none'}
        open={publishTask != null}
        onOpenChange={(open) => !open && setPublishTask(null)}
        task={publishTask ?? undefined}
      />
      <ReexecuteScopeDialog
        open={reexecuteState != null}
        onOpenChange={(open) => !open && setReexecuteState(null)}
        taskId={reexecuteState?.task.id ?? 0}
        taskName={reexecuteState?.task.name ?? ''}
        actionType={reexecuteState?.actionType ?? 'retry'}
      />
      <RenameTaskDialog
        open={renameTask != null}
        onOpenChange={(open) => !open && setRenameTask(null)}
        task={renameTask}
      />
      <TaskTagsDialog
        open={tagTasks != null}
        onOpenChange={(open) => {
          if (!open) setTagTasks(null)
        }}
        tasks={tagTasks ?? []}
      />
      <DataExportDialog
        open={exportTasks != null}
        onOpenChange={(open) => !open && setExportTasks(null)}
        tasks={(exportTasks ?? []).map((t) => ({
          id: t.id,
          name: t.name,
          status: t.executionStatus,
        }))}
        onExported={() => void listQuery.refetch()}
      />
      <DataImportDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        onImported={() => void listQuery.refetch()}
      />
      {/* 链路 2 增量回导（INT-1765）：导出增量（单任务两段子集）/ 导入增量（合并回原任务） */}
      <DataExportDialog
        mode='incremental'
        open={incrementalExportTasks != null}
        onOpenChange={(open) => !open && setIncrementalExportTasks(null)}
        tasks={(incrementalExportTasks ?? []).map((t) => ({
          id: t.id,
          name: t.name,
          status: t.executionStatus,
        }))}
      />
      <DataImportDialog
        mode='incremental'
        open={incrementalImportOpen}
        onOpenChange={setIncrementalImportOpen}
        onImported={refreshAfterIncrementalImport}
      />
    </>
  )
}
