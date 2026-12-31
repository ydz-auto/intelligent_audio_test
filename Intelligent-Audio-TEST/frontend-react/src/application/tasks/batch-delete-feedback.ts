/**
 * 任务批量移入回收站 toast 口径（POST /tasks/batch-action action=delete）。
 * 后端 data 返回 deleted_count（实际删除数）与 skipped_count（请求中不存在/不可见而跳过数）：
 * - deletedCount 缺失（旧响应/非法）→ 回退按所选任务数提示；
 * - deletedCount=0 → info 提示未删除任何任务，不报成功；
 * - deletedCount>0 → 成功提示实际删除数，skippedCount>0 时补充跳过数量。
 */
import { toast } from 'sonner'

export interface TaskBatchDeleteCounts {
  deletedCount: number | null
  skippedCount: number | null
}

export function notifyTaskBatchDeleteResult(
  counts: TaskBatchDeleteCounts,
  selectedCount: number,
  entityLabel = '任务'
): void {
  const deletedCount = counts.deletedCount ?? null
  const skippedCount = counts.skippedCount ?? null
  if (deletedCount === null) {
    toast.success(`已批量移入回收站 ${selectedCount} 个`)
    return
  }
  if (deletedCount === 0) {
    if (skippedCount !== null && skippedCount > 0) {
      toast.info(
        `未删除任何${entityLabel}：${skippedCount} 个${entityLabel}已跳过（可能不存在、已删除或无权限）`
      )
    } else {
      toast.info(`未删除任何${entityLabel}：所选${entityLabel}可能不存在、已删除或无权限`)
    }
    return
  }
  if (skippedCount !== null && skippedCount > 0) {
    toast.success(
      `已批量移入回收站 ${deletedCount} 个（跳过 ${skippedCount} 个）`
    )
    return
  }
  toast.success(`已批量移入回收站 ${deletedCount} 个`)
}
