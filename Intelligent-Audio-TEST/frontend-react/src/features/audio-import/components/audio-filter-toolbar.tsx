/**
 * 音频列表筛选工具栏（§5.1 DataTableToolbar 形态）：
 * 搜索（debounce 500ms）+ 格式/音频类型/采样率/时长/可见性 facet chips + 标签 facet（多选
 * + OR/AND 模式 + 搜索 + 按分类分组）+ 全局算法联动 chip + 重置。对位 newAPI faceted-filter 单选语义。
 */
import { Check, ChevronDown, FilterX, Search } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover'
import { cn } from '@/lib/utils'
import {
  AUDIO_SEARCH_DEBOUNCE_MS,
  AUDIO_TYPE_OPTIONS,
  DURATION_OPTIONS,
  FORMAT_OPTIONS,
  SAMPLE_RATE_OPTIONS,
  TAG_MODE_OPTIONS,
  VISIBILITY_OPTIONS,
} from '@/features/audio-import/constants'
import type { TagCategoryGroup } from '@/domain/models/testTag'
import type { AudioListFilters, TagMode } from '@/features/audio-import/types'

export interface AudioFilterToolbarProps {
  filters: AudioListFilters
  tags: string[]
  /** 标签分类分组（GET /tags/by-category；无 tag:read 权限时为空，全部落「未分类」） */
  tagGroups: TagCategoryGroup[]
  onChange: (next: AudioListFilters) => void
  onReset: () => void
  isFiltered: boolean
}

/** 单选 facet chip（Popover + 选项列表 + 选中态；对位 testcases SingleFacet） */
function SingleFacet({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: string | null | undefined
  options: ReadonlyArray<{ value: string; label: string }>
  onChange: (value: string | null) => void
}) {
  const [open, setOpen] = useState(false)
  const current = options.find((o) => o.value === value)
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
              'hover:bg-accent flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-start text-sm transition-colors',
              option.value === value && 'bg-accent'
            )}
          >
            <span className='min-w-0 flex-1 truncate'>{option.label}</span>
            {option.value === value && (
              <Check aria-hidden='true' className='size-4 shrink-0' />
            )}
          </button>
        ))}
      </PopoverContent>
    </Popover>
  )
}

/** 标签 facet（§5.3.2：多选 + OR/AND 模式切换；Command 搜索 + 按分类分组，INT-487 口径） */
function TagFacet({
  value,
  tagMode,
  tags,
  tagGroups,
  onChange,
  onModeChange,
}: {
  value: string[]
  tagMode: TagMode
  tags: string[]
  tagGroups: TagCategoryGroup[]
  onChange: (value: string[]) => void
  onModeChange: (mode: TagMode) => void
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')

  /** 标签名 → 分类名（GET /tags/by-category；未命中即「未分类」） */
  const categoryByTag = useMemo(() => {
    const map = new Map<string, string>()
    for (const group of tagGroups) {
      if (!group.category) continue
      for (const tag of group.tags) map.set(tag.name, group.category.name)
    }
    return map
  }, [tagGroups])

  /** Command 搜索过滤 + 按分类分组（未分类兜底，组头排序同标签管理页） */
  const grouped = useMemo(() => {
    const keyword = query.trim().toLowerCase()
    const source = keyword
      ? tags.filter(
          (tag) =>
            tag.toLowerCase().includes(keyword) ||
            (categoryByTag.get(tag) ?? '').toLowerCase().includes(keyword)
        )
      : tags
    const map = new Map<string, string[]>()
    for (const tag of source) {
      const key = categoryByTag.get(tag) ?? '未分类'
      map.set(key, [...(map.get(key) ?? []), tag])
    }
    return [...map.entries()].sort(([a], [b]) =>
      a === '未分类' ? 1 : b === '未分类' ? -1 : a.localeCompare(b, 'zh-CN')
    )
  }, [tags, query, categoryByTag])

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (!next) setQuery('')
      }}
    >
      <PopoverTrigger
        render={
          <Button
            variant='outline'
            size='sm'
            className='h-8 gap-1.5 px-2.5 font-normal'
          />
        }
      >
        <span className='text-muted-foreground'>标签</span>
        {value.length > 0 ? (
          <Badge className='rounded-sm px-1 font-normal'>{value.length}</Badge>
        ) : (
          <span className='max-w-28 truncate font-medium'>全部</span>
        )}
        <ChevronDown
          aria-hidden='true'
          className={cn('size-3.5 transition-transform', open && 'rotate-180')}
        />
      </PopoverTrigger>
      <PopoverContent align='start' className='max-w-72 min-w-56 p-1.5'>
        <div className='border-border/60 mb-1 flex items-center gap-1 border-b pb-1.5'>
          {TAG_MODE_OPTIONS.map((option) => (
            <button
              key={option.value}
              type='button'
              onClick={() => onModeChange(option.value as TagMode)}
              className={cn(
                'hover:bg-accent rounded-md px-2 py-1 text-xs font-medium transition-colors',
                tagMode === option.value && 'bg-accent text-foreground'
              )}
            >
              {option.label}
            </button>
          ))}
        </div>
        {tags.length === 0 ? (
          <p className='text-muted-foreground px-3 py-4 text-center text-sm'>
            暂无标签
          </p>
        ) : (
          <>
            <div className='relative mb-1'>
              <Search
                aria-hidden='true'
                className='text-muted-foreground absolute start-2 top-1/2 size-3.5 -translate-y-1/2'
              />
              <Input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder='搜索标签...'
                aria-label='搜索标签'
                className='h-8 ps-7'
              />
            </div>
            <div className='flex max-h-60 flex-col gap-1 overflow-y-auto'>
              {grouped.length === 0 ? (
                <p className='text-muted-foreground px-3 py-4 text-center text-sm'>
                  没有找到匹配的标签
                </p>
              ) : (
                grouped.map(([categoryName, items]) => (
                  <div key={categoryName}>
                    <p className='text-muted-foreground px-2 pt-1 pb-0.5 text-xs font-medium'>
                      {categoryName}
                    </p>
                    {items.map((tag) => {
                      const checked = value.includes(tag)
                      return (
                        <label
                          key={tag}
                          className='hover:bg-accent flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-sm transition-colors'
                        >
                          <Checkbox
                            checked={checked}
                            onCheckedChange={() =>
                              onChange(
                                checked
                                  ? value.filter((v) => v !== tag)
                                  : [...value, tag]
                              )
                            }
                          />
                          <span className='min-w-0 flex-1 truncate'>{tag}</span>
                        </label>
                      )
                    })}
                  </div>
                ))
              )}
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

export function AudioFilterToolbar(props: AudioFilterToolbarProps) {
  const searchRef = useRef<HTMLInputElement>(null)
  const [searchInput, setSearchInput] = useState(props.filters.search)
  const debounceTimer = useRef<number | null>(null)

  // 外部重置（onReset 清空 filters.search）时同步输入框
  useEffect(() => {
    setSearchInput(props.filters.search)
  }, [props.filters.search])

  const update = useCallback(
    (patch: Partial<AudioListFilters>) =>
      props.onChange({ ...props.filters, ...patch }),
    [props.filters, props.onChange]
  )

  const handleSearchChange = (value: string) => {
    setSearchInput(value)
    if (debounceTimer.current) window.clearTimeout(debounceTimer.current)
    debounceTimer.current = window.setTimeout(() => {
      update({ search: value.trim() })
    }, AUDIO_SEARCH_DEBOUNCE_MS)
  }

  return (
    <div className='bg-card/50 rounded-lg border p-2.5 sm:p-3'>
      <div className='flex flex-wrap items-center gap-2'>
        <div className='relative'>
          <Search
            aria-hidden='true'
            className='text-muted-foreground absolute start-2 top-1/2 size-3.5 -translate-y-1/2'
          />
          <Input
            ref={searchRef}
            value={searchInput}
            onChange={(e) => handleSearchChange(e.target.value)}
            placeholder='搜索文件名或标注'
            className='h-8 w-full sm:w-[200px] lg:w-[240px] ps-7'
            aria-label='搜索音频'
          />
        </div>

        <SingleFacet
          label='格式'
          value={props.filters.format}
          options={FORMAT_OPTIONS}
          onChange={(v) => update({ format: v })}
        />
        <SingleFacet
          label='音频类型'
          value={props.filters.audioType}
          options={AUDIO_TYPE_OPTIONS}
          onChange={(v) => update({ audioType: v as AudioListFilters['audioType'] })}
        />
        <SingleFacet
          label='采样率'
          value={props.filters.sampleRate}
          options={SAMPLE_RATE_OPTIONS}
          onChange={(v) => update({ sampleRate: v })}
        />
        <SingleFacet
          label='音频时长'
          value={props.filters.duration}
          options={DURATION_OPTIONS}
          onChange={(v) =>
            update({ duration: v as AudioListFilters['duration'] })
          }
        />
        {/* INT-2197：可见性筛选（shared/private 服务端参数下发，非前端过滤） */}
        <SingleFacet
          label='可见性'
          value={props.filters.visibility}
          options={VISIBILITY_OPTIONS}
          onChange={(v) =>
            update({ visibility: v as AudioListFilters['visibility'] })
          }
        />
        <TagFacet
          value={props.filters.tags}
          tagMode={props.filters.tagMode}
          tags={props.tags}
          tagGroups={props.tagGroups}
          onChange={(tagNames) => update({ tags: tagNames })}
          onModeChange={(mode) => update({ tagMode: mode })}
        />

        {props.isFiltered && (
          <Button
            variant='ghost'
            size='sm'
            className='h-8 gap-1 px-2.5'
            onClick={props.onReset}
          >
            <FilterX aria-hidden='true' className='size-3.5' />
            重置
          </Button>
        )}
      </div>
    </div>
  )
}
