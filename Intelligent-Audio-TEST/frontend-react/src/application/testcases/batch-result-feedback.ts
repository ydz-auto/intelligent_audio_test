/**
 * 用例域批量操作 toast 计数口径（POST /testcases/batch 与 POST /testcases/purge）。
 * 后端结构化计数仅在 delete / restore / move_to_group / purge 返回；其余动作 data 仍为 null：
 * - 计数缺失（null）→ 回退调用方既有文案（所选数/固定文案）；
 * - 计数=0 → info 明示未发生变更，不报成功；
 * - 计数>0 → 成功提示实际数量，skippedCount>0 时补充跳过数量。
 */
import { toast } from 'sonner'

export interface BatchToastFeedback {
  type: 'success' | 'info'
  message: string
}

function skippedSuffix(skippedCount: number | null): string {
  return skippedCount !== null && skippedCount > 0
    ? `（跳过 ${skippedCount} 个）`
    : ''
}

function zeroChangeMessage(
  actionLabel: string,
  skippedCount: number | null,
  reason: string
): string {
  if (skippedCount !== null && skippedCount > 0) {
    return `未${actionLabel}任何用例：${skippedCount} 个用例已跳过（可能${reason}）`
  }
  return `未${actionLabel}任何用例：所选用例可能${reason}`
}

export function describeCaseBatchDeleteFeedback(
  deletedCount: number | null,
  skippedCount: number | null,
  fallbackMessage: string
): BatchToastFeedback {
  const deleted = deletedCount ?? null
  const skipped = skippedCount ?? null
  if (deleted === null) {
    return { type: 'success', message: fallbackMessage }
  }
  if (deleted === 0) {
    return {
      type: 'info',
      message: zeroChangeMessage(
        '删除',
        skipped,
        '不存在、已删除或无权限'
      ),
    }
  }
  return {
    type: 'success',
    message: `已批量移入回收站 ${deleted} 个用例${skippedSuffix(skipped)}`,
  }
}

export function describeCaseBatchRestoreFeedback(
  restoredCount: number | null,
  skippedCount: number | null,
  fallbackMessage: string
): BatchToastFeedback {
  const restored = restoredCount ?? null
  const skipped = skippedCount ?? null
  if (restored === null) {
    return { type: 'success', message: fallbackMessage }
  }
  if (restored === 0) {
    return {
      type: 'info',
      message: zeroChangeMessage(
        '恢复',
        skipped,
        '不存在、未删除或无权限'
      ),
    }
  }
  return {
    type: 'success',
    message: `已恢复 ${restored} 个用例${skippedSuffix(skipped)}`,
  }
}

export function describeCaseBatchMoveFeedback(
  movedCount: number | null,
  skippedCount: number | null,
  fallbackMessage: string
): BatchToastFeedback {
  const moved = movedCount ?? null
  const skipped = skippedCount ?? null
  if (moved === null) {
    return { type: 'success', message: fallbackMessage }
  }
  if (moved === 0) {
    return {
      type: 'info',
      message: zeroChangeMessage(
        '移动',
        skipped,
        '不存在、已删除或无权限'
      ),
    }
  }
  return {
    type: 'success',
    message: `已移动 ${moved} 个用例${skippedSuffix(skipped)}`,
  }
}

export function describeCaseBatchPurgeFeedback(
  purgedCount: number | null,
  fallbackMessage: string
): BatchToastFeedback {
  const purged = purgedCount ?? null
  if (purged === null) {
    return { type: 'success', message: fallbackMessage }
  }
  if (purged === 0) {
    return {
      type: 'info',
      message: zeroChangeMessage('彻底删除', null, '已删除或无权限'),
    }
  }
  return {
    type: 'success',
    message: `已批量彻底删除 ${purged} 个用例`,
  }
}

/** 按反馈类型调用 sonner toast（info=无变更，success=有实际变更/旧响应回退） */
export function showBatchFeedback(feedback: BatchToastFeedback): void {
  if (feedback.type === 'info') {
    toast.info(feedback.message)
  } else {
    toast.success(feedback.message)
  }
}
