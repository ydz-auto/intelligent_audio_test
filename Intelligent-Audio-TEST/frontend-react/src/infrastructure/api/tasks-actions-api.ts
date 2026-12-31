/**
 * 任务生命周期动作 API（infrastructure/api 层；接线 INT-932，09_任务域.md §3.6/§4）。
 * 对照 api_gateway/routes/task_bp.py + favorite_trash_bp.py 实测契约：
 *   DELETE /tasks/{task_id}                       （task:delete；软删 → 回收站）
 *   POST   /tasks/batch-action                    （task:batch；body {action, task_ids}，action=delete）
 *   POST   /tasks/{task_id}/favorite              （task:read；收藏）
 *   DELETE /tasks/{task_id}/favorite              （task:read；取消收藏）
 *   POST   /tasks/{task_id}/restore               （task:delete；单条恢复）
 *   POST   /tasks/restore                         （task:delete；body {ids} 批量恢复）
 *   DELETE /tasks/{task_id}/purge                 （task:delete；单条彻底删除，服务端按 metadata 校验 admin/owner）
 *   POST   /tasks/purge                           （task:delete；body {ids} 批量彻底删除）
 *   DELETE /tasks/{task_id}/cases/{case_id}       （task:execute；INT-305 移除用例）
 *   PUT    /tasks/{task_id}                       （task:update；更新任务名称/描述，INT-1277 挑选合并重命名）
 * 请求一律经 infrastructure/api/client.ts；snake_case 只在 infrastructure 层出现，
 * 页面层只见 camelCase。批量变更有实际变更计数的端点（标签 add_tags/remove_tags 回
 * data.updated_count、删除回 data.deleted_count/skipped_count、恢复回 data.restored_count、
 * 彻底删除回 data.purged_count）由本层解包为 camelCase 计数；计数缺失/非非负整数时归一为
 * null（调用方可回退所选数量，不以 0 冒充）。
 */
import type { TargetMode } from '@/domain/models/testExecution'
import { parseCount } from '@/infrastructure/api/batch-counts'
import { apiClient } from '@/infrastructure/api/client'

/** 单个删除（软删 → 回收站）：DELETE /tasks/{id} */
export async function deleteTask(taskId: number): Promise<void> {
  await apiClient.delete<unknown>(`/tasks/${taskId}`)
}

/**
 * 更新任务：PUT /tasks/{id}（task:update）。
 * - 名称/描述：INT-1277；
 * - 逐目标执行方式（target_modes，INT-1115）：仅执行前可改，服务端校验覆盖全部目标。
 */
export async function updateTask(
  taskId: number,
  patch: {
    name?: string
    description?: string
    targetModes?: TargetMode[]
    tags?: string[]
  }
): Promise<void> {
  await apiClient.put<unknown>(`/tasks/${taskId}`, {
    name: patch.name,
    description: patch.description,
    target_modes: patch.targetModes?.map((item) => ({
      target_type: item.targetType,
      target_id: item.targetId,
      mode: item.mode,
    })),
    tags: patch.tags,
  })
}

/** 批量标签操作结果：updatedCount 为实际新增/移除的任务-标签关联条数 */
export interface BatchTagTasksResult {
  updatedCount: number | null
}

/** 批量标签操作（添加/移除）：POST /tasks/batch-action {action, task_ids, tags}；data.updated_count */
export async function batchTagTasks(
  action: 'add_tags' | 'remove_tags',
  taskIds: number[],
  tags: string[]
): Promise<BatchTagTasksResult> {
  const dto = await apiClient.post<{ updated_count?: unknown } | null>('/tasks/batch-action', {
    action,
    task_ids: taskIds,
    tags,
  })
  return { updatedCount: parseCount(dto?.updated_count) }
}

/** 批量删除结果：deletedCount 为实际移入回收站的任务数，skippedCount 为不存在/不可见而跳过的任务数 */
export interface BatchDeleteTasksResult {
  deletedCount: number | null
  skippedCount: number | null
}

/** 批量删除（回收站）：POST /tasks/batch-action {action: 'delete', task_ids}；data.deleted_count/skipped_count */
export async function batchDeleteTasks(
  taskIds: number[]
): Promise<BatchDeleteTasksResult> {
  const dto = await apiClient.post<{
    deleted_count?: unknown
    skipped_count?: unknown
  } | null>('/tasks/batch-action', {
    action: 'delete',
    task_ids: taskIds,
  })
  return {
    deletedCount: parseCount(dto?.deleted_count),
    skippedCount: parseCount(dto?.skipped_count),
  }
}

/** 收藏：POST /tasks/{id}/favorite（幂等） */
export async function favoriteTask(taskId: number): Promise<void> {
  await apiClient.post<unknown>(`/tasks/${taskId}/favorite`)
}

/** 取消收藏：DELETE /tasks/{id}/favorite（幂等） */
export async function unfavoriteTask(taskId: number): Promise<void> {
  await apiClient.delete<unknown>(`/tasks/${taskId}/favorite`)
}

/** 单条恢复（回收站 → 日常）：POST /tasks/{id}/restore */
export async function restoreTask(taskId: number): Promise<void> {
  await apiClient.post<unknown>(`/tasks/${taskId}/restore`)
}

/** 批量恢复结果：restoredCount 为实际恢复的任务数（无权/已恢复的行会被跳过） */
export interface BatchRestoreTasksResult {
  restoredCount: number | null
}

/** 批量恢复：POST /tasks/restore {ids}；data.restored_count */
export async function batchRestoreTasks(taskIds: number[]): Promise<BatchRestoreTasksResult> {
  const dto = await apiClient.post<{ restored_count?: unknown } | null>('/tasks/restore', {
    ids: taskIds,
  })
  return { restoredCount: parseCount(dto?.restored_count) }
}

/** 单条彻底删除：DELETE /tasks/{id}/purge（admin/owner 服务端校验） */
export async function purgeTask(taskId: number): Promise<void> {
  await apiClient.delete<unknown>(`/tasks/${taskId}/purge`)
}

/** 批量彻底删除结果：purgedCount 为实际彻底删除的任务数（无权限行会被跳过） */
export interface BatchPurgeTasksResult {
  purgedCount: number | null
}

/** 批量彻底删除：POST /tasks/purge {ids}；data.purged_count */
export async function batchPurgeTasks(taskIds: number[]): Promise<BatchPurgeTasksResult> {
  const dto = await apiClient.post<{ purged_count?: unknown } | null>('/tasks/purge', {
    ids: taskIds,
  })
  return { purgedCount: parseCount(dto?.purged_count) }
}

/** 移除用例（INT-305；待执行/执行中/已完成/评估完成四阶段全允许）：DELETE /tasks/{id}/cases/{caseId} */
export async function removeTaskCase(taskId: number, caseId: string): Promise<void> {
  await apiClient.delete<unknown>(`/tasks/${taskId}/cases/${caseId}`)
}
