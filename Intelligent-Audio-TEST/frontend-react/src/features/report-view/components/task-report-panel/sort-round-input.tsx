/**
 * 轮次排序输入（按评估维度排序的轮次选择）。
 * 支持直接手填（「第 4 轮」/「4」/「round:4」/「最后一轮」/「整体」），
 * 但必须是报告数据中实际存在的有效轮次，否则内联报错且不应用。
 */
import { ChevronDown } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'

import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'

/** 轮次哨兵值：每个用例取自己的最后一轮 */
export const SORT_ROUND_LAST = 'last'

export interface SortRoundOption {
  value: string
  label: string
}

/** 内部值（round:N / last / overall）→ 展示文案 */
export function formatSortRound(value?: string): string {
  if (!value) return ''
  if (value === SORT_ROUND_LAST) return '最后一轮'
  if (value === 'overall') return '整体'
  const m = value.match(/^round:(\d+)$/i)
  if (m) return `第 ${Number(m[1])} 轮`
  return value
}

/** 用户输入 → 内部值（无效输入返回 null） */
export function parseSortRoundInput(text: string): string | null {
  const t = text.trim().toLowerCase().replace(/\s+/g, '')
  if (!t) return null
  if (t === '整体' || t === 'overall') return 'overall'
  if (t === '最后一轮' || t === 'last') return SORT_ROUND_LAST
  const m = t.match(/^round:(\d+)$/) ?? t.match(/^第?(\d+)轮?$/)
  if (!m) return null
  const n = Number(m[1])
  return n >= 1 ? `round:${n}` : null
}

export function SortRoundInput({
  value,
  options,
  onChange,
}: {
  /** 当前生效的内部值（round:N / last / overall） */
  value: string
  /** 可选有效轮次（含 label） */
  options: SortRoundOption[]
  onChange: (value: string) => void
}) {
  const [draft, setDraft] = useState(formatSortRound(value))
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const wrapRef = useRef<HTMLDivElement>(null)
  const validValues = useMemo(() => new Set(options.map((o) => o.value)), [options])

  useEffect(() => {
    setDraft(formatSortRound(value))
    setError(null)
  }, [value])

  useEffect(() => {
    if (!open) return
    const handleOutside = (event: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', handleOutside)
    return () => document.removeEventListener('mousedown', handleOutside)
  }, [open])

  const commit = (text: string): boolean => {
    if (!text.trim()) {
      setDraft(formatSortRound(value))
      setError(null)
      return false
    }
    const parsed = parseSortRoundInput(text)
    if (parsed && validValues.has(parsed)) {
      setDraft(formatSortRound(parsed))
      setError(null)
      onChange(parsed)
      return true
    }
    setError(`轮次无效，可选：${options.map((o) => o.label).join('、')}`)
    return false
  }

  return (
    <div ref={wrapRef} className='relative'>
      <Input
        role='combobox'
        aria-label='轮次'
        aria-expanded={open}
        aria-invalid={Boolean(error)}
        aria-autocomplete='list'
        value={draft}
        placeholder='如 第4轮 / 最后一轮 / 整体'
        className='h-8 w-full min-w-0 pr-7 text-xs'
        onFocus={() => setOpen(true)}
        onChange={(e) => {
          const text = e.target.value
          setDraft(text)
          setError(null)
          setOpen(true)
          // 可解析为有效轮次时即时生效；未输完整时不报错，失焦/回车时校验
          const parsed = parseSortRoundInput(text)
          if (parsed && validValues.has(parsed)) onChange(parsed)
        }}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault()
            if (commit(draft)) setOpen(false)
          } else if (e.key === 'Escape') {
            setOpen(false)
            setDraft(formatSortRound(value))
            setError(null)
          }
        }}
        onBlur={() => {
          if (draft !== formatSortRound(value)) commit(draft)
          setOpen(false)
        }}
      />
      <button
        type='button'
        tabIndex={-1}
        aria-hidden='true'
        className='text-muted-foreground absolute end-1.5 top-1/2 -translate-y-1/2'
        onMouseDown={(e) => e.preventDefault()}
        onClick={() => setOpen((prev) => !prev)}
      >
        <ChevronDown className='size-3.5' />
      </button>
      {open && options.length > 0 && (
        <div
          role='listbox'
          aria-label='轮次选项'
          className='bg-popover text-popover-foreground absolute start-0 top-full z-50 mt-1 max-h-56 w-full min-w-36 overflow-y-auto rounded-lg border p-1 shadow-md'
        >
          {options.map((option) => (
            <button
              key={option.value}
              type='button'
              role='option'
              aria-selected={option.value === value}
              className={cn(
                'hover:bg-accent flex w-full cursor-default items-center rounded-md px-2 py-1 text-left text-xs',
                option.value === value && 'bg-accent'
              )}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => {
                onChange(option.value)
                setDraft(option.label)
                setError(null)
                setOpen(false)
              }}
            >
              {option.label}
            </button>
          ))}
        </div>
      )}
      {error && (
        <p role='alert' className='text-destructive mt-1 text-[10px] leading-tight'>
          {error}
        </p>
      )}
    </div>
  )
}
