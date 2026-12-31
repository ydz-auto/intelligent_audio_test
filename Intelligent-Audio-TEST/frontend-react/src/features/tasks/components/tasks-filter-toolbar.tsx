/**
 * 任务筛选工具栏（09_任务域.md §3.5，LogsFilterToolbar 形态：
 * `bg-card/50 rounded-lg border p-2.5 sm:p-3` 容器；三行结构——
 * 筛选行（flex-wrap 换行，各筛选器不压缩）→ stats 徽章行 + 动作行 → 高级筛选展开区）。
 * 表单模式：点「查询」才提交（onSearch 显式查询，对齐 usage-logs 行为）。
 * 页签裁剪：评估状态仅日常；发布状态仅已发布；合并状态仅合并。
 * 任务类型 facet 已移除（INT-1241，负责人 2026-10-22：前端不再区分 API测试/端到端测试）。
 */
import { useQuery } from '@tanstack/react-query'
import {
  CalendarDays,
  Check,
  ChevronDown,
  FilterX,
  ListChecks,
  Search,
  ShoppingCart,
  SlidersHorizontal,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { toast } from 'sonner'

import { fetchTestDevices } from '@/infrastructure/api/devicesApi'
import { filterTestDevicesByAlgorithm } from '@/features/devices/lib/device-algorithm-filter'
import { TaskCaseFilterDialog } from '@/features/tasks/components/task-case-filter-dialog'

import { usePermissions } from '@/application/hooks/use-permissions'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { cn } from '@/lib/utils'
import type { TaskListFilters } from '@/application/tasks/use-tasks-list'
import {
  EVALUATION_STATUS_OPTIONS,
  EXECUTION_STATUS_OPTIONS,
  PUBLISHED_STATUS_OPTIONS,
  TASK_TAG_OPTIONS,
  TIME_RANGE_OPTIONS,
  type TasksTabKey,
} from '@/features/tasks/constants'
import { FavoriteTrashToggle } from '@/features/tasks/components/favorite-trash-toggle'
import { TasksStatsRow } from '@/features/tasks/components/tasks-stats-row'

/** 高级筛选区实际项数：当前仅「自定义时间范围（开始/结束日期）」1 项 */
const ADVANCED_FILTER_ITEM_COUNT = 1

export interface TasksFilterToolbarProps {
  tab: TasksTabKey
  filters: TaskListFilters
  /** 当前全局算法（设备/用例候选按算法收敛；为空=全部算法） */
  algorithmType?: string | null
  /** 标签 facet 选项（真实数据源：已加载任务标签去重集合；缺省回退静态选项） */
  tagOptions?: string[]
  onChange: (next: TaskListFilters) => void
  onReset: () => void
  onSearch: () => void
  isFiltered: boolean
  /** 日常页签「开始挑选」入口（18 §3.8.1：筛选工具栏右端 primary，task:cherry_pick 权限） */
  onStartPick?: () => void
}

/** 单选 facet chip（Popover + 选项列表 + 选中态） */
function SingleFacet({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: string | null | undefined
  options: Array<{ value: string; label: string }>
  onChange: (value: string | null) => void
}) {
  const current = options.find((o) => o.value === value)
  const [open, setOpen] = useState(false)
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button
            variant='outline'
            size='sm'
            className='h-8 gap-1.5 px-2.5 font-normal'
          />
        }
      >
        <span className='text-muted-foreground'>{label}</span>
        <span className='max-w-28 truncate font-medium'>
          {current?.label ?? '全部'}
        </span>
        <ChevronDown
          aria-hidden='true'
          className={cn('size-3.5 transition-transform', open && 'rotate-180')}
        />
      </PopoverTrigger>
      <PopoverContent align='start' className='min-w-48 p-1.5'>
        {options.map((option) => (
          <button
            key={option.value}
            type='button'
            onClick={() => {
              onChange(option.value === value ? null : option.value)
              setOpen(false)
            }}
            className={cn(
              'hover:bg-accent flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-start text-sm transition-colors',
              option.value === value && 'bg-accent'
            )}
          >
            {option.label}
            {option.value === value && (
              <Check aria-hidden='true' className='size-4 shrink-0' />
            )}
          </button>
        ))}
      </PopoverContent>
    </Popover>
  )
}

/** 多选 facet chip（标签/被测设备；Popover + Checkbox + 计数） */
function MultiFacet({
  label,
  value,
  options,
  onChange,
  emptyText = '暂无选项',
}: {
  label: string
  value: string[]
  options: Array<{ value: string; label: string }>
  onChange: (value: string[]) => void
  emptyText?: string
}) {
  const [open, setOpen] = useState(false)
  const activeCount = value.length
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button
            variant='outline'
            size='sm'
            className='h-8 gap-1.5 px-2.5 font-normal'
          />
        }
      >
        <span className='text-muted-foreground'>{label}</span>
        {activeCount > 0 ? (
          <Badge className='rounded-sm px-1 font-normal'>{activeCount}</Badge>
        ) : (
          <span className='max-w-28 truncate font-medium'>全部</span>
        )}
        <ChevronDown
          aria-hidden='true'
          className={cn('size-3.5 transition-transform', open && 'rotate-180')}
        />
      </PopoverTrigger>
      <PopoverContent align='start' className='max-w-72 min-w-52 p-1.5'>
        {options.length === 0 ? (
          <p className='text-muted-foreground px-3 py-4 text-center text-sm'>
            {emptyText}
          </p>
        ) : (
          <>
            <div className='border-border/60 mb-1 flex max-h-56 flex-col gap-0.5 overflow-y-auto'>
              {options.map((option) => {
                const checked = value.includes(option.value)
                return (
                  <label
                    key={option.value}
                    className='hover:bg-accent flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm transition-colors'
                  >
                    <Checkbox
                      checked={checked}
                      onCheckedChange={() =>
                        onChange(
                          checked
                            ? value.filter((v) => v !== option.value)
                            : [...value, option.value]
                        )
                      }
                    />
                    <span className='min-w-0 flex-1 truncate'>{option.label}</span>
                  </label>
                )
              })}
            </div>
            <div className='border-t pt-1'>
              <button
                type='button'
                className='text-muted-foreground hover:text-foreground text-xs font-medium transition-colors'
                onClick={() => onChange([])}
              >
                清空选择
              </button>
            </div>
          </>
        )}
      </PopoverContent>
    </Popover>
  )
}

/** 简易 Select 封装（h-8，timeRange 用） */
function SelectFilter({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: string
  options: Array<{ value: string; label: string }>
  onChange: (value: string) => void
}) {
  return (
    <Select value={value} onValueChange={(next) => onChange(next ?? '')}>
      <SelectTrigger size='sm' className='h-8 shrink-0 gap-1.5 px-2.5' aria-label={label}>
        <SelectValue>{options.find((o) => o.value === value)?.label ?? label}</SelectValue>
      </SelectTrigger>
      <SelectContent align='start'>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

export function TasksFilterToolbar({
  tab,
  filters,
  algorithmType,
  tagOptions,
  onChange,
  onReset,
  onSearch,
  isFiltered,
  onStartPick,
}: TasksFilterToolbarProps) {
  const { hasPermission } = usePermissions()
  const [advancedOpen, setAdvancedOpen] = useState(false)
  const [caseDialogOpen, setCaseDialogOpen] = useState(false)
  const searchRef = useRef<HTMLInputElement>(null)
  /** 高级区是否因选择「自定义」时间范围被自动展开（离开自定义时据此自动收起） */
  const autoOpenedForCustomRef = useRef(false)
  const [searchInput, setSearchInput] = useState(filters.search ?? '')
  const filtersRef = useRef(filters)
  filtersRef.current = filters
  const debounceTimer = useRef<number | null>(null)

  // 外部筛选态变化（重置/URL 回退/刷新）时同步搜索框文案，并取消在途输入防抖
  useEffect(() => {
    if (debounceTimer.current) {
      window.clearTimeout(debounceTimer.current)
      debounceTimer.current = null
    }
    setSearchInput(filters.search ?? '')
  }, [filters.search])

  const update = useCallback(
    (patch: Partial<TaskListFilters>) =>
      onChange({ ...filtersRef.current, ...patch }),
    [onChange]
  )

  /** 搜索 debounce 500ms（users 表同款） */
  const handleSearchChange = (value: string) => {
    setSearchInput(value)
    if (debounceTimer.current) window.clearTimeout(debounceTimer.current)
    debounceTimer.current = window.setTimeout(() => {
      update({ search: value.trim() })
    }, 500)
  }

  const isDaily = tab === 'daily'
  const isPublished = tab === 'published'
  const canReadDevices = isDaily && hasPermission('device:read')
  const canReadCases = isDaily && hasPermission('testcase:read')

  const devicesQuery = useQuery({
    queryKey: ['devices', 'options'],
    queryFn: () => fetchTestDevices(),
    enabled: canReadDevices,
    staleTime: 60_000,
  })
  const deviceOptions = useMemo(
    () =>
      filterTestDevicesByAlgorithm(devicesQuery.data ?? [], algorithmType ?? '').map((d) => ({
        value: String(d.id),
        label: d.name || d.serialNumber || `设备#${d.id}`,
      })),
    [devicesQuery.data, algorithmType]
  )
  const tagFacetOptions = useMemo(
    () => (tagOptions ?? TASK_TAG_OPTIONS).map((tag) => ({ value: tag, label: tag })),
    [tagOptions]
  )

  const isCustom = filters.timeRange === 'custom'
  const customRangeInvalid =
    isCustom &&
    Boolean(filters.startDate && filters.endDate) &&
    (filters.startDate ?? '') > (filters.endDate ?? '')
  const selectedCaseCount = filters.caseIds?.length ?? 0

  // 选「自定义」时间范围时自动展开高级区，让开始/结束日期立即可见（含 URL/外部状态带入 custom）；
  // 仅 isCustom 变化时触发，用户手动收起后不会被强制重开；离开自定义且为自动展开时自动收起。
  useEffect(() => {
    if (isCustom) {
      autoOpenedForCustomRef.current = true
      setAdvancedOpen(true)
    } else if (autoOpenedForCustomRef.current) {
      autoOpenedForCustomRef.current = false
      setAdvancedOpen(false)
    }
  }, [isCustom])

  return (
    <div className='bg-card/50 rounded-lg border p-2.5 sm:p-3'>
      {/* 筛选行：flex-wrap 换行（各筛选器保持单行不压缩，间距一致、行内居中对齐） */}
      <div className='flex flex-wrap items-center gap-2'>
        <div className='relative w-full sm:w-[240px] sm:shrink-0 lg:w-[260px]'>
          <Search
            aria-hidden='true'
            className='text-muted-foreground absolute start-2 top-1/2 size-3.5 -translate-y-1/2'
          />
          <Input
            ref={searchRef}
            value={searchInput}
            onChange={(e) => handleSearchChange(e.target.value)}
            placeholder='搜索任务名称、描述或标签'
            className='h-8 w-full ps-7'
            aria-label='搜索任务'
          />
        </div>
        {isDaily && (
          <SingleFacet
            label='执行状态'
            value={filters.executionStatus}
            options={EXECUTION_STATUS_OPTIONS}
            onChange={(v) => update({ executionStatus: v })}
          />
        )}
        {isDaily && (
          <SingleFacet
            label='评估状态'
            value={filters.evaluationStatus}
            options={EVALUATION_STATUS_OPTIONS}
            onChange={(v) => update({ evaluationStatus: v })}
          />
        )}
        {isDaily && (
          <MultiFacet
            label='标签'
            value={filters.tags ?? []}
            options={tagFacetOptions}
            emptyText='暂无标签'
            onChange={(tags) => update({ tags })}
          />
        )}
        {isDaily && canReadDevices && (
          <MultiFacet
            label='被测设备'
            value={filters.deviceIds ?? []}
            options={deviceOptions}
            emptyText={devicesQuery.isLoading ? '加载中...' : '暂无设备'}
            onChange={(deviceIds) => update({ deviceIds })}
          />
        )}
        {isDaily && canReadCases && (
          <Button
            variant='outline'
            size='sm'
            className='h-8 gap-1.5 px-2.5 font-normal'
            aria-label='按被测用例筛选'
            title={
              selectedCaseCount > 0
                ? `已选用例：${(filters.caseIds ?? []).join('、')}`
                : '选择被测用例筛选任务'
            }
            onClick={() => setCaseDialogOpen(true)}
          >
            <ListChecks aria-hidden='true' className='size-3.5' />
            <span className='text-muted-foreground'>被测用例</span>
            {selectedCaseCount > 0 ? (
              <Badge className='rounded-sm px-1 font-normal'>{selectedCaseCount}</Badge>
            ) : (
              <span className='max-w-28 truncate font-medium'>全部</span>
            )}
          </Button>
        )}
        <SelectFilter
          label='时间范围'
          value={filters.timeRange ?? 'all'}
          options={TIME_RANGE_OPTIONS}
          onChange={(timeRange) =>
            update({
              timeRange,
              startDate: timeRange === 'custom' ? filters.startDate : undefined,
              endDate: timeRange === 'custom' ? filters.endDate : undefined,
            })
          }
        />
        {isPublished && (
          <SingleFacet
            label='发布状态'
            value={filters.ptStatus}
            options={PUBLISHED_STATUS_OPTIONS}
            onChange={(v) => update({ ptStatus: v })}
          />
        )}
        {isDaily && hasPermission('task:read') && (
          <FavoriteTrashToggle
            value={{ favorite: filters.favorite ?? false, trash: filters.trash ?? false }}
            onChange={(v) => update({ favorite: v.favorite, trash: v.trash })}
          />
        )}
      </div>

      {/* stats 徽章行（日常页签） + 动作行 */}
      <div className='mt-2.5 flex flex-wrap items-center justify-between gap-2'>
        {isDaily ? <TasksStatsRow /> : <div />}
        <div className='flex flex-wrap items-center gap-1.5'>
          <Button
            variant='ghost'
            size='sm'
            aria-expanded={advancedOpen}
            className='text-primary h-8 gap-1 px-2.5'
            onClick={() => {
              // 手动切换后由用户接管展开态，不再随离开自定义自动收起
              autoOpenedForCustomRef.current = false
              setAdvancedOpen((v) => !v)
            }}
          >
            <SlidersHorizontal aria-hidden='true' className='size-3.5' />
            {advancedOpen ? '收起' : '展开'}
            <span className='text-primary bg-primary/10 inline-flex size-5 items-center justify-center rounded-full text-[11px] font-semibold tabular-nums'>
              {ADVANCED_FILTER_ITEM_COUNT}
            </span>
            <ChevronDown
              aria-hidden='true'
              className={cn('size-3.5 transition-transform', advancedOpen && 'rotate-180')}
            />
          </Button>
          {isFiltered && (
            <Button
              variant='ghost'
              size='sm'
              className='h-8 gap-1 px-2.5'
              onClick={() => {
                if (debounceTimer.current) {
                  window.clearTimeout(debounceTimer.current)
                  debounceTimer.current = null
                }
                setSearchInput('')
                onReset()
              }}
            >
              <FilterX aria-hidden='true' className='size-3.5' />
              重置
            </Button>
          )}
          <Button
            size='sm'
            className='h-8 gap-1.5 px-2.5'
            disabled={customRangeInvalid}
            onClick={() => {
              onSearch()
              toast.success('筛选已应用')
            }}
          >
            <Search aria-hidden='true' className='size-3.5' />
            查询
          </Button>
          {/* 日常页签「开始挑选」入口（18 §3.8.1：动作行右端，primary + ShoppingCart；task:cherry_pick 权限过滤） */}
          {isDaily && hasPermission('task:cherry_pick') && (
            <Button
              size='sm'
              className='h-8 gap-1.5 px-2.5'
              onClick={onStartPick}
              title='从任务层级开始挑选执行结果'
            >
              <ShoppingCart aria-hidden='true' className='size-3.5' />
              开始挑选
            </Button>
          )}
        </div>
      </div>

      {/* 高级筛选展开区（自定义日期；算法参数关键字筛选已删——INT-440/486 矩阵口径：业务页零页内算法筛选） */}
      {advancedOpen && (
        <div className='border-border/60 mt-2.5 grid gap-2 rounded-lg border p-2.5 sm:grid-cols-[repeat(auto-fit,minmax(10rem,1fr))]'>
          {isCustom ? (
            <>
              <Input
                type='date'
                value={filters.startDate ?? ''}
                onChange={(e) =>
                  update({ startDate: e.target.value || undefined })
                }
                aria-label='开始日期'
                className='h-8 w-full'
              />
              <span className='text-muted-foreground flex h-8 items-center'>至</span>
              <Input
                type='date'
                value={filters.endDate ?? ''}
                onChange={(e) =>
                  update({ endDate: e.target.value || undefined })
                }
                aria-label='结束日期'
                className='h-8 w-full'
              />
              {customRangeInvalid && (
                <p className='text-destructive col-span-full text-xs'>
                  开始日期不能晚于结束日期
                </p>
              )}
            </>
          ) : (
            <div className='text-muted-foreground flex h-8 items-center gap-2 text-xs'>
              <CalendarDays aria-hidden='true' className='size-3.5' />
              选择「自定义」时间范围后，此处显示开始/结束日期
            </div>
          )}
        </div>
      )}

      {isDaily && canReadCases && (
        <TaskCaseFilterDialog
          open={caseDialogOpen}
          onOpenChange={setCaseDialogOpen}
          algorithmType={algorithmType}
          value={filters.caseIds ?? []}
          onChange={(caseIds) => update({ caseIds })}
        />
      )}
    </div>
  )
}
