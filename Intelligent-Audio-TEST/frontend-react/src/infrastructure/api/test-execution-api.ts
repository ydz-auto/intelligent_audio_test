/**
 * 测试执行域 API（infrastructure/api 层；10_测试执行.md §9）。
 * 已接线（INT-646）：全部经 client.ts 统一 fetch 封装走真实后端，端点对照
 * api_gateway/routes 实测（testcase_bp / group_bp / task_bp / execution_bp / log_bp /
 * api_bp / algorithm_bp / report_bp）：
 *   GET /testcases（TestCaseListQuery；执行选择列表，per_page=1000 全量）
 *   POST /testcases/ids（按筛选条件圈定全量 id）
 *   GET /testcases/tags（TagListData → string[]）
 *   GET /groups（GroupListData → {value,label}[]）
 *   GET /test-devices（DeviceListData；device:read）
 *   GET /apis（ApiListData；无后端门槛）
 *   POST /apis/{id}/health（api_config:read）
 *   POST/PUT/DELETE /apis、/apis/{id}（api_config:create/update/delete）
 *   POST /apis/{id}/stop-test（api_config:test）
 *   POST /tasks + POST /tasks/{id}/start（task:create/execute）
 *   POST /reports/generate-task + POST /reports/export（report:create/read）
 *   GET /tasks/{taskId}/cases/{caseId}/detail（task:read）
 *   GET /logs?task_id&test_case_id（log:read）
 *   GET /reports/{id}（report:read；15_报告域 domain 模型即后端 snake_case 同构）
 * snake_case 契约只在 infrastructure/dto/ 出现，本层与 domain 只见 camelCase。
 */
import type { CaseExecutionDetail, TaskLaunchInput } from '@/domain/models/testExecution'
import type {
  ApiConfig,
  ApiHealthCheckResult,
  ApiParsePreviewResult,
  ApiProtoSymbolTable,
} from '@/domain/models/apiConfig'
import type { Device } from '@/domain/models/device'
import type { TestCase, EvaluationDimension } from '@/domain/models/testCase'
import type { TestAlgorithmOption } from '@/domain/models/algorithm'
import type { ReportDetailData } from '@/domain/models/report'
import { request } from '@/infrastructure/api/client'
import { fetchCaseIdsByFilter } from '@/infrastructure/api/testcases-ids-api'
import {
  downloadCaseLogsByPath,
  fetchCaseLogFilesByPath,
  type CaseLogDownloadProgress,
  type CaseLogDownloadResult,
} from '@/infrastructure/api/case-logs-api'
import type { ReportLogFile } from '@/domain/models/report'
import { apiConfigFromDto, apiHealthFromDto, apiParsePreviewFromDto, apiProtoSymbolTableFromDto } from '@/infrastructure/adapters/apiConfigAdapter'
import { extractEndpointApiKeys } from '@/infrastructure/adapters/api-keys'
import { deviceFromDto } from '@/infrastructure/adapters/deviceAdapter'
import { caseDetailFromDto, testCaseFromDto } from '@/infrastructure/adapters/testCaseAdapter'
import { toCaseResultsForReview } from '@/infrastructure/adapters/reviewAdapter'
import type { CaseDetailDto, TestCaseListItemDto } from '@/infrastructure/dto/testcase.dto'
import type { CaseResultsDataDto } from '@/infrastructure/dto/review.dto'
import type { ApiHealthCheckDataDto, ApiItemDto, ApiParsePreviewDataDto, ApiProtoUploadDataDto } from '@/infrastructure/dto/apis.dto'
import type { DeviceItemDto } from '@/infrastructure/dto/device.dto'
import {
  type GroupListDataDto,
  type LogListDataDto,
  type TaskStartDataDto,
  type TestCaseTagListDataDto,
  toGroupFacetOptions,
  toLogItems,
} from '@/infrastructure/dto/test-execution.dto'

export interface TestCaseFilter {
  keyword?: string
  groupId?: string | null
  tags?: string[]
  dimensionId?: number | null
  type?: 'e2e' | 'api' | null
  algorithmType?: string | null
}

/** 用例选择列表查询参数（camelCase → snake_case；INT-193 执行口径 type 由后端派生） */
function toTestCaseQuery(filter: TestCaseFilter): Record<string, unknown> {
  return {
    keyword: filter.keyword?.trim() || undefined,
    group_id: filter.groupId || undefined,
    tag: filter.tags?.length ? filter.tags[0] : undefined,
    dimension_id: filter.dimensionId ?? undefined,
    type: filter.type ?? undefined,
    algorithm_type: filter.algorithmType || undefined,
  }
}

/** 用例列表（步骤二；GET /testcases，per_page=1000 全量拉取由前端过滤语义保留） */
export async function fetchTestCases(filter: TestCaseFilter): Promise<TestCase[]> {
  const dto = await request<{ items: TestCaseListItemDto[] }>('GET', '/testcases', undefined, {
    params: { ...toTestCaseQuery(filter), per_page: 1000 },
  })
  return (dto?.items ?? []).map(testCaseFromDto)
}

/** 算法选项（步骤一算法联动 + API 弹窗关联算法；GET /algorithm/options，algorithm:read，与评测域同端点） */
export async function fetchTestAlgorithmOptions(): Promise<TestAlgorithmOption[]> {
  const dto = await request<{ algorithms: Array<{ value: string; name: string }> }>(
    'GET',
    '/algorithm/options'
  )
  return (dto?.algorithms ?? []).map((item) => ({
    id: item.value ?? '',
    name: item.name ?? item.value ?? '',
  }))
}

/** 用例分组 facet（GET /groups，per_page=100） */
export async function fetchCaseGroups(): Promise<{ value: string; label: string }[]> {
  const dto = await request<GroupListDataDto>('GET', '/groups', undefined, {
    params: { per_page: 100 },
  })
  return toGroupFacetOptions(dto)
}

/** 标签 facet（GET /testcases/tags；TagNameListQuery 平移） */
export async function fetchCaseTags(): Promise<string[]> {
  const dto = await request<TestCaseTagListDataDto>('GET', '/testcases/tags', undefined, {
    params: { per_page: 100 },
  })
  return dto?.items ?? []
}

/** 评估维度 facet（GET /evaluation/dimensions，per_page=200；TestCaseDimensionBrief 主/子平铺） */
export async function fetchEvaluationDimensions(): Promise<EvaluationDimension[]> {
  const dto = await request<{ items: Array<{ id: number; name: string; dimension_type: string | null }> }>(
    'GET',
    '/evaluation/dimensions',
    undefined,
    { params: { per_page: 200 } }
  )
  return (dto?.items ?? []).map((item) => ({
    id: item.id,
    name: item.name ?? '',
    type: item.dimension_type ?? null,
  }))
}

/** 设备列表（步骤三；GET /test-devices，device:read） */
export async function fetchDevices(): Promise<Device[]> {
  const dto = await request<{ items: DeviceItemDto[] }>('GET', '/test-devices', undefined, {
    params: { per_page: 200 },
  })
  return (dto?.items ?? []).map(deviceFromDto)
}

/** 被测 API 列表（步骤三；GET /apis 实测无后端门槛，前端 api_config:read 判定） */
export async function fetchApis(): Promise<ApiConfig[]> {
  const dto = await request<{ items: ApiItemDto[] }>('GET', '/apis', undefined, {
    params: { per_page: 200 },
  })
  return (dto?.items ?? []).map(apiConfigFromDto)
}

/**
 * 单个被测 API（GET /apis/{id}，无后端门槛）。
 * INT-1777：API 编辑弹窗打开时以最新读侧 meta / audio_config 作合并 base
 * （列表快照可能早于别的改动，meta 后端整块 replace，用陈旧快照合并会丢未知键）。
 */
export async function fetchApi(apiId: number): Promise<ApiConfig> {
  const dto = await request<ApiItemDto>('GET', `/apis/${apiId}`)
  return apiConfigFromDto(dto)
}

/** API 连接测试（§5.4；POST /apis/{id}/health，api_config:test） */
export async function fetchApiHealth(apiId: number): Promise<ApiHealthCheckResult> {
  const dto = await request<ApiHealthCheckDataDto>('POST', `/apis/${apiId}/health`)
  return apiHealthFromDto({ ...(dto ?? {}), id: dto?.id ?? apiId })
}

/**
 * 协议文件上传（A3 / INT-1791 §4.3；`POST /apis/proto`，multipart，api_config:create）。
 *
 * // 待接线：端点由 INT-1952 交付（`agent/d/int-1952 @ f708e2bd2`），**尚未合入
 * // origin/V9.7.31、未部署** —— 调用在部署前会 404；UI 侧明示「尚未上线」，
 * // 且绝不回填假 object_key（§4.3 硬要求）。
 */
export async function uploadApiProto(file: File): Promise<ApiProtoSymbolTable> {
  const form = new FormData()
  form.append('file', file)
  const dto = await request<ApiProtoUploadDataDto>('POST', '/apis/proto', form)
  return apiProtoSymbolTableFromDto(dto ?? ({} as ApiProtoUploadDataDto))
}

/** 响应解析预览入参（camelCase → 下面的 snake_case 请求体，只在本层转换） */
export interface ApiParsePreviewInput {
  /** 样例响应：JSON 对象 / 数组，或厂商原始文本（后端按原样处理） */
  sampleResponse: unknown
  /** 与 meta.result_parser 同形；非法 JSON 由调用方先拦截 */
  resultParser?: Record<string, unknown>
}

/**
 * 响应解析预览（INT-1772；`POST /apis/parse-preview`，api_config:read）。
 * 纯函数端点：不读库、不发外部请求、无副作用；A3 首次在 React 侧接上（§二.4）。
 * 负责人 2026-10-31：6 个 `*_mapping` 不再由 UI 提供，请求体只带 result_parser。
 */
export async function parseApiResponsePreview(
  input: ApiParsePreviewInput
): Promise<ApiParsePreviewResult> {
  const body: Record<string, unknown> = { sample_response: input.sampleResponse }
  if (input.resultParser !== undefined) body.result_parser = input.resultParser
  const dto = await request<ApiParsePreviewDataDto>('POST', '/apis/parse-preview', body)
  return apiParsePreviewFromDto(dto ?? ({} as ApiParsePreviewDataDto))
}

/** 报告详情（步骤五嵌入式装配；GET /reports/{id}；15_报告域 domain 模型即后端 snake_case 同构） */
export async function fetchFlowReport(reportId: number): Promise<ReportDetailData> {
  const data = await request<ReportDetailData>('GET', `/reports/${reportId}`)
  return data
}

/** 创建任务（步骤三开始测试；POST /tasks，task:create；filter-all 口径显性化；INT-1115 2026-10-21 携带逐目标 target_modes，废弃全局 execution_mode/serial_first；INT-1433 2026-10-23 展开 case_devices 混选） */
export async function createTask(input: TaskLaunchInput): Promise<{ id: number }> {
  const caseIds = input.filterAllMode
    // filter-all：按启动时当前筛选条件全量圈定（INT-646 代码审计 P2——不再是仅算法维度；
    // INT-1544：caseFilter 由步骤一持续同步进 case-selection store，键与 ids 端点一致）
    ? (
        await fetchCaseIdsByFilter({
          ...(input.caseFilter ?? {}),
          algorithmType: input.caseFilter?.algorithmType ?? input.algorithmType ?? undefined,
        })
      ).ids
    : input.testCaseIds
  // INT-1433：逐目标设备类型分配 → case_devices（所选用例 × 选中目标展开；后端按
  // (case_id, device_type, device_id) 落多条 TaskCase——websocket_api Realtime 路由可达
  // + API/设备混跑，同一用例在多个目标间执行）。空数组 = 不携带（旧派生口径零回归）。
  const caseDevices = (input.targetDeviceAssignments ?? []).flatMap((assignment) =>
    caseIds.map((caseId) => ({
      case_id: caseId,
      device_type: assignment.deviceType,
      device_id: assignment.deviceId,
    }))
  )
  const assignments = input.targetDeviceAssignments ?? []
  const hasPhysicalTarget = assignments.length > 0
    ? assignments.some((assignment) => assignment.deviceType === 'physical')
    : input.deviceIds.length > 0
  const selectedDeviceIdSet = new Set(input.deviceIds.map(String))
  const deviceAudioModesConfig = hasPhysicalTarget && input.deviceAudioModes
    ? Object.fromEntries(
        Object.entries(input.deviceAudioModes)
          .filter(([deviceId]) => selectedDeviceIdSet.has(deviceId))
          .map(([deviceId, mode]) => [
            deviceId,
            {
              audio_delivery: mode.audioDelivery,
              mix_mode: mode.mixMode,
            },
          ])
      )
    : undefined
  const body: Record<string, unknown> = {
    name: input.name,
    algorithm_type: input.algorithmType || undefined,
    case_ids: caseIds,
    device_ids: input.deviceIds,
    api_ids: input.apiIds,
    // INT-1115 逐目标模式契约（2026-10-21 裁定）：列表顺序=选中顺序=串行链顺序，
    // 恰好覆盖全部选中目标一次；缺省/空数组=全目标并行（零回归）。
    // 全局 execution_mode/serial_first 已废弃（提交旧字段一律 422）。
    target_modes: (input.targetModes ?? []).map((item) => ({
      target_type: item.targetType,
      target_id: item.targetId,
      mode: item.mode,
    })),
    // INT-1433：用例级目标分配（TaskCaseDeviceAssignment 契约）；空 = 不携带
    case_devices: caseDevices.length > 0 ? caseDevices : undefined,
    config: {
      rounds: input.params.rounds,
      timeout: input.params.timeout,
      retries: input.params.retries,
      concurrent_tasks: input.params.concurrency,
      // 任务级音频投递/混音方式（仅物理设备用例生效；API 用例走自身渲染链路，不携带）
      ...(hasPhysicalTarget
        ? {
            audio_delivery: input.params.audioDelivery,
            mix_mode: input.params.mixMode,
          }
        : {}),
      // 逐设备覆盖（仅所选物理设备；未列出的设备沿用任务级默认）
      ...(deviceAudioModesConfig && Object.keys(deviceAudioModesConfig).length > 0
        ? { device_audio_modes: deviceAudioModesConfig }
        : {}),
      network: input.params.network,
      report_template: input.params.reportTemplate,
      include_charts: input.params.includeCharts,
      include_detailed_logs: input.params.includeDetailedLogs,
      include_reference_params: input.params.includeReferenceParams,
      // LLM 分析选择（未启用不携带；后端按 AnalysisItem 严格校验）
      ...(input.params.analysis?.enabled
        ? {
            analysis: {
              enabled: true,
              items: {
                case_execution: input.params.analysis.items.caseExecution,
                case_evaluation: input.params.analysis.items.caseEvaluation,
                task_summary: input.params.analysis.items.taskSummary,
              },
              only_abnormal_cases: input.params.analysis.onlyAbnormalCases,
            },
          }
        : {}),
    },
  }
  const dto = await request<{ id: number }>('POST', '/tasks', body)
  return { id: dto?.id ?? 0 }
}

/** 启动任务（POST /tasks/{id}/start，task:execute） */
export async function startTask(taskId: number): Promise<void> {
  await request<TaskStartDataDto>('POST', `/tasks/${taskId}/start`)
}

/** 报告生成（步骤五；POST /reports/generate-task，report:create） */
export async function generateTaskReport(
  taskId: number
): Promise<{ reportId: number; status: string }> {
  const dto = await request<{ report_id: number; status: string }>(
    'POST',
    '/reports/generate-task',
    { task_id: taskId }
  )
  return { reportId: dto?.report_id ?? 0, status: dto?.status ?? 'generated' }
}

/** 报告导出（步骤五；POST /reports/export，report:read，format csv/excel/pdf/html；blob 下载） */
export async function exportReport(
  reportIds: number[],
  format: string
): Promise<{ filename: string }> {
  const blob = await request<Blob>('POST', '/reports/export', { ids: reportIds, format }, {
    responseType: 'blob',
  })
  const filename = `report-${reportIds[0]}.${format}`
  triggerBlobDownload(blob, filename)
  return { filename }
}

/**
 * 用例执行详情（§5.2；GET /tasks/{taskId}/cases/{caseId}/detail + /results，task:read）。
 * INT-1688：detail 只给设备**名字**与维度配置，维度值在 /results 结果行的 dimensions 里，
 * 故两请求并行取回后一并交给适配器组合（旧 Vue TestCaseDetailModal fetchDetail 同口径）。
 */
export async function fetchCaseExecutionDetail(
  taskId: number,
  caseId: string
): Promise<CaseExecutionDetail> {
  const [dto, resultsDto] = await Promise.all([
    request<CaseDetailDto>('GET', `/tasks/${taskId}/cases/${caseId}/detail`),
    request<CaseResultsDataDto>('GET', `/tasks/${taskId}/cases/${caseId}/results`),
  ])
  return caseDetailFromDto(
    dto ?? ({} as CaseDetailDto),
    toCaseResultsForReview(resultsDto ?? ({} as CaseResultsDataDto)).results
  )
}

/** 用例日志（§5.2 日志分页；GET /logs?task_id&test_case_id，log:read） */
export async function fetchCaseLogs(
  taskId: number,
  caseId: string,
  page: number
): Promise<{ items: Array<{ id: number; timestamp: string; level: 'info' | 'warn' | 'error'; message: string }>; total: number; page: number }> {
  const dto = await request<LogListDataDto>('GET', '/logs', undefined, {
    params: { task_id: taskId, test_case_id: caseId, page, per_page: 100 },
  })
  return toLogItems(dto)
}

/** 任务用例日志文件列表（任务执行详情「下载日志」文件选择弹窗；与报告入口同一套逻辑名） */
export async function fetchTaskCaseLogFiles(
  taskId: number,
  caseId: string
): Promise<ReportLogFile[]> {
  return fetchCaseLogFilesByPath(`/tasks/${taskId}/cases/${caseId}/logs`)
}

/** 下载任务用例日志 ZIP（?files= 按选，缺省整包；流式进度上报） */
export async function downloadTaskCaseLogs(
  taskId: number,
  caseId: string,
  files?: string[],
  onProgress?: (progress: CaseLogDownloadProgress) => void
): Promise<CaseLogDownloadResult> {
  return downloadCaseLogsByPath(
    `/tasks/${taskId}/cases/${caseId}/logs/download`,
    files,
    onProgress
  )
}

/** 新增/更新 API（§5.3；POST/PUT /apis，api_config:create/update；camelCase→snake_case 本层收敛） */
export async function saveApi(
  input: Partial<ApiConfig> & { name: string }
): Promise<{ id: number }> {
  const body = toApiInputDto(input)
  if (input.id != null) {
    await request('PUT', `/apis/${input.id}`, body)
    return { id: input.id }
  }
  const dto = await request<{ id: number }>('POST', '/apis', body)
  return { id: dto?.id ?? 0 }
}

/** 删除 API（DELETE /apis/{id}；api_config:delete） */
export async function deleteApi(apiId: number): Promise<void> {
  await request('DELETE', `/apis/${apiId}`)
}

/** API 停止测试（POST /apis/{id}/stop-test，api_config:test） */
export async function stopApiTest(apiId: number): Promise<void> {
  await request('POST', `/apis/${apiId}/stop-test`)
}

/** Partial<ApiConfig>（camelCase）→ ApiCreateInput/ApiUpdateInput 请求体 */
function toApiInputDto(input: Partial<ApiConfig> & { name: string }): Record<string, unknown> {
  const result: Record<string, unknown> = { name: input.name }
  if (input.vendor !== undefined) result.vendor = input.vendor
  if (input.description !== undefined) result.description = input.description
  if (input.algorithmType !== undefined) result.algorithm_type = input.algorithmType
  if (input.defaultMaxProcess !== undefined) result.default_max_process = input.defaultMaxProcess
  if (input.defaultMaxTimeout !== undefined) result.default_max_timeout = input.defaultMaxTimeout
  if (input.defaultMaxAudioDuration !== undefined) result.default_max_audio_duration = input.defaultMaxAudioDuration
  if (input.status !== undefined) result.status = input.status
  if (input.endpoints !== undefined) {
    result.endpoints = input.endpoints.map((endpoint) => {
      const dto: Record<string, unknown> = {
        endpoint: endpoint.endpoint,
        name: endpoint.name,
        max_process: endpoint.maxProcess,
        max_timeout: endpoint.maxTimeout,
        // INT-1362：端点级音频时长/优先级必填（api_test_service _validate_endpoint_obj 四整数校验）
        max_audio_duration: endpoint.maxAudioDuration,
        status: endpoint.status,
        priority: endpoint.priority,
        description: endpoint.description,
      }
      // INT-1437 密钥池：textarea 草稿拆行转 api_keys 落库；空/留空不传（后端保留既有池，不误清空）
      const keys = extractEndpointApiKeys(endpoint)
      if (keys.length > 0) dto.api_keys = keys
      return dto
    })
  }
  // INT-1800：协议 / 流式性两维只下发新字段；`device_type` 已退役——本层永不发送，
  // 发了后端写侧会 400（B0 §3.2.3 第 4 条，不做兼容窗口）
  if (input.protocol !== undefined) result.protocol = input.protocol
  if (input.streaming !== undefined) result.streaming = input.streaming
  // INT-1777：meta 只在调用方标记 dirty 时下发（后端整块 replace，不发即不动）；
  // audio_config 写顶层列，未改动不下发、显式清除传 {}
  if (input.meta !== undefined) result.meta = input.meta
  if (input.audioConfig !== undefined) result.audio_config = input.audioConfig
  return result
}

/** 触发浏览器下载（Blob → <a download> 统一走；导出响应 Content-Disposition 缺省按默认名） */
function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.click()
  URL.revokeObjectURL(url)
}
