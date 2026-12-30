/**
 * 任务域真实接口 DTO（infrastructure/dto 层——snake_case 唯一出现层；09_任务域.md §10）。
 * 形态对照 api_gateway/schemas/task.py TaskListItem/TaskDetailData、published_task.py
 * PublishedTaskItem、log.py LogEntry 实测契约（Vue 侧 INT-623 已比对；本卡接线 React 侧）。
 * domain/models/task.ts 任务域模型为 camelCase 领域对象；snake_case↔camelCase 转换
 * 只在 adapters/dto/task-adapter.ts 完成（INT-2239）。
 */

/** 分页信封（common.py PaginatedData，task_bp/published_task_bp 列表响应统一形态） */
export interface PaginatedDto<T> {
  items: T[]
  total: number
  page: number
  per_page: number
  pages: number
}

/** 任务列表项 DTO（task.py TaskListItem 实测） */
export interface TaskListItemDto {
  id: number
  name: string
  description: string | null
  status: string
  execution_status: string | null
  evaluation_status: string | null
  device_types: string[]
  config: Record<string, unknown>
  algorithm_type: string | null
  algorithm_params: Record<string, unknown> | null
  started_at: string | null
  completed_at: string | null
  /** 列表时间预估（task.py TaskListItem）：预计总时长 / 预计完成时间（东八区墙钟展示串） */
  expected_total_time?: string | null
  expected_complete_time?: string | null
  total_cases: number | null
  case_count: number | null
  device_count: number | null
  completed_cases: number | null
  failed_cases: number | null
  /** 列表进度：执行失败 / 评估失败按用例口径拆分（与用例列表筛选一致） */
  execution_failed_cases?: number | null
  evaluation_failed_cases?: number | null
  /** 列表 hover 全量口径：执行中 / 评估中 / 排队中用例数 */
  running_cases?: number | null
  evaluating_cases?: number | null
  queued_cases?: number | null
  tags: string[]
  created_at: string | null
  updated_at: string | null
  is_favorite: boolean | null
  /** 收藏全局可见：收藏该任务的所有用户 ID */
  favorite_user_ids?: number[]
  /** INT-339：挑选合并容器标记（专有关系表存在性判定，§5.4） */
  is_cherry_pick?: boolean | null
  /** INT-577：合并方式（whole=整任务合并 / picked=结果挑选；普通任务后端省略该键） */
  merge_type?: string | null
  /** INT-577：容器来源任务数 / 来源结果数（普通任务省略） */
  source_task_count?: number | null
  source_result_count?: number | null
  deleted: boolean | null
  deleted_at: string | null
  deleted_by_user_id: number | null
  /** 创建人 / 更新人用户 id（task.py TaskListItem；姓名由前端按需解析） */
  created_by_user_id?: number | null
  updated_by_user_id?: number | null
  reports: TaskReportsDto | null
  devices: TaskDeviceBriefDto[]
  apis: TaskApiBriefDto[]
  source_tasks: TaskSourceBriefDto[]
}

export interface TaskReportItemDto {
  id: number
  name: string | null
  status: string | null
  type: string | null
  created_at: string | null
}

export interface TaskReportsDto {
  count: number
  reports: TaskReportItemDto[]
}

export interface TaskDeviceBriefDto {
  id: number
  name: string
  status: string | null
  model: string | null
}

export interface TaskApiBriefDto {
  id: number
  name: string
  status: string | null
}

export interface TaskSourceBriefDto {
  id: number
  name: string
  status: string | null
  total_cases: number | null
  completed_cases: number | null
  failed_cases: number | null
  created_at: string | null
}

/** 任务详情 DTO（task.py TaskDetailData 实测；与 domain TaskDetailData 同构） */
export interface TaskDetailDto {
  id: number
  name: string
  description: string | null
  status: string
  execution_status: string | null
  evaluation_status: string | null
  device_types: string[]
  config: Record<string, unknown>
  algorithm_type: string | null
  algorithm_params: Record<string, unknown> | null
  started_at: string | null
  completed_at: string | null
  expected_total_time: string | null
  expected_complete_time: string | null
  used_time: string | null
  total_cases: number | null
  case_count: number | null
  device_count: number | null
  completed_cases: number | null
  failed_cases: number | null
  tags: string[]
  cases: TaskCaseBriefDto[]
  devices: TaskDeviceBriefDto[]
  apis: TaskApiBriefDto[]
  /** INT-734/755：任务级已复核结果计数（上游可缺省 → 容错 0；TaskDetailData.review_count，§5.7 硬确认层数据源） */
  review_count?: number | null
  created_at: string | null
  updated_at: string | null
  /** INT-2446：创建人用户 id（TaskDetailData.created_by_user_id；接口不返回姓名，显示名另查用户详情） */
  created_by_user_id?: number | null
}

export interface TaskCaseBriefDto {
  case_id: string
  name: string
  status: string | null
  execution_status: string | null
  evaluation_status: string | null
  started_at: string | null
  completed_at: string | null
  duration: number | null
  /** 用例真实轮次数（后端取 test_cases.config.rounds 长度，缺省 1） */
  rounds_count?: number | null
  error_message: string | null
  group_name: string | null
  tags: string[]
  evaluation_dimensions: Array<{ id: number | string; name: string }>
  /** 本任务用例的结果类型（重评估结果类型勾选候选集，如 real-time/non-real-time；可缺省） */
  result_types?: string[]
  /** INT-734/755：该用例下是否存在人工复核结果（上游可缺省 → 容错 false） */
  reviewed?: boolean | null
  /** 用例级执行目标数 + 目标明细（后端按用例合并，执行行不再重复出条） */
  target_count?: number | null
  targets?: TaskCaseTargetDto[]
}

/** 用例执行目标 DTO（task.py TaskCase 行级：API 行 device_id 即 apis.id） */
export interface TaskCaseTargetDto {
  task_case_id: number
  target_type?: 'api' | 'device' | null
  device_type?: string | null
  device_id?: string | null
  api_id?: number | null
  target_name?: string | null
  status: string | null
  execution_status: string | null
  evaluation_status: string | null
  started_at: string | null
  completed_at: string | null
  duration: number | null
  error_message: string | null
}

/** 任务域统计 DTO（task.py TaskDomainStatsData；与 domain TaskDomainStats 同构） */
export interface TaskDomainStatsDto {
  total: number
  deleted_total: number
  status_counts: Record<string, number>
  type_counts: Record<string, number>
  trend: Array<{ key: string; count: number }>
  granularity: string
}

/** 已发布任务列表项 DTO（published_task.py PublishedTaskItem 实测） */
export interface PublishedTaskItemDto {
  id: number
  source_task_id: number | null
  name: string
  description: string | null
  type: 'api' | 'e2e' | null
  algorithm_type: string | null
  status: string
  benchmark: boolean
  version: number
  is_current: boolean
  version_count: number | null
  published_by: string | null
  published_at: string | null
  archived_at: string | null
  created_at: string | null
  /** 已发布任务创建人用户 id（published_task.py PublishedTaskItem；姓名前端按需解析） */
  created_by_user_id?: number | null
}

/** 已发布任务执行记录 DTO（published_task.py PublishedTaskExecutionItem 实测） */
export interface PublishedTaskExecutionDto {
  task_id: number
  task_name: string
  version: number
  status: string
  total_cases: number
  completed_cases: number
  created_at: string | null
  completed_at: string | null
}

/** 已发布任务执行结果 DTO（published_task.py PublishedTaskExecuteData 实测；POST execute 响应） */
export interface PublishedTaskExecuteResultDto {
  task_id: number
  task_name: string
  published_task_id: number
  published_task_version: number
}

/** 已发布任务详情 DTO（published_task.py PublishedTaskDetailData 实测；GET /published-tasks/{id}） */
export interface PublishedTaskDetailDto {
  id: number
  task_group_id: number | null
  source_task_id: number | null
  name: string
  description: string | null
  status: string
  benchmark: boolean
  version: number
  is_current: boolean
  snapshot_config: Record<string, unknown>
  has_task_snapshot: boolean
  publish_reason: string | null
  published_by: string | null
  published_at: string | null
  archived_by: string | null
  archived_at: string | null
  source_task_name: string | null
  source_task_status: string | null
  source_task_total_cases: number | null
  source_task_completed_cases: number | null
  report_snapshot: Record<string, unknown> | null
  has_report_snapshot: boolean
  versions: PublishedTaskItemDto[]
  execution_history: PublishedTaskExecutionDto[]
}

/** 日志行 DTO（log.py LogEntry 实测；GET /logs?task_id= 任务日志数据源） */
export interface TaskLogEntryDto {
  id: number
  /** LogEntry.time（MM-DD HH:mm:ss.mmm 字符串） */
  time: string | null
  level: string
  content: string | null
  module: string | null
  category: string | null
  source: string | null
  task_id: number | null
  test_case_id: string | null
}

/** 重新执行响应 DTO（task_bp.retry 实测；POST /tasks/{id}/retry） */
export interface TaskRetryResultDto {
  task_id: string | number
  status: string
}

/** 重新评估响应 DTO（evaluation_bp.reevaluate 实测；POST /evaluation/task/reevaluate） */
export interface TaskReevaluateResultDto {
  total_cases: number
  queued_cases: number
  reextracted_cases: number
  message: string
}
