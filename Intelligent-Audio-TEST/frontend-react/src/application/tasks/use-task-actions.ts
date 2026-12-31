/**
 * 任务生命周期动作 mutation 聚合（application 层；接线 INT-932）。
 * 覆盖行操作（删除/收藏/恢复/彻底删除/暂停/继续/停止/重命名）与批量操作
 * （批量删除/批量恢复/批量彻底删除），以及详情页暂停/继续/停止/移除用例。
 * 成功后统一失效 ['tasks'] 前缀 query（列表/详情一并刷新，分页/筛选不变）；
 * 失败统一 toast 错误（ApiError.userMessage 中文文案）。
 * 任务对比（§6）为报告域动作，经 reports-api.compareReports 生成对比报告后跳转，见页面层。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import type { TargetMode } from '@/domain/models/testExecution'
import { notifyTaskBatchDeleteResult } from '@/application/tasks/batch-delete-feedback'
import { ApiError } from '@/infrastructure/api/api-error'
import {
  batchDeleteTasks,
  batchPurgeTasks,
  batchRestoreTasks,
  batchTagTasks,
  deleteTask,
  favoriteTask,
  purgeTask,
  removeTaskCase,
  restoreTask,
  unfavoriteTask,
  updateTask,
} from '@/infrastructure/api/tasks-actions-api'
import { controlTask, stopTask } from '@/infrastructure/api/tasks-control-api'

/** 错误 → 可展示文案（复用 reexecute-scope-dialog 同款收敛） */
function toErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.userMessage || error.message || fallback
  return fallback
}

/**
 * 批量操作计数提示（评审 P3）：按后端实际变更数而非所选数展示。
 * - 计数为 null（响应缺省/非法）→ 回退所选数，保持旧文案；
 * - 计数为 0 → 无实际变更，用 info 明示原因，不报成功也不说「0 个」；
 * - 计数 > 0 → 成功并展示实际变更数。
 */
function notifyBatchResult(
  result:
    | { kind: 'tag'; action: 'add_tags' | 'remove_tags'; updatedCount: number | null }
    | { kind: 'restore'; restoredCount: number | null }
    | { kind: 'purge'; purgedCount: number | null },
  selectedCount: number
): void {
  if (result.kind === 'tag') {
    const isAdd = result.action === 'add_tags'
    const label = isAdd ? '添加' : '移除'
    if (result.updatedCount === null) {
      toast.success(`已为 ${selectedCount} 个任务${label}标签`)
    } else if (result.updatedCount === 0) {
      toast.info(
        isAdd
          ? '所选任务已全部包含所选标签，未发生变更'
          : '所选任务均不含所选标签，未发生变更'
      )
    } else {
      // updated_count 是任务-标签关联条数（多标签 × 多任务），不能写成「N 个任务」
      toast.success(`已${label} ${result.updatedCount} 条任务标签关联`)
    }
    return
  }
  if (result.kind === 'restore') {
    const count = result.restoredCount
    if (count === null) {
      toast.success(`已批量恢复 ${selectedCount} 个`)
    } else if (count === 0) {
      toast.info('未恢复任何任务：所选任务可能已恢复或无权限')
    } else {
      toast.success(`已批量恢复 ${count} 个`)
    }
    return
  }
  const count = result.purgedCount
  if (count === null) {
    toast.success(`已批量彻底删除 ${selectedCount} 个`)
  } else if (count === 0) {
    toast.info('未彻底删除任何任务：所选任务可能已删除或无权限')
  } else {
    toast.success(`已批量彻底删除 ${count} 个`)
  }
}

export function useTaskActions() {
  const queryClient = useQueryClient()

  /** 列表/详情前缀统一失效（批量/行操作后刷新当前筛选态列表与详情） */
  const invalidateTasks = () => {
    void queryClient.invalidateQueries({ queryKey: ['tasks'] })
  }

  const remove = useMutation({
    mutationFn: (taskId: number) => deleteTask(taskId),
    onSuccess: () => {
      toast.success('已移入回收站')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '删除失败')),
  })

  const batchRemove = useMutation({
    mutationFn: (taskIds: number[]) => batchDeleteTasks(taskIds),
    onSuccess: (data, taskIds) => {
      notifyTaskBatchDeleteResult(data, taskIds.length)
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '批量删除失败')),
  })

  const favorite = useMutation({
    mutationFn: (taskId: number) => favoriteTask(taskId),
    onSuccess: () => {
      toast.success('已加入收藏')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '收藏失败')),
  })

  const unfavorite = useMutation({
    mutationFn: (taskId: number) => unfavoriteTask(taskId),
    onSuccess: () => {
      toast.success('已取消收藏')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '取消收藏失败')),
  })

  const restore = useMutation({
    mutationFn: (taskId: number) => restoreTask(taskId),
    onSuccess: () => {
      toast.success('已恢复')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '恢复失败')),
  })

  const batchRestore = useMutation({
    mutationFn: (taskIds: number[]) => batchRestoreTasks(taskIds),
    onSuccess: (data, taskIds) => {
      notifyBatchResult({ kind: 'restore', restoredCount: data.restoredCount }, taskIds.length)
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '批量恢复失败')),
  })

  const purge = useMutation({
    mutationFn: (taskId: number) => purgeTask(taskId),
    onSuccess: () => {
      toast.success('已彻底删除')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '彻底删除失败')),
  })

  const batchPurge = useMutation({
    mutationFn: (taskIds: number[]) => batchPurgeTasks(taskIds),
    onSuccess: (data, taskIds) => {
      notifyBatchResult({ kind: 'purge', purgedCount: data.purgedCount }, taskIds.length)
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '批量彻底删除失败')),
  })

  const control = useMutation({
    mutationFn: ({ taskId, action }: { taskId: number; action: 'pause' | 'resume' }) =>
      controlTask(taskId, action),
    onSuccess: (_data, { action }) => {
      toast.success(action === 'pause' ? '任务已暂停' : '任务已继续')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '控制任务失败')),
  })

  const stop = useMutation({
    mutationFn: (taskId: number) => stopTask(taskId),
    onSuccess: () => {
      toast.success('任务已停止')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '停止任务失败')),
  })

  const removeCase = useMutation({
    mutationFn: ({ taskId, caseId }: { taskId: number; caseId: string }) =>
      removeTaskCase(taskId, caseId),
    onSuccess: () => {
      toast.success('已移除用例')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '移除用例失败')),
  })

  /** 重命名（INT-1290：PUT /tasks/{id} {name}；成功后列表/详情经 ['tasks'] 前缀统一刷新） */
  const rename = useMutation({
    mutationFn: ({
      taskId,
      patch,
    }: {
      taskId: number
      patch: { name?: string; description?: string }
    }) => updateTask(taskId, patch),
    onSuccess: () => {
      toast.success('任务名称已更新')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '更新任务失败')),
  })

  /** 执行前修改逐目标执行方式（PUT /tasks/{id} {target_modes}；服务端校验状态门禁 + 覆盖） */
  const updateTargetModes = useMutation({
    mutationFn: ({ taskId, modes }: { taskId: number; modes: TargetMode[] }) =>
      updateTask(taskId, { targetModes: modes }),
    onSuccess: () => {
      toast.success('执行方式已更新')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '更新执行方式失败')),
  })

  /** 编辑任务标签（PUT /tasks/{id} {tags}；全量覆盖） */
  const updateTags = useMutation({
    mutationFn: ({ taskId, tags }: { taskId: number; tags: string[] }) =>
      updateTask(taskId, { tags }),
    onSuccess: () => {
      toast.success('任务标签已更新')
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '更新任务标签失败')),
  })

  /** 批量添加/移除标签（POST /tasks/batch-action add_tags/remove_tags） */
  const batchTag = useMutation({
    mutationFn: ({
      action,
      taskIds,
      tags,
    }: {
      action: 'add_tags' | 'remove_tags'
      taskIds: number[]
      tags: string[]
    }) => batchTagTasks(action, taskIds, tags),
    onSuccess: (data, vars) => {
      notifyBatchResult(
        { kind: 'tag', action: vars.action, updatedCount: data.updatedCount },
        vars.taskIds.length
      )
      invalidateTasks()
    },
    onError: (error) => toast.error(toErrorMessage(error, '批量更新任务标签失败')),
  })

  return {
    remove,
    batchRemove,
    favorite,
    unfavorite,
    restore,
    batchRestore,
    purge,
    batchPurge,
    control,
    stop,
    removeCase,
    rename,
    updateTargetModes,
    updateTags,
    batchTag,
  }
}
