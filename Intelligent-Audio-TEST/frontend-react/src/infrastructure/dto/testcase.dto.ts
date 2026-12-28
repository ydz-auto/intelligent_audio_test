/**
 * 测试用例 DTO（infrastructure/dto 层——snake_case 唯一出现层；10_测试执行.md §9）。
 * 形态对照 api_gateway/schemas/testcase.py TestCaseListItem/TestCaseDimensionBrief 实测逐字段。
 */

/** POST /testcases 列表项（testcase.py TestCaseListItem；选择场景所需子集） */
export interface TestCaseListItemDto {
  id: string
  name: string
  description: string | null
  group_id: string | null
  group_name: string | null
  tags: string[]
  algorithm_type: string | null
  total_duration: number | null
  /** INT-141 收藏 / 回收站（对照 Vue TestCaseDto 同款可选；mock/partial 源兼容） */
  created_at?: string | null
  updated_at?: string | null
  is_favorite?: boolean | null
  deleted?: boolean | null
  deleted_at?: string | null
  deleted_by_user_id?: number | null
  /** 创建人 / 更新人用户 id（testcase.py TestCaseListItem；姓名由前端按需解析） */
  created_by_user_id?: number | null
  updated_by_user_id?: number | null
  config: {
    rounds: Array<Record<string, unknown>> | null
    dimensions: Array<{ id: number; name: string; weight: number | null; device_type: string | null }>
  }
  /**
   * 算法参数独立列（test_cases.algorithm_params；按轮分组
   * [{round_number, params:[{field_code, field_value}]}]，编辑回填/保存原样透传）
   */
  algorithm_params?: unknown
  /** 参考参数独立列（test_cases.reference_params；按轮分组 [{round_number, reference_params_path}]） */
  reference_params?: unknown
  /** 用例版本化字段 */
  current_revision_no?: number | null
  current_version_id?: string | null
  current_version_name?: string | null
  has_unversioned_changes?: boolean | null
}

/** 用例显式版本 DTO */
export interface TestCaseVersionDto {
  id: string
  test_case_id?: string
  version_name: string
  revision_no: number
  note?: string | null
  created_by_user_id?: number | null
  created_at?: string | null
  is_current?: boolean
  snapshot?: Record<string, unknown> | null
}

export interface TestCaseVersionListDto {
  items?: TestCaseVersionDto[]
  total?: number
  current_version_id?: string | null
  current_version_name?: string | null
  current_revision_no?: number | null
  has_unversioned_changes?: boolean
}

export interface TestCaseVersionDiffDto {
  from?: { id?: string; version_name?: string | null; revision_no?: number | null }
  to?: { id?: string; version_name?: string | null; revision_no?: number | null }
  changes?: Array<{ path?: string; before?: unknown; after?: unknown }>
  has_changes?: boolean
}

export interface TestCaseRevisionDto {
  id: number
  test_case_id?: string
  revision_no: number
  change_type?: string
  change_source?: string | null
  change_note?: string | null
  batch_id?: string | null
  created_by_user_id?: number | null
  created_at?: string | null
  snapshot?: Record<string, unknown> | null
}

export interface TestCaseRevisionListDto {
  items?: TestCaseRevisionDto[]
  total?: number
  current_revision_no?: number | null
}

/** GET /testcases 列表响应（testcase.py TestCaseListData：PaginatedData 信封内 items） */
export interface TestCaseListDataDto {
  items: TestCaseListItemDto[]
  total: number
  page: number
  per_page: number
  pages: number
}

/**
 * 用例试听响应（POST /testcases/{id}/preview → testcase.py TestCasePreviewData 逐字段）。
 * frontend 模式回音频流 URL（多轮时 audio_stream_urls 连续播放），
 * backend 模式由网关经播放编排在用例配置设备上放音，仅回时长。
 */
export interface TestCasePreviewDto {
  test_case_id: string
  preview_task_id?: string | null
  status: string
  message?: string | null
  duration?: number | null
  playback_mode?: string | null
  audio_id?: number | string | null
  audio_stream_url?: string | null
  /** 多轮音频连续播放（>1 条时返回） */
  audio_stream_urls?: string[] | null
}

/** 停止用例试听响应（POST /testcases/{id}/stop_preview → TestCaseStopPreviewData） */
export interface TestCaseStopPreviewDto {
  test_case_id: string
  status: string
  message?: string | null
}

/** 导入回执·音频登记失败项（INT-2215：包内音频按 source_id 回报失败原因） */
export interface TestCaseImportAudioFailureDto {
  source_id?: string | number | null
  reason?: string | null
}

/** POST /testcases/import 响应 data（TestCaseImportResult，snake_case 回执） */
export interface TestCaseImportResultDto {
  imported_count?: number
  updated_count?: number
  skipped_count?: number
  copied_count?: number
  errors?: unknown[]
  /** 包内音频按字节新登记的条数（INT-2215；非 ZIP 包与老后端恒缺省） */
  audio_registered_count?: number
  /** 包内音频按 md5 复用目标库既有记录的条数 */
  audio_reused_count?: number
  /** 登记失败的音频（`{source_id, reason}`） */
  audio_failed?: TestCaseImportAudioFailureDto[]
  /** 已登记/复用但没有任何成功落库用例引用到的音频 id（后端要求不静默） */
  audio_orphaned_ids?: number[]
}

/**
 * 异步导出作业提交回执（INT-2312：POST /testcases/export/jobs → 202）。
 * 实测该端点**不带 success 信封**，直接回作业摘要（snake_case）。
 */
export interface TestCaseExportJobSubmitDto {
  task_id?: string
  status?: string
  total?: number | null
  created_at?: string | null
  expires_at?: string | null
  poll_after_ms?: number | null
}

/** 作业部分失败项（reason 只有 not_found / rpc_error；无权限在下游被伪装成 not_found） */
export interface TestCaseExportJobMissingDto {
  id?: string
  reason?: string | null
}

/** 作业进度（processed = 已尝试取详情条数，exported = 成功进入导出条数，两者单调不减） */
export interface TestCaseExportJobProgressDto {
  total?: number | null
  processed?: number | null
  exported?: number | null
  missing?: TestCaseExportJobMissingDto[] | null
}

/** 作业产物（download_url 为预签名直链；后端本地降级时该字段省略） */
export interface TestCaseExportJobResultDto {
  format?: string | null
  filename?: string | null
  size?: number | null
  path?: string | null
  download_url?: string | null
}

/** 作业级错误（code 为字符串枚举 EXPORT_NO_DATA / EXPORT_STORAGE_FAILED / …） */
export interface TestCaseExportJobErrorDto {
  code?: string | null
  message?: string | null
}

/** GET /testcases/export/jobs/{task_id} 响应（实测不带信封，snake_case） */
export interface TestCaseExportJobDto {
  task_id?: string
  status?: string
  phase?: string | null
  progress?: TestCaseExportJobProgressDto | null
  result?: TestCaseExportJobResultDto | null
  error?: TestCaseExportJobErrorDto | null
  total?: number | null
  created_by_user_id?: number | null
  created_at?: string | null
  started_at?: string | null
  finished_at?: string | null
  expires_at?: string | null
  poll_after_ms?: number | null
}

/** 导入预览重复项（POST /testcases/import/preview 的 duplicates[]） */
export interface TestCaseImportDuplicateDto {
  row?: number
  name?: string | null
  id?: string | number | null
  existingId?: string | number | null
  existingName?: string | null
  matchedBy?: 'id' | 'name' | null
}

/**
 * POST /testcases/import/preview 响应 data。
 * 后端 preview_result 使用 camelCase 键（totalRows/duplicates/duplicateCount…），按实测契约声明。
 */
export interface TestCaseImportPreviewDto {
  totalRows?: number
  duplicates?: TestCaseImportDuplicateDto[]
  duplicateCount?: number
  duplicateScanTruncated?: boolean
  errors?: unknown[]
  /** 包内可回导音频条数（INT-2215；仅 ZIP，其余格式与老包恒 0） */
  audioPackageCount?: number
}

/** 用例执行详情·算法结果扁平项（task_bp.py get_case_detail algorithm_results 实测；API/voice_llm 用例分节①结果摘要消费） */
export interface CaseAlgorithmResultDto {
  param_code: string
  param_type?: string | null
  label?: string | null
  round_number?: number | null
  dimension_name?: string | null
  device?: string | null
  /** 来源结果行设备 ID（多设备时据此归回设备；API 用例为空） */
  device_id?: number | null
  /** 来源结果行结果类型（realtime/final/recording/…；同设备多类型时区分） */
  result_type?: string | null
  value?: unknown
  rounds?: unknown
}

/** 评估维度配置项（GET /tasks/{id}/cases/{cid}/detail metric_configs 实测：{code,name}） */
export interface CaseMetricConfigDto {
  code: string
  name: string
  /** 维度展示单位（pass_rate/ratio/weighted_sum_ratio 等强制 '%'，其余 score_unit） */
  unit?: string
  /** 维度原始单位（score_unit） */
  score_unit?: string
  /** 聚合方式（average / pass_rate / ratio / weighted_sum_ratio / weighted_wer） */
  statistic_method?: string
  decimal_places?: number
}

/** 结果音频项（detail result_audios 实测：设备键 → [{url, filename, param_code}]） */
export interface CaseResultAudioDto {
  url?: string | null
  filename?: string | null
  param_code?: string | null
}

/** 参考/输入音频项（detail audio_list 实测；后端部分字段为 camelCase，照原样声明） */
export interface CaseAudioListItemDto {
  id: number
  filename: string
  duration?: number | null
  url?: string | null
  /** 所属轮次（1 起；camelCase 实测，snake_case 兜底） */
  roundNumber?: number | null
  round_number?: number | null
}

/** 用例级执行目标（task targets 实测：一个用例 × 多 API/设备各一行；含未执行目标） */
export interface CaseDetailTargetDto {
  task_case_id?: number
  target_type?: 'api' | 'device' | null
  device_type?: string | null
  /** 路由 id（physical=设备ID / http_api|websocket_api=api.id） */
  device_id?: string | null
  api_id?: number | null
  /** 目标展示名（后端读模型按设备/API 名称回填；缺失时前端按类型 + id 兜底） */
  target_name?: string | null
  status?: string | null
  execution_status?: string | null
  evaluation_status?: string | null
}

/** 用例执行详情（task_bp.py GET /tasks/{id}/cases/{cid}/detail 实测） */
export interface CaseDetailDto {
  test_case_id: string
  task_id: number
  /** 后端实测返回 case_name（无 name 字段）；name 留底兼容 */
  case_name: string
  name?: string
  execution_status: string
  evaluation_status: string
  /** 用例级失败原因（网关 detail 下发；执行失败且无结果行时唯一可读的原因） */
  error_message?: string | null
  duration: number | null
  score: number | null
  algorithm_type: string | null
  algorithm_results: CaseAlgorithmResultDto[]
  /**
   * 设备名列表——后端 `task_query_service` 实测按 `list(set(pr['device_name']))` 派生，
   * **字符串数组**（INT-1688 修正：此前按对象数组声明，真实响应对应元素全 undefined）。
   */
  devices: string[]
  /** 用例级执行目标（API/设备全量；未执行目标也在内 → 详情内逐目标展示） */
  targets?: CaseDetailTargetDto[]
  /** 评估维度配置（维度列顺序权威源；实测 6 项） */
  metric_configs?: CaseMetricConfigDto[]
  /**
   * 参考参数（网关侧经 report_service BuildReferenceParams 构建；INT-2088 接线）。
   * `{code: {code, type, value, segments, text, json}}`，键含 `answer@round:N` 等多轮展开。
   */
  reference_params?: Record<string, unknown>
  /**
   * 字段映射（算法 GetFullFieldMapping；`{result:[...], reference:[...]}`，
   * 项含 `param_code`/`param_type`/`label`；INT-2088 接线——参考/结果文本字段与时间轴判据）。
   */
  field_mapping?: { result?: Array<Record<string, unknown>>; reference?: Array<Record<string, unknown>> }
  /** 结果音频（设备键 → 音频项；多数用例为空，音频在 algorithm_results 的 audio_file 项里） */
  result_audios?: Record<string, CaseResultAudioDto[]>
  /** 参考/输入音频（用例音频列表；旧 Vue 走「音频时间轴」，不在结果音频区） */
  audio_list?: CaseAudioListItemDto[]
}
