/**
 * 可搜索下拉选择（SearchableSelect）。
 *
 * 交互与 Select 对齐：触发钮 role=combobox、选项 role=option，收起态渲染选中项
 * label（不暴露类型码）；展开后顶部提供搜索输入框，按 label / searchText 过滤。
 * 用于算法、驱动关键字等可能较长的枚举选项。
 */
import { Check, ChevronsUpDown, Search } from 'lucide-react'
import { useMemo, useState, type ReactNode } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { cn } from '@/lib/utils'

export interface SearchableSelectItem {
  value: string
  label: string
  /** 搜索匹配扩展文本（不参与展示/无障碍名称） */
  searchText?: string
  /** 自定义选项内容（缺省展示 label） */
  render?: () => ReactNode
}

interface SearchableSelectProps {
  value: string
  items: SearchableSelectItem[]
  onValueChange: (value: string) => void
  id?: string
  placeholder?: string
  searchPlaceholder?: string
  emptyText?: string
  disabled?: boolean
  className?: string
  ariaLabel?: string
}

export function SearchableSelect({
  value,
  items,
  onValueChange,
  id,
  placeholder = '请选择',
  searchPlaceholder = '搜索…',
  emptyText = '暂无匹配项',
  disabled = false,
  className,
  ariaLabel,
}: SearchableSelectProps) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')

  const selected = useMemo(
    () => items.find((item) => item.value === value) ?? null,
    [items, value]
  )

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return items
    return items.filter((item) =>
      `${item.label} ${item.searchText ?? ''}`.toLowerCase().includes(q)
    )
  }, [items, query])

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
            id={id}
            type='button'
            variant='outline'
            role='combobox'
            aria-label={ariaLabel}
            aria-expanded={open}
            aria-haspopup='listbox'
            disabled={disabled}
            className={cn(
              'h-8 w-full justify-between gap-1.5 px-2.5 text-sm font-normal',
              !selected && 'text-muted-foreground',
              className
            )}
          />
        }
      >
        <span className='min-w-0 truncate text-start'>
          {selected ? selected.label : placeholder}
        </span>
        <ChevronsUpDown aria-hidden='true' className='size-3.5 shrink-0' />
      </PopoverTrigger>
      <PopoverContent align='start' className='w-(--anchor-width) min-w-56 p-0'>
        <div className='border-b p-2'>
          <div className='relative'>
            <Search
              aria-hidden='true'
              className='text-muted-foreground absolute start-2 top-1/2 size-3.5 -translate-y-1/2'
            />
            <Input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={searchPlaceholder}
              autoFocus
              className='h-8 ps-7'
            />
          </div>
        </div>
        <div role='listbox' className='max-h-64 overflow-auto p-1'>
          {filtered.length === 0 ? (
            <p className='text-muted-foreground px-3 py-6 text-center text-sm'>
              {emptyText}
            </p>
          ) : (
            filtered.map((item) => {
              const active = item.value === value
              return (
                <button
                  key={item.value || '__empty__'}
                  type='button'
                  role='option'
                  aria-selected={active}
                  className={cn(
                    'hover:bg-accent flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-start text-sm transition-colors',
                    active && 'bg-accent'
                  )}
                  onClick={() => {
                    onValueChange(item.value)
                    setOpen(false)
                    setQuery('')
                  }}
                >
                  {item.render ? (
                    item.render()
                  ) : (
                    <span className='min-w-0 flex-1 truncate'>{item.label}</span>
                  )}
                  {active && <Check aria-hidden='true' className='size-4 shrink-0' />}
                </button>
              )
            })
          )}
        </div>
      </PopoverContent>
    </Popover>
  )
}
