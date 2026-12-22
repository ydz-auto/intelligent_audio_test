/**
 * 报告中心高级搜索（15_报告域.md §2 + 报告管理功能设计文档.md:173-193 实测；INT-381 返修）。
 * SearchBar 展开「高级搜索」折叠区：设备类型 × 创建者 × 时间范围多条件表单；
 * 工具栏排序下拉兜底。状态由 URL search（deviceType/creator）承载，页面以 navigate 回写。
 * INT-1297：移除「任务类型」筛选条件（负责人 2026-10-22：前端不再区分 API测试/E2E测试）。
 */
import { ChevronDown } from 'lucide-react'
import { useState } from 'react'

import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import type { ReportTimeRange } from '@/domain/models/report'
import { REPORT_DEVICE_TYPE_META } from '@/domain/models/report'
import { cn } from '@/lib/utils'

import { TIME_RANGE_OPTIONS } from '@/features/reports/constants'

/** 设备类型选项从领域层唯一事实源派生（报告域四值 smart_speaker/car_voice/headphone/mixed） */
const DEVICE_TYPE_OPTIONS = Object.entries(REPORT_DEVICE_TYPE_META).map(
  ([value, label]) => ({ value, label })
)

const CREATOR_OPTIONS = [
  { value: 'demo_admin', label: 'demo_admin' },
  { value: 'algo_engineer', label: 'algo_engineer' },
]

interface ReportAdvancedSearchProps {
  deviceType?: string
  creator?: string
  /** 高级搜索时间范围（§2 :117：设备类型 × 创建者 × 时间范围多条件表单） */
  timeRange?: ReportTimeRange | 'all'
  onTimeRangeChange: (value: ReportTimeRange | 'all') => void
  onChange: (patch: { deviceType?: string; creator?: string }) => void
  onReset: () => void
}

export function ReportAdvancedSearch({
  deviceType,
  creator,
  timeRange,
  onTimeRangeChange,
  onChange,
  onReset,
}: ReportAdvancedSearchProps) {
  const [open, setOpen] = useState(false)
  const hasActive = Boolean(deviceType || creator || (timeRange && timeRange !== 'all'))

  return (
    // INT-2368：去掉与父级 gap 重复的 mt-2（页内已按 gap-3 排列），给列表空态让出首屏高度
    <div>
      <button
        type='button'
        className={cn(
          'text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-xs font-medium transition-colors',
          hasActive && 'text-primary'
        )}
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        高级搜索
        <ChevronDown
          aria-hidden='true'
          className={cn('size-3.5 transition-transform', open && 'rotate-180')}
        />
        {hasActive && (
          <span className='bg-primary text-primary-foreground ms-1 rounded-full px-1.5 text-[10px] tabular-nums'>
            {[deviceType, creator, timeRange && timeRange !== 'all' ? timeRange : undefined].filter(Boolean).length}
          </span>
        )}
      </button>

      {open && (
        <div className='bg-muted/40 mt-2 flex flex-wrap items-end gap-3 rounded-xl border p-3'>
          <div className='flex flex-col gap-1.5'>
            <label htmlFor='adv-device-type' className='text-muted-foreground text-xs font-medium'>
              设备类型
            </label>
            <Select
              value={deviceType ?? 'all'}
              onValueChange={(v) => onChange({ deviceType: v === 'all' ? undefined : v ?? undefined })}
            >
              <SelectTrigger id='adv-device-type' className='h-9 w-40'>
                {/* INT-2447：Base UI Select 无 items/子节点时直接回显 value（英文 all/smart_speaker），
                    按 Hero / pick-filter-bar 同款写法用选项表解析中文 label。 */}
                <SelectValue placeholder='全部'>
                  {DEVICE_TYPE_OPTIONS.find((option) => option.value === deviceType)?.label ?? '全部'}
                </SelectValue>
              </SelectTrigger>
              <SelectContent align='start'>
                <SelectItem value='all'>全部</SelectItem>
                {DEVICE_TYPE_OPTIONS.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {option.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className='flex flex-col gap-1.5'>
            <label htmlFor='adv-creator' className='text-muted-foreground text-xs font-medium'>
              创建者
            </label>
            <Select
              value={creator ?? 'all'}
              onValueChange={(v) => onChange({ creator: v === 'all' ? undefined : v ?? undefined })}
            >
              <SelectTrigger id='adv-creator' className='h-9 w-40'>
                <SelectValue placeholder='全部'>
                  {CREATOR_OPTIONS.find((option) => option.value === creator)?.label ?? '全部'}
                </SelectValue>
              </SelectTrigger>
              <SelectContent align='start'>
                <SelectItem value='all'>全部</SelectItem>
                {CREATOR_OPTIONS.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {option.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className='flex flex-col gap-1.5'>
            <label htmlFor='adv-time-range' className='text-muted-foreground text-xs font-medium'>
              时间范围
            </label>
            <Select
              value={timeRange ?? 'all'}
              onValueChange={(v) => onTimeRangeChange(v as ReportTimeRange | 'all')}
            >
              <SelectTrigger id='adv-time-range' className='h-9 w-36'>
                <SelectValue placeholder='全部时间'>
                  {TIME_RANGE_OPTIONS.find((option) => option.value === (timeRange ?? 'all'))?.label ??
                    '全部时间'}
                </SelectValue>
              </SelectTrigger>
              <SelectContent align='start'>
                {TIME_RANGE_OPTIONS.map((option) => (
                  <SelectItem key={option.value} value={option.value}>
                    {option.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <Button variant='outline' size='sm' className='h-9' onClick={onReset}>
            重置高级搜索
          </Button>
        </div>
      )}
    </div>
  )
}
