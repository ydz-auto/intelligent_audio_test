/**
 * 任务标签编辑/批量管理弹窗（任务管理页）：
 * - 单个任务：编辑标签（全量覆盖，PUT /tasks/{id} {tags}）；保留当前标签可增删；
 * - 多个任务：批量添加/移除标签（POST /tasks/batch-action add_tags/remove_tags），
 *   交互对齐用例域批量管理标签（标签 chips + 按分类候选点选区）。
 */
import { useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { X } from 'lucide-react'

import { useTaskActions } from '@/application/tasks/use-task-actions'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import type { TaskListItem } from '@/domain/models/task'
import { fetchTagsByCategory } from '@/infrastructure/api/tags-api'

type BatchTagMode = 'add' | 'remove'

export function TaskTagsDialog({
  open,
  onOpenChange,
  tasks,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  tasks: TaskListItem[]
}) {
  const actions = useTaskActions()
  const isBatch = tasks.length > 1
  const singleTask = tasks.length === 1 ? tasks[0] : null
  const [chips, setChips] = useState<string[]>([])
  const [draft, setDraft] = useState('')
  const [mode, setMode] = useState<BatchTagMode>('add')
  const [submitting, setSubmitting] = useState(false)
  /** 每次打开重置编辑态（以当前任务/选中任务为准） */
  useEffect(() => {
    if (!open) return
    setChips(tasks.length === 1 ? (tasks[0].tags ?? []) : [])
    setDraft('')
    setMode('add')
  }, [open, tasks])

  const byCategoryQuery = useQuery({
    queryKey: ['tags', 'by-category'],
    queryFn: fetchTagsByCategory,
    staleTime: 30_000,
    enabled: open,
  })

  const groupedTags = useMemo(
    () =>
      (byCategoryQuery.data ?? [])
        .map((g) => ({
          category: g.category,
          tags: g.tags.filter((t) => !chips.includes(t.name)),
        }))
        .filter((g) => g.tags.length > 0),
    [byCategoryQuery.data, chips]
  )

  const addChip = (name: string) => {
    const trimmed = name.trim()
    if (!trimmed || chips.includes(trimmed)) return
    setChips((prev) => [...prev, trimmed])
    setDraft('')
  }

  const handleSubmit = async () => {
    if (isBatch && chips.length === 0) return
    setSubmitting(true)
    try {
      if (isBatch) {
        await actions.batchTag.mutateAsync({
          action: mode === 'add' ? 'add_tags' : 'remove_tags',
          taskIds: tasks.map((t) => t.id),
          tags: chips,
        })
      } else if (singleTask) {
        await actions.updateTags.mutateAsync({ taskId: singleTask.id, tags: chips })
      }
      onOpenChange(false)
    } catch {
      // mutation onError 已 toast
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className='sm:max-w-lg'>
        <DialogHeader>
          <DialogTitle>{isBatch ? '批量管理标签' : '编辑任务标签'}</DialogTitle>
          <DialogDescription>
            {isBatch
              ? `您勾选了 ${tasks.length} 个任务，将统一管理其标签`
              : `为任务「${singleTask?.name ?? ''}」设置标签`}
          </DialogDescription>
        </DialogHeader>
        <div className='space-y-4'>
          {isBatch && (
            <div className='flex flex-wrap items-center gap-x-4 gap-y-1.5'>
              <label className='hover:bg-accent flex cursor-pointer items-center gap-1.5 rounded-md px-2 py-1 text-sm'>
                <input
                  type='radio'
                  name='task-tag-mode'
                  checked={mode === 'add'}
                  onChange={() => setMode('add')}
                />
                添加标签
              </label>
              <label className='hover:bg-accent flex cursor-pointer items-center gap-1.5 rounded-md px-2 py-1 text-sm'>
                <input
                  type='radio'
                  name='task-tag-mode'
                  checked={mode === 'remove'}
                  onChange={() => setMode('remove')}
                />
                移除标签
              </label>
            </div>
          )}

          <div className='flex flex-wrap gap-1.5'>
            {chips.map((chip) => (
              <Badge key={chip} variant='secondary' className='gap-1 rounded-md px-2 py-1'>
                {chip}
                <button
                  type='button'
                  aria-label={`移除 ${chip}`}
                  className='hover:text-destructive'
                  onClick={() => setChips((prev) => prev.filter((c) => c !== chip))}
                >
                  <X aria-hidden='true' className='size-3' />
                </button>
              </Badge>
            ))}
            {chips.length === 0 && (
              <span className='text-muted-foreground text-xs'>
                {isBatch ? '请选择或输入要操作的标签' : '暂无标签'}
              </span>
            )}
          </div>

          <div className='flex gap-2'>
            <Input
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ',') {
                  e.preventDefault()
                  addChip(draft)
                }
              }}
              placeholder='输入标签名后按回车添加'
              aria-label='新增标签'
              className='h-8'
            />
            <Button
              variant='outline'
              size='sm'
              className='h-8'
              disabled={!draft.trim()}
              onClick={() => addChip(draft)}
            >
              添加
            </Button>
          </div>

          <div className='space-y-2'>
            <p className='text-muted-foreground text-xs'>已有标签（点击添加）</p>
            {byCategoryQuery.isLoading ? (
              <div className='flex items-center gap-2 py-3 text-xs text-muted-foreground'>
                <Spinner size={14} /> 正在加载标签...
              </div>
            ) : groupedTags.length === 0 ? (
              <p className='text-muted-foreground text-xs'>暂无更多可选标签</p>
            ) : (
              <div className='max-h-48 space-y-2 overflow-y-auto'>
                {groupedTags.map((group) => (
                  <div key={group.category?.id ?? 'uncategorized'}>
                    <p className='text-muted-foreground mb-1 text-xs'>
                      {group.category?.name ?? '未分类'}
                    </p>
                    <div className='flex flex-wrap gap-1.5'>
                      {group.tags.map((tag) => (
                        <button
                          key={tag.id}
                          type='button'
                          onClick={() => addChip(tag.name)}
                          className='hover:bg-accent rounded-md border px-2 py-0.5 text-xs transition-colors'
                        >
                          {tag.name}
                        </button>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
        <DialogFooter>
          <Button variant='outline' disabled={submitting} onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            disabled={submitting || (isBatch && chips.length === 0)}
            onClick={() => void handleSubmit()}
          >
            {submitting ? '保存中...' : '确定'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
