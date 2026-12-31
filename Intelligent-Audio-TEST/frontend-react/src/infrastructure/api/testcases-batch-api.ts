/**
 * 用例批量操作 API（infrastructure/api 层；INT-710 接线）。
 * POST /testcases/batch（testcase_bp.py:68 batch_action → TestCaseCommandService.batch_action），
 * 载荷对照旧 Vue testcasesApi.toBatchActionDto 的 camelCase→snake_case 顶层映射
 * （算法/设备/声压/噪声/维度/参考刷新/移动/复制/标签/自动命名）。
 * 顶层显式映射上行为 snake_case（Infrastructure 独占），值内 Dict 为动态结构原样透传——
 * 与 Vue 基准一致（如 playback_devices.deviceId 保持 camelCase，后端 gRPC 实体层消费）。
 * 页面/应用层只见 camelCase 领域载荷。
 * 响应计数（delete/restore/move_to_group 的 deleted_count/restored_count/moved_count/
 * skipped_count，旧字段 updated_count/failed_count）由本层解包为可空 camelCase 计数：
 * 仅接受非负整数，0 保留，缺失/非法/旧响应 data=null 归一为 null。
 */
import { parseCount } from './batch-counts'
import { apiClient } from './client'

/** 批量操作动作（对照旧 Vue testcasesApi.batchAction 的 action 取值） */
export type TestcaseBatchAction =
  | 'delete'
  | 'restore'
  | 'copy'
  | 'copy_by_group'
  | 'copy_by_tag'
  | 'update_algorithm_params'
  | 'update_playback_devices'
  | 'update_spl'
  | 'update_noise'
  | 'update_dimensions'
  | 'refresh_reference'
  | 'auto_generate_name'
  | 'move_to_group'
  | 'copy_to_group'
  | 'add_tags'
  | 'remove_tags'
  | 'rename_tag'

/** 轮次范围（§5.3.5 口径）：所有轮次统一 / 指定轮次统一 / 逐轮设置每轮可不同 */
export type TestcaseRoundMode = 'all' | 'specific' | 'per_round'

export interface TestcaseBatchPayload {
  /** 专属参数（update_algorithm_params）：{fieldCode: value} */
  algorithmParams?: Record<string, unknown>
  /** 播放设备（update_playback_devices）：{ deviceId }（deviceId camelCase 透传，Vue 基准） */
  playbackDevices?: Record<string, unknown>
  /** 声压（update_spl）：数值或 { value }（Vue 基准 { value }） */
  spl?: number | Record<string, unknown>
  /** 噪声（update_noise） */
  noiseAudioId?: number | string
  noiseSpl?: number
  noiseDeviceIds?: (number | string)[]
  /** 逻辑音箱组（用例只关联逻辑音箱）：update_noise 多选组 id，替代 noiseDeviceIds */
  noiseSpeakerGroupIds?: (number | string)[]
  /** 评估维度（update_dimensions）：主维度数组 + 可选 roundDimensions/multiDimensions */
  dimensions?: Array<Record<string, unknown>>
  roundDimensions?: Record<string, unknown[]>
  multiDimensions?: Array<Record<string, unknown>>
  /** 目标分组（move_to_group / copy_to_group） */
  targetGroupId?: string
  /** 按分组整体复制（copy_by_group，task_service TestCaseBatchCopyMoveMixin._batch_copy_by_group）；
   *  源分组名，复制到「{名称}_copy」新分组 */
  groupName?: string
  /** 按标签整体复制（copy_by_tag，task_service TestCaseBatchCopyMoveMixin._batch_copy_by_tag）；
   *  源标签名，复制到「{名称}_copy」新标签；copyToNewGroup=true 时另建同名新分组 */
  tagName?: string
  copyToNewGroup?: boolean
  /** 标签（add_tags / remove_tags） */
  tags?: string[]
  oldTagName?: string
  newTagName?: string
  /** 应用层级（声压/设备/噪声用；target/case-bg/segment-bg/interferer/voiceprint 或 Vue 口径 audio/caseBackgroundNoise/...） */
  targets?: string[]
  /** 轮次范围（三档） */
  roundMode?: TestcaseRoundMode
  roundNumbers?: number[]
  /** 逐轮设置（per_round）：{轮次号: 值}，"-1" 代表最后一轮（后端动态解析） */
  roundValues?: Record<string, unknown>
  /** 整体设置（case 级跨轮次）：如整体背景噪声 */
  caseLevel?: Record<string, unknown>
}

export interface TestcaseBatchResult {
  /** 异步任务（refresh_reference 返回 task_id） */
  taskId?: string | null
  /** 参考刷新等旧响应计数（可空；0 为有效值，缺失/非法为 null） */
  updatedCount?: number | null
  failedCount?: number | null
  /** delete 动作：实际软删数 / 请求中被跳过的数量 */
  deletedCount?: number | null
  /** restore 动作：实际恢复数 / 请求中被跳过的数量 */
  restoredCount?: number | null
  /** move_to_group 动作：实际移动数 / 请求中被跳过的数量 */
  movedCount?: number | null
  /** delete / restore / move_to_group 共用：不存在、已删或不可见而跳过的数量 */
  skippedCount?: number | null
  refreshedTestCaseIds?: string[]
}

/** camelCase → snake_case 顶层 key 映射（对照 Vue BATCH_ACTION_KEY_MAP，值内 Dict 原样透传） */
const BATCH_ACTION_KEY_MAP: Record<string, string> = {
  algorithmParams: 'algorithm_params',
  playbackDevices: 'playback_devices',
  noiseAudioId: 'noise_audio_id',
  noiseSpl: 'noise_spl',
  noiseDeviceIds: 'noise_device_ids',
  noiseSpeakerGroupIds: 'noise_speaker_group_ids',
  targetGroupId: 'target_group_id',
  groupName: 'group_name',
  tagName: 'tag_name',
  copyToNewGroup: 'copy_to_new_group',
  roundMode: 'round_mode',
  roundNumbers: 'round_numbers',
  roundDimensions: 'round_dimensions',
  multiDimensions: 'multi_dimensions',
  oldTagName: 'old_tag_name',
  newTagName: 'new_tag_name',
  roundValues: 'round_values',
  caseLevel: 'case_level',
}

/** 批量操作请求体：浅层显式映射上行为 snake_case（Infrastructure 独占），未识别 key 原样透传 */
function toBatchActionDto(
  action: TestcaseBatchAction,
  ids: string[],
  payload: TestcaseBatchPayload
): Record<string, unknown> {
  const body: Record<string, unknown> = { action, ids }
  for (const [key, value] of Object.entries(payload)) {
    if (value === undefined || value === null) continue
    const snakeKey = BATCH_ACTION_KEY_MAP[key] ?? key
    body[snakeKey] = value
  }
  return body
}

/** 批量操作统一出口（POST /testcases/batch） */
export async function batchTestcaseAction(
  action: TestcaseBatchAction,
  ids: string[],
  payload: TestcaseBatchPayload = {}
): Promise<TestcaseBatchResult> {
  const raw = await apiClient.post<Record<string, unknown> | null>(
    '/testcases/batch',
    toBatchActionDto(action, ids, payload)
  )
  return {
    taskId:
      (raw?.task_id as string | undefined) ??
      (raw?.taskId as string | undefined) ??
      null,
    updatedCount: parseCount(raw?.updated_count) ?? parseCount(raw?.updatedCount),
    failedCount: parseCount(raw?.failed_count) ?? parseCount(raw?.failedCount),
    deletedCount: parseCount(raw?.deleted_count) ?? parseCount(raw?.deletedCount),
    restoredCount: parseCount(raw?.restored_count) ?? parseCount(raw?.restoredCount),
    movedCount: parseCount(raw?.moved_count) ?? parseCount(raw?.movedCount),
    skippedCount: parseCount(raw?.skipped_count) ?? parseCount(raw?.skippedCount),
    refreshedTestCaseIds:
      (raw?.refreshed_test_case_ids as string[] | undefined) ??
      (raw?.refreshedTestCaseIds as string[] | undefined) ??
      [],
  }
}

/** 批量彻底删除结果：purgedCount 为实际彻底删除的用例数（无权/不存在行被跳过） */
export interface PurgeTestcasesResult {
  purgedCount: number | null
}

/**
 * 批量彻底删除（POST /testcases/purge；INT-141 favorite_trash_bp，batch 无 purge 动作，
 * 走独立批量路由）。admin 放行整批；非 admin 逐行 owner 校验，全部不可 purge 时后端 403。
 * 响应 data.purged_count 按可空非负整数解包。
 */
export async function purgeTestcases(
  ids: string[]
): Promise<PurgeTestcasesResult> {
  const dto = await apiClient.post<{ purged_count?: unknown } | null>(
    '/testcases/purge',
    { ids }
  )
  return { purgedCount: parseCount(dto?.purged_count) }
}

/** 参考刷新任务状态（GET /testcases/refresh_task/{taskId}；对照 Vue pollRefreshTaskStatus） */
export interface RefreshTaskStatus {
  taskId: string
  status: string
  total: number
  updated: number
  failed: number
  progress: number
  startedAt: string | null
  completedAt: string | null
  failedCases: string[]
  errorMessage: string | null
}

export async function fetchRefreshTaskStatus(
  taskId: string
): Promise<RefreshTaskStatus> {
  const dto = await apiClient.get<Record<string, unknown>>(
    `/testcases/refresh_task/${taskId}`
  )
  return {
    taskId: (dto?.task_id as string) ?? taskId,
    status: (dto?.status as string) ?? 'unknown',
    total: (dto?.total as number) ?? 0,
    updated: (dto?.updated as number) ?? 0,
    failed: (dto?.failed as number) ?? 0,
    progress: (dto?.progress as number) ?? 0,
    startedAt: (dto?.started_at as string) ?? null,
    completedAt: (dto?.completed_at as string) ?? null,
    failedCases: ((dto?.failed_cases as string[]) ?? []).slice(0, 10),
    errorMessage: (dto?.error_message as string) ?? null,
  }
}
