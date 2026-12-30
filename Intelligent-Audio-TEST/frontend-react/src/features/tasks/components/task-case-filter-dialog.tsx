/**
 * 任务筛选「被测用例」选择弹窗。
 * 交互参考重新评估范围弹窗的「手动选择用例」：搜索名称/ID、平铺/标签/分组视图、
 * 全选与分组三态勾选、确认后回写筛选条件（多选，OR 语义）。
 */
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, Search } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Spinner } from '@/components/ui/spinner'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { cn } from '@/lib/utils'
import type { TestCaseListItem } from '@/domain/models/testCase'
import { fetchTestCases } from '@/infrastructure/api/testcases-api'

type CaseViewMode = 'flat' | 'tag' | 'group'

const CASE_VIEW_OPTIONS: Array<{ value: CaseViewMode; label: string }> = [
  { value: 'flat', label: '平铺' },
  { value: 'tag', label: '标签' },
  { value: 'group', label: '分组' },
]

const CASE_FETCH_PAGE_SIZE = 200

export function TaskCaseFilterDialog({
  open,
  onOpenChange,
  algorithmType,
  value,
  onChange,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** 全局算法（按算法收敛可选用例） */
  algorithmType?: string | null
  value: string[]
  onChange: (caseIds: string[]) => void
}) {
  const [draft, setDraft] = useState<string[]>(() => value)
  const [keywordInput, setKeywordInput] = useState('')
  const [keyword, setKeyword] = useState('')
  const [view, setView] = useState<CaseViewMode>('flat')
  const [openGroupKeys, setOpenGroupKeys] = useState<Set<string>>(new Set())

  useEffect(() => {
    if (!open) return
    setDraft(value)
    setKeywordInput('')
    setKeyword('')
    setView('flat')
    setOpenGroupKeys(new Set())
  }, [open, value])

  useEffect(() => {
    const timer = window.setTimeout(() => setKeyword(keywordInput.trim()), 300)
    return () => window.clearTimeout(timer)
  }, [keywordInput])

  const casesQuery = useQuery({
    queryKey: ['testcases', 'task-case-filter', keyword, algorithmType ?? ''],
    queryFn: () =>
      fetchTestCases({
        search: keyword || undefined,
        algorithmType: algorithmType || undefined,
        page: 1,
        perPage: CASE_FETCH_PAGE_SIZE,
      }),
    enabled: open,
    staleTime: 30_000,
  })

  const cases = useMemo(() => casesQuery.data?.items ?? [], [casesQuery.data])
  const selectedSet = useMemo(() => new Set(draft), [draft])

  const groups = useMemo(() => {
    if (view === 'flat') return null
    const map = new Map<string, TestCaseListItem[]>()
    for (const tc of cases) {
      const key =
        view === 'tag' ? (tc.tags?.[0] ?? '未设置标签') : (tc.groupName ?? '未分组')
      const bucket = map.get(key)
      if (bucket) bucket.push(tc)
      else map.set(key, [tc])
    }
    return [...map.entries()]
  }, [cases, view])

  const selectedInView = cases.filter((tc) => selectedSet.has(tc.id)).length
  const allSelected = cases.length > 0 && selectedInView === cases.length
  const someSelected = selectedInView > 0 && !allSelected

  const toggleCase = (caseId: string) => {
    setDraft((prev) =>
      prev.includes(caseId) ? prev.filter((id) => id !== caseId) : [...prev, caseId]
    )
  }

  const toggleSelectAll = () => {
    if (allSelected) {
      const removeSet = new Set(cases.map((tc) => tc.id))
      setDraft((prev) => prev.filter((id) => !removeSet.has(id)))
    } else {
      setDraft((prev) => Array.from(new Set([...prev, ...cases.map((tc) => tc.id)])))
    }
  }

  const groupSelectionState = (groupCases: TestCaseListItem[]) => {
    const selectedCount = groupCases.filter((tc) => selectedSet.has(tc.id)).length
    return {
      all: groupCases.length > 0 && selectedCount === groupCases.length,
      some: selectedCount > 0 && selectedCount < groupCases.length,
    }
  }

  const toggleGroupSelect = (groupCases: TestCaseListItem[], checked: boolean) => {
    const ids = groupCases.map((tc) => tc.id)
    setDraft((prev) => {
      const next = new Set(prev)
      if (checked) ids.forEach((id) => next.add(id))
      else ids.forEach((id) => next.delete(id))
      return Array.from(next)
    })
  }

  const toggleGroupOpen = (groupKey: string) => {
    setOpenGroupKeys((prev) => {
      const next = new Set(prev)
      if (next.has(groupKey)) next.delete(groupKey)
      else next.add(groupKey)
      return next
    })
  }

  const renderCaseRow = (tc: TestCaseListItem) => {
    const checked = selectedSet.has(tc.id)
    return (
      <label
        key={tc.id}
        className={cn(
          'flex cursor-pointer items-center gap-2 rounded-md border bg-background px-2.5 py-1.5 text-sm transition-colors',
          checked && 'bg-accent/40'
        )}
      >
        <Checkbox checked={checked} onCheckedChange={() => toggleCase(tc.id)} />
        <span className='min-w-0 flex-1 truncate' title={tc.name}>
          {tc.name}
        </span>
        <span className='text-muted-foreground shrink-0 font-mono text-[11px]'>
          {tc.id}
        </span>
        {view === 'flat' && tc.groupName && (
          <span className='text-muted-foreground max-w-24 shrink-0 truncate text-xs'>
            {tc.groupName}
          </span>
        )}
      </label>
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className='sm:max-w-3xl'>
        <DialogHeader>
          <DialogTitle>选择被测用例</DialogTitle>
          <DialogDescription>
            筛选包含所选用例的任务（可多选；已选 {draft.length} 个）
          </DialogDescription>
        </DialogHeader>

        <div className='flex flex-col gap-3'>
          <div className='flex flex-wrap items-center gap-2'>
            <div className='relative min-w-40 flex-1'>
              <Search
                aria-hidden='true'
                className='text-muted-foreground pointer-events-none absolute top-1/2 start-2 size-3.5 -translate-y-1/2'
              />
              <Input
                value={keywordInput}
                onChange={(e) => setKeywordInput(e.target.value)}
                placeholder='搜索用例名称或 ID…'
                aria-label='搜索被测用例'
                className='h-8 ps-7 text-xs'
              />
            </div>
            <Tabs
              value={view}
              onValueChange={(v) => setView(v as CaseViewMode)}
              aria-label='用例查看方式'
            >
              <TabsList className='h-8 gap-0.5 p-0.5'>
                {CASE_VIEW_OPTIONS.map((option) => (
                  <TabsTrigger key={option.value} value={option.value} className='px-2 text-xs'>
                    {option.label}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
          </div>

          <div className='flex items-center justify-between gap-2'>
            <label className='flex cursor-pointer items-center gap-2 text-sm'>
              <Checkbox
                checked={allSelected}
                indeterminate={someSelected}
                onCheckedChange={toggleSelectAll}
              />
              全选
            </label>
            <span className='text-muted-foreground text-xs tabular-nums'>
              共 {cases.length} 条
              {casesQuery.data && casesQuery.data.total > cases.length
                ? ` / 总计 ${casesQuery.data.total} 条（请用搜索缩小范围）`
                : ''}
            </span>
          </div>

          {casesQuery.isLoading ? (
            <div className='text-muted-foreground flex items-center justify-center gap-2 py-6 text-xs'>
              <Spinner size={14} />
              正在加载用例...
            </div>
          ) : casesQuery.isError ? (
            <div className='flex flex-col items-center gap-2 py-6 text-xs'>
              <span className='text-destructive'>用例列表加载失败，请重试</span>
              <Button
                size='sm'
                variant='outline'
                className='h-7'
                onClick={() => void casesQuery.refetch()}
              >
                重试
              </Button>
            </div>
          ) : cases.length === 0 ? (
            <p className='text-muted-foreground py-6 text-center text-xs'>没有匹配的用例</p>
          ) : (
            <ScrollArea className='max-h-72'>
              {groups ? (
                <div className='flex flex-col gap-2'>
                  {groups.map(([groupName, groupCases]) => {
                    const state = groupSelectionState(groupCases)
                    const openGroup = openGroupKeys.has(groupName)
                    return (
                      <Collapsible
                        key={groupName}
                        open={openGroup}
                        onOpenChange={() => toggleGroupOpen(groupName)}
                        className='rounded-lg border bg-background'
                      >
                        <div className='flex items-center gap-1.5 px-2 py-1.5'>
                          <Checkbox
                            checked={state.all}
                            indeterminate={state.some}
                            aria-label={`全选 ${groupName}`}
                            onCheckedChange={(checked) =>
                              toggleGroupSelect(groupCases, !!checked)
                            }
                          />
                          <CollapsibleTrigger className='hover:bg-muted/40 flex min-w-0 flex-1 items-center gap-1.5 rounded-md py-1 pr-2 text-left text-sm font-medium transition-colors'>
                            <ChevronRight
                              aria-hidden='true'
                              className={cn(
                                'text-muted-foreground size-3.5 shrink-0 transition-transform',
                                openGroup && 'rotate-90'
                              )}
                            />
                            <span className='truncate'>{groupName}</span>
                            <span className='text-muted-foreground shrink-0 text-xs tabular-nums'>
                              ({groupCases.length})
                            </span>
                          </CollapsibleTrigger>
                        </div>
                        <CollapsibleContent className='border-t'>
                          <div className='flex flex-col gap-1.5 p-1.5'>
                            {groupCases.map(renderCaseRow)}
                          </div>
                        </CollapsibleContent>
                      </Collapsible>
                    )
                  })}
                </div>
              ) : (
                <div className='flex flex-col gap-1.5'>{cases.map(renderCaseRow)}</div>
              )}
            </ScrollArea>
          )}
        </div>

        <DialogFooter>
          <Button variant='outline' onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            onClick={() => {
              onChange(draft)
              onOpenChange(false)
            }}
          >
            确认（已选 {draft.length} 项）
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
