/**
 * 挑选合并真实接口 DTO（infrastructure/dto，18_挑选合并交互重设计.md §8，INT-713）。
 * 对照 api_gateway/routes/cherry_pick_bp.py + task_service/application/task/cherry_pick_service.py
 * + task_service/infrastructure/persistence/cherry_pick_repository.py 实测响应形态。
 * snake_case 唯一出现层；经 adapters/dto/cherry-pick-adapter.ts 转 camelCase Domain。
 * INT-577 §11-2/§11-5 落地后（INT-762 审计逐条对位）：候选行已返 case_name/device_name/
 * api_name/result_type/algorithm_type；合并清单快照已返 source_result_type。缺名时后端返回
 * case_id 兜底（case_name）或 null（device_name/api_name），前端按设计降级展示
 * （§3.7.1「用例不可用/设备不可用/API不可用 {前 8 位 id}…」），不写兼容层。
 * INT-1497 §11-7 落地后：候选行另返 tags/group_id/group_name/duration/rounds（用例域真名），
 * 用例层组织（分组视图/标签视图）与 compact 用例卡直接消费。
 * INT-1693 落地后：cart_get 逐行同样补 tags/group_id/group_name（与候选行同名同口径），
 * 合并清单/复核的用例层组织（用例视图顶层、任务视图用例子模式、设备/结果类型视图 caseOrg）出真名。
 */
import type { TaskReportsDto } from '@/infrastructure/dto/task.dto'

/** 候选行（GET /tasks/cherry-picks/candidates，list_candidates 实测） */
export interface CherryPickCandidateDto {
  result_id: number
  task_id: number
  task_name: string
  task_status: string
  case_id: string
  /** §11-2：用例名（缺名时后端兜底返回 case_id 原文，adapter 判等降级） */
  case_name: string | null
  /** INT-1497 §11-7：用例标签名（用例域 tags 真名；缺省 null/[] → 未设置标签兜底桶） */
  tags: string[] | null
  /** INT-1497 §11-7：用例分组 id（缺省 null → 未分组兜底桶） */
  group_id: string | null
  /** INT-1497 §11-7：用例分组名（缺名时分组视图以 group_id 兜底） */
  group_name: string | null
  /** INT-1497 §11-7：用例时长（秒） */
  duration: number | null
  /** INT-1497 §11-7：用例轮次 */
  rounds: number | null
  device_id: number | null
  /** §11-2：设备名（TestResult 归属二选一，缺省 null） */
  device_name: string | null
  api_id: number | null
  /** §11-2：API 名（缺省 null） */
  api_name: string | null
  /** §11-2：result_type（result_data 内解析，缺省 'default'；前端 PENDING 口径兜底空串） */
  result_type: string | null
  algorithm_type: string | null
  execution_status: string
  /** 结果级已评估（评估维度行存在性，_evaluated_result_ids 批量解析） */
  evaluated: boolean
  created_at: string | null
}

/** 可挑选任务行（GET /tasks/cherry-picks/pickable-tasks，INT-1496 §8.1 实测响应）
 *  - `execution_status` 是**任务**执行状态（completed/failed/stopped），不是结果级状态
 *  - `pickable_count` 是该任务可挑结果行数（excluded=0），与 candidates 同口径
 *  - `created_at` 是**任务**创建时间（ISO 8601），不是首条结果时间
 */
export interface PickableTaskDto {
  id: number
  name: string
  execution_status: string
  pickable_count: number
  created_at: string | null
}

/** 可挑选任务分页（`total` 不受分页影响） */
export interface PickableTaskPageDto {
  items: PickableTaskDto[]
  total: number
  page: number
  per_page: number
}

/* ============================================================
 * 阶段 2 候选树（GET /tasks/cherry-picks/candidates/tree，设计文档 §8.2）
 * 网关只透传信封；聚合与 result_ids 由 task_service 仓储单条 SQL 完成。
 * ============================================================ */

/** meta.tasks（去重表，任务节点命名） */
export interface CherryPickTreeTaskMetaDto {
  task_id: number
  task_name: string
  task_status: string
}

/** meta.cases（去重表，用例节点命名与用例卡元信息；缺名时 case_name === case_id） */
export interface CherryPickTreeCaseMetaDto {
  case_id: string
  case_name: string | null
  algorithm_type: string | null
  tags: string[] | null
  group_id: string | null
  group_name: string | null
  duration: number | null
  rounds: number | null
}

/** meta.devices（去重表；设备已软删时 device_name = null） */
export interface CherryPickTreeDeviceMetaDto {
  device_id: number
  device_name: string | null
}

/** meta.apis（去重表；可挑范围无 API 维度结果时为空） */
export interface CherryPickTreeApiMetaDto {
  api_id: number
  api_name: string | null
}

/** 节点状态汇总（tree 各节点下发；count=1 即该条结果的状态） */
export interface CherryPickTreeSummaryFieldsDto {
  /** 结果级执行状态分布（completed/failed/stopped/skipped） */
  execution_status_counts?: {
    completed: number
    failed: number
    stopped: number
    skipped: number
  }
  /** 已评估结果数（评估域存在性口径） */
  evaluated_count?: number
  /** 该节点末条结果时间（ISO 8601） */
  last_result_at?: string | null
}

/** tree[].cases[].devices[].result_types[]（每个节点带该节点全部 result_id） */
export interface CherryPickTreeResultTypeNodeDto extends CherryPickTreeSummaryFieldsDto {
  result_type: string
  count: number
  result_ids: number[]
}

/** tree[].cases[].devices[]（device_id / api_id 二选一） */
export interface CherryPickTreeDeviceNodeDto extends CherryPickTreeSummaryFieldsDto {
  device_id: number | null
  api_id: number | null
  count: number
  result_types: CherryPickTreeResultTypeNodeDto[]
}

/** tree[].cases[] */
export interface CherryPickTreeCaseNodeDto extends CherryPickTreeSummaryFieldsDto {
  case_id: string
  count: number
  devices: CherryPickTreeDeviceNodeDto[]
}

/** tree[] */
export interface CherryPickTreeTaskNodeDto extends CherryPickTreeSummaryFieldsDto {
  task_id: number
  count: number
  cases: CherryPickTreeCaseNodeDto[]
}

/** 候选树响应 data */
export interface CherryPickCandidateTreeDto {
  total: number
  task_count: number
  meta: {
    tasks: CherryPickTreeTaskMetaDto[]
    cases: CherryPickTreeCaseMetaDto[]
    devices: CherryPickTreeDeviceMetaDto[]
    apis: CherryPickTreeApiMetaDto[]
  }
  tree: CherryPickTreeTaskNodeDto[]
}

/** 服务端全量选择响应（POST /tasks/cherry-picks/candidates/select-all） */
export interface CherryPickSelectAllDto {
  result_ids: number[]
}

/** 合并清单条目快照（cherry_pick_repository._cart_item_to_dict + cart_get invalid 标注） */
export interface CherryPickCartItemDto {
  item_id: number
  result_id: number
  source_task_id: number
  source_task_name: string | null
  source_case_id: string | null
  source_device_id: number | null
  source_api_id: number | null
  /** INT-577 §11-5：cart_get 逐行 case_names 装饰的来源用例名（缺名 null → 前端「用例不可用」降级） */
  source_case_name: string | null
  /** INT-577 §11-5：cart_get 逐行 device_names 装饰的来源设备名（缺名 null → 设备 map 兜底） */
  source_device_name: string | null
  /** INT-577 §11-5：来源 API 名（后端 cart_get 未逐行装饰，缺省 undefined → adapter 经 api map 兜底） */
  source_api_name: string | null
  /** §11-5：合并清单快照 source_result_type（历史条目缺省 null → result_type 级折叠「结果类型待补充」） */
  source_result_type: string | null
  /** INT-1693 §11-7：用例标签名（与候选行同口径；缺省 null/[] → 「未设置标签」兜底桶） */
  tags?: string[] | null
  /** INT-1693 §11-7：用例分组 id（缺省 null → 「未分组」兜底桶） */
  group_id?: string | null
  /** INT-1693 §11-7：用例分组名（缺名时分组视图以 group_id 兜底） */
  group_name?: string | null
  execution_status: string
  created_at: string | null
  /** 源结果已删除标注（cart_get 逐行 _results_exist 判定） */
  invalid: boolean
}

/** 合并清单分组（cart_get 按来源任务分组返回） */
export interface CherryPickCartGroupDto {
  source_task_id: number
  source_task_name: string | null
  items: CherryPickCartItemDto[]
}

/** 合并清单读（GET /tasks/cherry-picks/cart） */
export interface CherryPickCartDto {
  groups: CherryPickCartGroupDto[]
  total: number
  invalid_item_ids: number[]
}

/** 挑选集列表项（sets_list → {items: [...]}） */
export interface CherryPickSetListItemDto {
  set_id: number
  name: string
  description: string | null
  item_count: number
  created_at: string | null
}

/** 另存挑选集结果（cart_save_as_set → {set_id, name, item_count}） */
export interface CherryPickSaveSetResultDto {
  set_id: number
  name: string
  item_count: number
}

/** 复核摘要（POST /tasks/cherry-picks/preview，preview() 实测） */
export interface CherryPickPreviewDto {
  total_results: number
  invalid_result_ids: number[]
  source_task_count: number
  source_task_ids: number[]
  device_ids: number[]
  device_names: (string | null)[]
  case_count: number
  execution_status_counts: Record<string, number>
  /** 同设备同用例多来源组（preview 返回 [{device_id, case_id, count}]，前端展示组数） */
  duplicates: { device_id: number | null; case_id: string | null; count: number }[]
}

/** 加购结果（cart_add → {added, missing, duplicated}） */
export interface CherryPickAddResultDto {
  added: number[]
  missing: number[]
  duplicated: number[]
}

/** 移除/清空结果（cart_remove/cart_clear → {removed}） */
export interface CherryPickRemoveResultDto {
  removed: number
}

/** 恢复挑选集进合并清单（set_to_cart → cart_add 同构） */
export interface CherryPickRestoreResultDto {
  added: number[]
  missing: number[]
  duplicated: number[]
}

/** 确认合并 merge（checkout_merge → {task_id, result_count}） */
export interface CherryPickMergeResultDto {
  task_id: number
  result_count: number
}

/** 确认合并 reexecute（checkout_reexecute → {task_id, case_count, started}） */
export interface CherryPickReexecuteResultDto {
  task_id: number
  case_count: number
  started: boolean
}

/** 确认合并 reevaluate（checkout_reevaluate → {submitted_task_ids, failed, cleared}） */
export interface CherryPickReevaluateResultDto {
  submitted_task_ids: number[]
  failed: { task_id: number; message: string }[]
  cleared: boolean
}

/* ============================================================
 * 统一合并容器（§11-1 落地前客户端双查询合并）
 * 数据源：GET /tasks?merged=true ∪ GET /tasks?cherry_pick=true（task_read_model 实测）
 * ============================================================ */

/** 合并容器来源任务简报（TaskSourceBrief；cherry-pick 容器 read model 未填 → 溯源端点补） */
export interface TaskSourceBriefDto {
  id: number
  name: string
  status: string | null
  total_cases: number | null
  completed_cases: number | null
  failed_cases: number | null
  created_at: string | null
}

/** 任务列表容器行（合并容器映射用字段子集；tasks list 实测） */
export interface TaskContainerItemDto {
  id: number
  name: string
  description: string | null
  status: string
  execution_status: string
  evaluation_status: string
  total_cases: number | null
  /** 容器用例数（§5.5.4 列表「部分失败」映射的 f/c 分母；tasks list 实测返回） */
  case_count?: number | null
  /** 失败用例数（§5.5.4 列表「部分失败」映射的分子；tasks list 实测返回） */
  failed_cases?: number | null
  created_at: string | null
  is_favorite: boolean
  /** 收藏全局可见：收藏该容器的所有用户 ID（GET /tasks 列表已下发；is_favorite 是任一用户收藏） */
  favorite_user_ids?: number[]
  is_cherry_pick: boolean
  /** 容器报告摘要（tasks list 同 TaskListItemDto.reports；「查看报告」跳转数据源） */
  reports: TaskReportsDto | null
  /** 后端列表 read model 的容器计数（INT-577）：来源任务数 / 来源结果数（结果挑选容器真实口径） */
  source_task_count?: number | null
  source_result_count?: number | null
  /** 合并方式（whole / picked / both；列表 read model 有，详情接口无） */
  merge_type?: string | null
  source_tasks: TaskSourceBriefDto[]
  devices: { id: number; name: string; status: string }[]
  apis: { id: number; name: string; status: string }[]
}

/** 任务列表分页信封（tasks list / testcases list 统一形态） */
export interface TaskListPageDto<T> {
  items: T[]
  total: number
  page: number
  per_page: number
  pages: number
}

/** 挑选溯源（GET /tasks/{id}/cherry-pick-source，source_trace() 实测） */
export interface CherryPickSourceTraceDto {
  task_id: number
  is_cherry_pick: boolean
  total: number
  groups: {
    source_task_id: number
    source_task_name: string | null
    /** §11-8 FEAT 落地后返回；当前实测缺省 undefined */
    source_task_status?: string | null
    results: {
      result_id: number
      source_task_id: number
      source_task_name: string | null
      source_case_id: string | null
      source_device_id: number | null
      source_api_id: number | null
      missing: boolean
      /** §11-8 FEAT 落地后返回；当前实测缺省 undefined（前端按 §5.5.4 降级口径先落） */
      result_type?: string | null
      execution_status?: string | null
      evaluated?: boolean | null
      case_name?: string | null
      device_name?: string | null
      api_name?: string | null
      /** 源结果创建时间（§11-8 FEAT 落地后返回；当前实测缺省 undefined） */
      result_created_at?: string | null
      /** 关系行创建时间（= 并入容器的时间，**不是**源结果时间；前端不消费，勿映射为结果时间） */
      created_at?: string | null
    }[]
  }[]
}

/** 测试设备（GET /test-devices，设备名装饰源） */
export interface TestDeviceBriefDto {
  id: number
  name: string
}

/** 测试 API（GET /apis，API 名装饰源） */
export interface TestApiBriefDto {
  id: number
  name: string
}

/** 测试用例（GET /testcases 分页，用例名装饰源） */
export interface TestCaseBriefDto {
  id: string
  name: string
}
