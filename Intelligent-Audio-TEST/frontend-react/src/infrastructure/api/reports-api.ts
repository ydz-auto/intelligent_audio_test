/**
 * reports 域 API（infrastructure 层；接线卡 INT-643）。
 * 全部请求经 client.ts 统一 fetch 封装（baseURL / JWT / 错误码 / SSE 通道），端点对照
 * api_gateway 实测契约：
 *   GET  /reports                        （report_bp.py:29，ReportListQuery 全参，服务端分页）
 *   GET  /reports/tab-counts             （report_bp.py:37，{all,draft,published,comparison,
 *                                         types,favorite}；INT-2339 起接受 keyword/favorite/deleted）
 *   GET  /reports/{id}                   （report_bp.py:51，ReportDetailData）
 *   POST /reports/{id}/cases/search      （report_bp.py:116，ReportSearchCasesRequest）
 *   GET  /reports/{id}/cases/{caseId}/logs/download
 * 变更类：
 *   PUT /reports/{id}                    （ReportUpdateRequest）
 *   POST /reports/{id}/publish、POST /reports/{id}/regenerate
 *   DELETE /reports/{id}、POST /reports/batch-delete
 *   POST /reports/generate-task、POST /reports/compare、POST /reports/secondary-compare
 *   POST /reports/export（binary）
 * 收藏/回收站（favorite_trash_bp.py:110-137，INT-215 口径）：
 *   POST/DELETE /reports/{report_id}/favorite、POST /reports/{report_id}/restore、
 *   DELETE /reports/{report_id}/purge。
 * 批量（favorite_trash_bp.py _IdsBody {ids}，与 task/testcase 同款批量契约）：
 *   POST /reports/restore、POST /reports/purge。
 * Benchmark 发布：POST /benchmarks/reports（benchmark_bp.py:93，权限 benchmark:report:publish）。
 * 已知后端缺口（本卡评论留证据）：report-studio 端点不存在（reportStudioApi.ts 桩，FEAT 卡已开）。
 */
import type {
  ReportAiAnalysis,
  ReportAiAnalysisStatus,
  ReportAlgorithmDefinition,
  ReportCaseCategory,
  ReportCaseItem,
  ReportCaseListData,
  ReportCompareConfig,
  ReportCounts,
  ReportDetailData,
  ReportListData,
  ReportListQuery,
  ReportListItem,
  ReportLogFile,
  ReportMetricValue,
  ReportProgress,
  ReportSearchCasesRequest,
  ReportSummary,
  ReportSummaryUpdate,
  ReportTag,
  ReportType,
} from '@/domain/models/report'
import type {
  ReportCaseAverageMetric,
  ReportCaseAverageMetricGroup,
  ReportCaseAveragesData,
  ReportCaseAverageTagGroup,
} from '@/domain/models/report-statistics'

import { ApiError } from './api-error'
import { API_BASE_URL, request } from './client'
import { authTokenStore } from '@/infrastructure/storage/auth-token'

/** 生成报告/对比 Dialog 任务选择器数据源（GET /tasks 已完成子集映射） */
export interface CompletedTaskOption {
  id: number
  name: string
  type: string
  status: string
  completed_at: string
}

// ---------------------------------------------------------------------------
// 查询类
// ---------------------------------------------------------------------------

/** GET /reports 列表（ReportListQuery 全参透传，服务端分页/排序/筛选） */
export async function fetchReportList(
  query: ReportListQuery
): Promise<ReportListData> {
  const params: Record<string, unknown> = { ...query }
  return request<ReportListData>('GET', '/reports', undefined, { params })
}

/**
 * 某任务最新一份报告（容器详情卡 §5.5.6 ④）：`GET /reports?task_id=` 取第一行。
 * 排序键/回收站标记属 wire 契约，收敛在本层，页面不持 sort_by 参数（INT-2239）。
 */
export async function fetchLatestReportByTask(
  taskId: number
): Promise<ReportListItem | null> {
  const data = await fetchReportList({
    page: 1,
    per_page: 1,
    task_id: taskId,
    sort_by: 'created_at',
    order: 'desc',
    favorite: false,
    deleted: false,
  })
  return data.items?.[0] ?? null
}

/**
 * GET /reports/by_task/{taskId}（report_bp.py:54，INT-262 透出「按任务查报告」）。
 * 返回该任务最新未删除报告（report_service 仓储 `get_by_task`，与上传独立报告时
 * task_id → report_id 的解析口径一致）；无可见报告时后端回 404，这里收敛成 null，
 * 调用方按「该任务还没有报告」处理，不当成加载失败。
 */
export async function fetchReportIdByTask(taskId: number): Promise<number | null> {
  try {
    const data = await request<{ id?: number }>(
      'GET',
      `/reports/by_task/${encodeURIComponent(String(taskId))}`
    )
    const id = Number(data?.id)
    return Number.isFinite(id) && id > 0 ? id : null
  } catch (error) {
    if (
      error instanceof ApiError &&
      (error.httpStatus === 404 || Number(error.code) === 404)
    ) {
      return null
    }
    throw error
  }
}

/**
 * GET /reports/tab-counts 计数筛选入参（INT-2339：与列表同口径，随筛选收缩）。
 * 只有 keyword / favorite / deleted 三个维度；status / report_type 属 Tab 自身维度，
 * 后端禁止作为计数入参（否则草稿 Tab 恒 0），前端同样不传。
 */
export interface ReportCountsQuery {
  keyword?: string
  favorite?: boolean
  deleted?: boolean
}

/** tab-counts 原始响应（四键沿用旧契约 + INT-2339 新增 types / favorite） */
interface ReportCountsRaw {
  all?: number
  draft?: number
  published?: number
  comparison?: number
  types?: Partial<Record<ReportType, number>>
  favorite?: number
}

/** 原始响应 → 域模型：单键缺失/非法降级 0（后端 RPC 失败时同样回全 0） */
function toReportCounts(raw: ReportCountsRaw | null | undefined): ReportCounts {
  const types = raw?.types ?? {}
  return {
    all: num(raw?.all) ?? 0,
    draft: num(raw?.draft) ?? 0,
    published: num(raw?.published) ?? 0,
    comparison: num(raw?.comparison) ?? 0,
    types: {
      task: num(types.task) ?? 0,
      comparison: num(types.comparison) ?? 0,
      secondary_comparison: num(types.secondary_comparison) ?? 0,
      benchmark: num(types.benchmark) ?? 0,
    },
    favorite: num(raw?.favorite) ?? 0,
  }
}

/**
 * GET /reports/tab-counts 计数（all/draft/published/comparison + 类型分项 types + 收藏 favorite）。
 * INT-2339：带当前筛选维度（keyword / favorite / deleted），与列表同口径收缩；
 * 同参数可复用于「报告统计」页（不传 = 全量活跃口径）。
 */
export async function fetchReportCounts(
  query: ReportCountsQuery = {}
): Promise<ReportCounts> {
  const raw = await request<ReportCountsRaw>('GET', '/reports/tab-counts', undefined, {
    params: {
      keyword: query.keyword || undefined,
      favorite: query.favorite ?? false,
      deleted: query.deleted ?? false,
    },
  })
  return toReportCounts(raw)
}

/**
 * GET /algorithm/definitions（algorithm:read；报告展示/工作台「当前算法」卡数据源）。
 * 响应 { items: [AlgorithmDetailResponse] } → 域模型子集（ReportAlgorithmDefinition）。
 * 契约对位 api_gateway/schemas/_algorithm_definition_schemas.py AlgorithmDetailResponse。
 */
export async function fetchAlgorithmDefinitions(): Promise<ReportAlgorithmDefinition[]> {
  const raw = await request<unknown>('GET', '/algorithm/definitions')
  const items = Array.isArray(raw)
    ? raw
    : Array.isArray((raw as { items?: unknown[] } | null)?.items)
      ? (raw as { items: unknown[] }).items
      : []
  return (items as Record<string, unknown>[]).map((item) => ({
    type: str(item.type) ?? '',
    name: str(item.name) ?? '',
    groupName: item.group_name !== undefined ? str(item.group_name) : undefined,
    category: item.category !== undefined ? str(item.category) : undefined,
    description: item.description !== undefined ? str(item.description) : undefined,
    status: item.status !== undefined ? str(item.status) : undefined,
    icon: item.icon !== undefined ? str(item.icon) : undefined,
  }))
}

/** GET /tasks 已完成子集（生成/对比 Dialog 任务选择器数据源；status=completed 服务端过滤） */
export async function fetchCompletedTasks(): Promise<CompletedTaskOption[]> {
  const data = await request<{ items: TaskOptionRaw[] }>('GET', '/tasks', undefined, {
    params: { status: 'completed', per_page: 100, deleted: false },
  })
  return (data.items ?? []).map((item) => ({
    id: item.id,
    name: item.name,
    type: typeof item.config?.task_type === 'string' ? item.config.task_type : 'e2e',
    status: item.status,
    completed_at: item.completed_at ?? item.updated_at ?? '',
  }))
}

interface TaskOptionRaw {
  id: number
  name: string
  status: string
  completed_at?: string
  updated_at?: string
  config?: { task_type?: string }
}

/** GET /reports/{id} 报告详情（404/非法 id → 页面按 ApiError.httpStatus=404 分叉「报告不存在」） */
export async function fetchReportDetail(
  reportId: number
): Promise<ReportDetailData> {
  const raw = await request<unknown>('GET', `/reports/${reportId}`)
  return toReportDetailData(raw)
}

/**
 * Benchmark 报告列表（INT-500 v2.9：列表并入报告中心类型筛选，report_type='benchmark'
 * 统一走 /reports 列表；后端无独立 /benchmarks/reports 端点）。
 */
export async function fetchBenchmarkReports(): Promise<ReportListData> {
  return fetchReportList({
    page: 1,
    per_page: 100,
    report_type: 'benchmark',
    sort_by: 'created_at',
    order: 'desc',
    favorite: false,
    deleted: false,
  })
}

/**
 * 发布 Benchmark 报告（§3.8；排行区块「发布 Benchmark 报告」）。
 * POST /api/v1/benchmarks/reports（benchmark_bp.py:93，权限 benchmark:report:publish；
 * INT-481）：空 payload = 聚合当前全量排行快照，落 benchmark_reports 库。
 * 响应 data（_benchmark_report_dict 实测序列化）含 report_id → { reportId }。
 */
export async function publishBenchmarkReport(): Promise<{ reportId: number }> {
  const data = await request<{ report_id: number }>('POST', '/benchmarks/reports', {})
  return { reportId: data.report_id }
}

// ---------------------------------------------------------------------------
// 用例搜索 / 日志文件列表 / 日志下载
// ---------------------------------------------------------------------------

/** POST /reports/{id}/cases/search（ReportSearchCasesRequest 全参；响应 snake_case → 域模型） */
export async function searchReportCases(
  reportId: number,
  query: ReportSearchCasesRequest
): Promise<ReportCaseListData> {
  const dto = await request<{
    items?: unknown[]
    total?: number
    page?: number
    per_page?: number
    pages?: number
  }>('POST', `/reports/${reportId}/cases/search`, query)
  const rawItems = Array.isArray(dto.items) ? dto.items : []
  const total = typeof dto.total === 'number' ? dto.total : rawItems.length
  const perPage = typeof dto.per_page === 'number' ? dto.per_page : (query.per_page || 20)
  return {
    items: rawItems.map(toReportCaseItem),
    total,
    page: typeof dto.page === 'number' ? dto.page : query.page,
    per_page: perPage,
    pages: typeof dto.pages === 'number' ? dto.pages : Math.max(1, Math.ceil(total / perPage)),
  }
}

/** 日志文件列表端点响应项（GET /reports/{id}/cases/{caseId}/logs，snake_case） */
interface ReportLogFileRaw {
  name: string
  size: number
  updated_at?: string
}

/**
 * GET /reports/{id}/cases/{caseId}/logs（用例日志文件列表，INT-1062）。
 * 挂 report:read；响应 { items: [{ name, size, updated_at? }] } → 域模型（camelCase）。
 */
export async function fetchCaseLogFiles(
  reportId: number,
  caseId: string
): Promise<ReportLogFile[]> {
  const data = await request<{ items?: ReportLogFileRaw[] }>(
    'GET',
    `/reports/${reportId}/cases/${caseId}/logs`
  )
  return (data.items ?? []).map((item) => ({
    name: item.name,
    size: item.size,
    updatedAt: item.updated_at,
  }))
}

/** 用例日志下载进度（loaded/total 单位 bytes；total 无 Content-Length 时为 0） */
export interface CaseLogDownloadProgress {
  /** 已下载字节数 */
  loaded: number
  /** 总字节数（Content-Length；未知为 0） */
  total: number
  /** 近 500ms 平均速率（bytes/s） */
  speed: number
}

/** 用例日志下载结果：presigned 模式携带 OSS 预签名 URL（浏览器直连下载），否则为 zip Blob */
export interface CaseLogDownloadResult {
  blob: Blob
  size: number
  /**
   * INT-1116：OSS 可用时网关回 presigned JSON 信封（download_url），浏览器需直连该
   * OSS 端点下载（跨源导航下载无 CORS 约束；缺省 undefined = 本地降级 zip 字节流）。
   */
  downloadUrl?: string
}

/**
 * GET /reports/{id}/cases/{caseId}/logs/download（logs.zip；INT-1062 扩展 ?files=）。
 * files 传入选打包文件（URL 编码 JSON 字符串数组，缺省整包向后兼容）。
 *
 * INT-1116 契约分支：
 * - OSS 可用 → 网关回 presigned JSON 信封 `{download_url, filename, size}`，前端消费
 *   download_url 触发浏览器直连下载（跨源导航，rustfs 需暴露浏览器可达地址）；
 * - OSS 不可用 / 本地降级 → 响应体即 zip 字节流，走 fetch ReadableStream 逐块读取，
 *   按旧 Vue getReader 先例上报真实进度（onProgress 500ms 采样速率）。
 * 错误体沿用 client.ts 同款 JSON 解析归拢 ApiError。
 */
export async function downloadCaseLogs(
  reportId: number,
  caseId: string,
  files?: string[],
  onProgress?: (progress: CaseLogDownloadProgress) => void
): Promise<CaseLogDownloadResult> {
  const path = `/reports/${reportId}/cases/${caseId}/logs/download`
  const url = `${API_BASE_URL}${path}${
    files && files.length > 0 ? `?files=${encodeURIComponent(JSON.stringify(files))}` : ''
  }`

  const headers: Record<string, string> = { Accept: 'application/json' }
  const token = authTokenStore.get()
  if (token) headers.Authorization = `Bearer ${token}`

  let response: Response
  try {
    response = await fetch(url, { headers })
  } catch (err) {
    throw new ApiError({
      httpStatus: null,
      detail: err instanceof Error ? err.message : String(err),
      isNetworkError: true,
    })
  }

  if (!response.ok) {
    let payload: { code?: unknown; message?: unknown; detail?: unknown } = {}
    try {
      const text = await response.text()
      if (text) payload = JSON.parse(text) as typeof payload
    } catch {
      // 非 JSON 错误体，走 HTTP 状态码兜底文案
    }
    throw new ApiError({
      code: payload.code,
      httpStatus: response.status,
      message: typeof payload.message === 'string' ? payload.message : '',
      detail: payload.detail,
    })
  }

  // INT-1116：OSS 可用时网关回 presigned JSON 信封 → 消费 download_url（浏览器直连下载）。
  const contentType = response.headers.get('content-type') ?? ''
  if (contentType.includes('application/json')) {
    const envelope = (await response.json()) as {
      data?: { download_url?: string; filename?: string; size?: number }
    }
    const downloadUrl = envelope?.data?.download_url
    if (!downloadUrl) {
      throw new ApiError({
        httpStatus: response.status,
        message: '日志下载响应缺少下载地址',
      })
    }
    const size = Number(envelope?.data?.size ?? 0)
    onProgress?.({ loaded: size, total: size, speed: 0 })
    return { blob: new Blob([], { type: 'application/zip' }), size, downloadUrl }
  }

  if (!response.body) {
    const blob = await response.blob()
    onProgress?.({ loaded: blob.size, total: blob.size, speed: 0 })
    return { blob, size: blob.size }
  }

  const total = Number(response.headers.get('content-length') ?? 0)
  const reader = response.body.getReader()
  const chunks: Uint8Array[] = []
  let received = 0
  let lastTime = Date.now()
  let lastBytes = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      chunks.push(value)
      received += value.length
      const now = Date.now()
      if (now - lastTime >= 500) {
        const speed = (received - lastBytes) / ((now - lastTime) / 1000)
        onProgress?.({ loaded: received, total, speed })
        lastTime = now
        lastBytes = received
      }
    }
  } finally {
    reader.releaseLock()
  }
  onProgress?.({ loaded: received, total, speed: 0 })
  // reader.read() 返回 Uint8Array<ArrayBufferLike>，Blob 构造要求 BlobPart（照 audios-api 同款断言）
  const blob = new Blob(chunks as unknown as BlobPart[], { type: 'application/zip' })
  return { blob, size: received }
}

// ---------------------------------------------------------------------------
// 变更类
// ---------------------------------------------------------------------------

/** PUT /reports/{id} 更新报告（name/description/analysis/summary 白名单；summary 经 snake_case 转换） */
export async function updateReport(
  reportId: number,
  payload: {
    name?: string
    description?: string
    analysis?: string
    summary?: ReportSummaryUpdate & { analysisConclusion?: string; conclusion?: string }
  }
): Promise<{ success: boolean }> {
  await request('PUT', `/reports/${reportId}`, toReportUpdateBody(payload))
  return { success: true }
}

/** 报告更新请求体：summary 顶层白名单 camelCase → snake_case（ReportUpdateSummaryField 契约） */
function toReportUpdateBody(payload: {
  name?: string
  description?: string
  analysis?: string
  summary?: ReportSummaryUpdate & { analysisConclusion?: string; conclusion?: string }
}): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  if (payload.name !== undefined) body.name = payload.name
  if (payload.description !== undefined) body.description = payload.description
  if (payload.analysis !== undefined) body.analysis = payload.analysis
  if (payload.summary !== undefined) {
    const s = payload.summary
    const summary: Record<string, unknown> = { ...s }
    if (s.caseCategories !== undefined) summary.case_categories = s.caseCategories
    if (s.allCaseTags !== undefined) summary.all_case_tags = s.allCaseTags
    if (s.allTags !== undefined) summary.all_tags = s.allTags
    if (s.resourceHeaders !== undefined) summary.resource_headers = s.resourceHeaders
    for (const key of ['caseCategories', 'allCaseTags', 'allTags', 'resourceHeaders']) {
      delete summary[key]
    }
    body.summary = summary
  }
  return body
}

/** POST /reports/{id}/publish */
export async function publishReport(reportId: number): Promise<{ success: boolean }> {
  await request('POST', `/reports/${reportId}/publish`)
  return { success: true }
}

/** DELETE /reports/{id}（软删） */
export async function deleteReport(reportId: number): Promise<{ success: boolean }> {
  await request('DELETE', `/reports/${reportId}`)
  return { success: true }
}

/** POST /reports/batch-delete（批量软删；hard_delete 语义由后端按 body 判定） */
export async function batchDeleteReports(ids: number[]): Promise<{ success: boolean }> {
  await request('POST', '/reports/batch-delete', { ids })
  return { success: true }
}

/** POST /reports/{id}/regenerate（仅任务报告） */
export async function regenerateReport(reportId: number): Promise<{ success: boolean }> {
  await request('POST', `/reports/${reportId}/regenerate`)
  return { success: true }
}

/** GET /reports/{id}/progress 报告生成进度（report_service 读侧；completed → 页面跳转报告查看） */
export async function fetchReportProgress(reportId: number): Promise<ReportProgress> {
  return request<ReportProgress>('GET', `/reports/${reportId}/progress`)
}

/**
 * POST /reports/generate-task（GenerateTaskReportRequest；异步生成契约，
 * report_task_generator.generate_task_report 实测：立即返回 { taskId, status:'generating' }，
 * 任务已有报告时返回 { id, status:'exists' }；真实 report_id 经 SSE report_generated 事件回传）。
 */
export interface GenerateTaskReportResult {
  /** 异步生成中（status='generating'）：报告 id 待 SSE 事件回传 */
  taskId?: number
  /** 任务报告已存在（status='exists'）：直接可跳转 */
  id?: number
  status?: string
}

export async function generateTaskReport(payload: {
  task_id: number
  name?: string
  description?: string
  /** 是否同时生成报告级灵犀分析（HTML；异步产出，报告详情 ai_analysis 透出） */
  ai_analysis?: boolean
}): Promise<GenerateTaskReportResult> {
  return request<GenerateTaskReportResult>('POST', '/reports/generate-task', payload)
}

/** POST /reports/compare（CompareReportsRequest；§4.6 对比配置后端未立项，不随批发送） */
export async function compareReports(payload: {
  task_ids: number[]
  name?: string
  description?: string
  config?: ReportCompareConfig
}): Promise<{ report_id: number }> {
  return request<{ report_id: number }>('POST', '/reports/compare', {
    task_ids: payload.task_ids,
    name: payload.name,
    description: payload.description,
  })
}

/**
 * POST /reports/secondary-compare（SecondaryCompareRequest；config 同 compare 不入参）。
 * 异步生成契约（report_compare_generator.secondary_compare 实测）：立即返回
 * { reportKey, status:'generating' }，真实 report_id 经 SSE secondary_compare_generated 事件回传
 * （应用层 waitForReportGenerated 等待，见 use-report-compare.ts）。
 */
export interface SecondaryCompareResult {
  /** 参与二次对比的报告 id（升序，与 SSE 事件 reportIds 匹配键） */
  reportKey: number[]
  /** generating（异步生成中） */
  status: string
}

export async function secondaryCompareReports(payload: {
  report_ids: number[]
  description?: string
  config?: ReportCompareConfig
}): Promise<SecondaryCompareResult> {
  return request<SecondaryCompareResult>('POST', '/reports/secondary-compare', {
    report_ids: payload.report_ids,
    description: payload.description,
  })
}

/** POST /reports/case-averages（GetCaseAveragesRequest；任务用例平均值统计，Vue
 * reportsApi.getCaseAveragesByFilters 同套契约）。统计页「评估维度」/散点·热力图/
 * 评估指标·设备性能卡数据源；响应 snake_case → 域模型（本层唯一转换点）。 */
export async function fetchCaseAverages(
  taskId: number | undefined,
  filters?: {
    /** 对比/二次对比报告无 task_id 时按报告聚合（report_documentation.md §4.2.6） */
    reportId?: number
    category?: string
    tags?: string[]
    categories?: string[]
    includeUntagged?: boolean
  }
): Promise<ReportCaseAveragesData> {
  const body: Record<string, unknown> = {}
  // 任务报告优先按 task_id；对比/二次对比报告无有效 task_id 时按 report_id 聚合
  if (taskId !== undefined && taskId !== null && taskId > 0) body.task_id = taskId
  else if (filters?.reportId !== undefined && filters.reportId !== null) {
    body.report_id = filters.reportId
  }
  if (filters?.category !== undefined) body.category = filters.category
  if (filters?.tags !== undefined) body.tags = filters.tags
  if (filters?.categories !== undefined) body.categories = filters.categories
  if (filters?.includeUntagged !== undefined) body.include_untagged = filters.includeUntagged
  return toReportCaseAveragesData(await request<unknown>('POST', '/reports/case-averages', body))
}

/** case-averages 响应 snake_case → 域模型（overall_averages/metric_data/resources 逐字段转换） */
function toReportCaseAveragesData(raw: unknown): ReportCaseAveragesData {
  const rec = (raw ?? {}) as Record<string, unknown>
  const toMetric = (m: unknown): ReportCaseAverageMetric => {
    const item = (m ?? {}) as Record<string, unknown>
    return {
      id:
        item.id === undefined || item.id === null
          ? undefined
          : typeof item.id === 'number'
            ? item.id
            : String(item.id),
      metric: str(item.metric ?? item.name ?? '') ?? '',
      value: num(item.value) ?? 0,
    }
  }
  return {
    totalCases: num(rec.total_cases ?? rec.totalCases) ?? 0,
    totalResults: num(rec.total_results ?? rec.totalResults) ?? 0,
    overallAverages: Array.isArray(rec.overall_averages)
      ? (rec.overall_averages as unknown[]).map(toMetric)
      : [],
    metricData: Array.isArray(rec.metric_data)
      ? (rec.metric_data as unknown[]).map((g) => {
          const group = (g ?? {}) as Record<string, unknown>
          const out: ReportCaseAverageMetricGroup = {
            resource: str(group.resource) ?? '',
          }
          if (Array.isArray(group.metrics)) {
            out.metrics = (group.metrics as unknown[]).map(toMetric)
          }
          if (Array.isArray(group.categories)) {
            out.categories = (group.categories as unknown[]).map((c) => {
              const cat = (c ?? {}) as Record<string, unknown>
              return {
                categoryId: (cat.category_id ?? cat.categoryId) as number | string | undefined,
                categoryName: str(cat.category_name ?? cat.categoryName ?? '') ?? '',
                metrics: Array.isArray(cat.metrics) ? (cat.metrics as unknown[]).map(toMetric) : [],
              }
            })
          }
          return out
        })
      : [],
    tagMetricData: Array.isArray(rec.tag_metric_data)
      ? (rec.tag_metric_data as unknown[]).map((g) => {
          const group = (g ?? {}) as Record<string, unknown>
          const tags = Array.isArray(group.tags) ? group.tags : []
          const out: ReportCaseAverageTagGroup = {
            resource: str(group.resource) ?? '',
            tags: tags.map((t) => {
              const tag = (t ?? {}) as Record<string, unknown>
              return {
                tagId: (tag.tag_id ?? tag.tagId) as number | string | undefined,
                tagName: str(tag.tag_name ?? tag.tagName ?? '') ?? '',
                categoryId: (tag.category_id ?? tag.categoryId) as number | string | undefined,
                categoryName: str(tag.category_name ?? tag.categoryName) || undefined,
                metrics: Array.isArray(tag.metrics) ? (tag.metrics as unknown[]).map(toMetric) : [],
              }
            }),
          }
          return out
        })
      : [],
    resources: Array.isArray(rec.resources) ? (rec.resources as unknown[]).map(String) : [],
    resourceHeaders: Array.isArray(rec.resource_headers)
      ? (rec.resource_headers as unknown[]).map(String)
      : undefined,
    rawData: rec.raw_data,
    normalDistribution: rec.normal_distribution,
    filters: rec.filters as ReportCaseAveragesData['filters'],
  }
}

/** POST /reports/export（ReportExportRequest；后端返回二进制文件，调用方触发下载） */
export async function exportReports(payload: {
  ids: number[]
  format: string
}): Promise<Blob> {
  return request<Blob>('POST', '/reports/export', payload, { responseType: 'blob' })
}

/** POST/DELETE /reports/{id}/favorite（favorite=true 收藏、false 取消收藏；幂等） */
export async function toggleReportFavorite(
  reportId: number,
  favorite: boolean
): Promise<{ success: boolean }> {
  await request(favorite ? 'POST' : 'DELETE', `/reports/${reportId}/favorite`)
  return { success: true }
}

/** POST /reports/{id}/restore（回收站恢复） */
export async function restoreReport(reportId: number): Promise<{ success: boolean }> {
  await request('POST', `/reports/${reportId}/restore`)
  return { success: true }
}

/** DELETE /reports/{id}/purge（彻底删除） */
export async function purgeReport(reportId: number): Promise<{ success: boolean }> {
  await request('DELETE', `/reports/${reportId}/purge`)
  return { success: true }
}

/** POST /reports/restore（批量恢复；_IdsBody {ids}，回收站浮条多选走此端点） */
export async function restoreReports(ids: number[]): Promise<{ success: boolean }> {
  await request('POST', '/reports/restore', { ids })
  return { success: true }
}

/** POST /reports/purge（批量彻底删除；_IdsBody {ids}，回收站浮条多选走此端点） */
export async function purgeReports(ids: number[]): Promise<{ success: boolean }> {
  await request('POST', '/reports/purge', { ids })
  return { success: true }
}

// ---------------------------------------------------------------------------
// snake_case → 域模型转换（唯一知道 snake_case 的层；域模型见 domain/models/report.ts）
// ---------------------------------------------------------------------------

function str(value: unknown): string | undefined {
  if (value === undefined || value === null) return undefined
  return String(value)
}

function num(value: unknown): number | undefined {
  if (value === undefined || value === null) return undefined
  const n = Number(value)
  return Number.isFinite(n) ? n : undefined
}

/** 参考/用例参数字典（reference_params/case_params：值对象逐字段转，非对象原样保留键值） */
function toParamDict(raw: unknown): Record<string, import('@/domain/models/report').ReportReferenceParam> | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined
  const out: Record<string, import('@/domain/models/report').ReportReferenceParam> = {}
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    // 多设备参考：{__by_device__: {资源键: {code: 参数}}} —— 逐设备递归解析并保留结构，
    // 同时把设备级参数并回顶层兼容既有单设备读取（顶层已存在时不覆盖）。
    if (key === '__by_device__' && value !== null && typeof value === 'object' && !Array.isArray(value)) {
      const byDevice: Record<string, Record<string, import('@/domain/models/report').ReportReferenceParam>> = {}
      for (const [device, deviceParams] of Object.entries(value as Record<string, unknown>)) {
        const parsed = toParamDict(deviceParams)
        if (!parsed) continue
        byDevice[device] = parsed
        for (const [code, param] of Object.entries(parsed)) {
          if (!(code in out)) out[code] = param
        }
      }
      out[key] = { code: key, value, byDevice }
      continue
    }
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
      const rec = value as Record<string, unknown>
      out[key] = {
        code: str(rec.code ?? key) ?? key,
        type: rec.type !== undefined ? str(rec.type) : undefined,
        label: rec.label !== undefined ? str(rec.label) : undefined,
        value: rec.value,
        segments: Array.isArray(rec.segments) ? rec.segments : undefined,
        text: rec.text !== undefined ? str(rec.text) : undefined,
        json: rec.json,
      }
    } else {
      out[key] = { code: key, value }
    }
  }
  return out
}

/** 用例音频 {id,filename,...} → 域模型 {audio_id,audio_name,...}（report_service 实测口径：id/filename/playback_device_name，INT-951 顺带修正重复 key） */
function toReportAudioItem(raw: unknown): import('@/domain/models/report').ReportAudioItem {
  const rec = (raw ?? {}) as Record<string, unknown>
  return {
    audio_id: (rec.audio_id ?? rec.id) as number | string,
    audio_name: str(rec.audio_name ?? rec.filename ?? rec.label) ?? undefined,
    audio_type: rec.audio_type !== undefined ? str(rec.audio_type) : undefined,
    spl: num(rec.spl),
    play_order: num(rec.play_order),
    noise_spl: rec.noise_spl !== undefined ? num(rec.noise_spl) : undefined,
    device_name: str(rec.device_name ?? rec.playback_device_name) ?? undefined,
    url: str(rec.url) ?? undefined,
    duration: num(rec.duration),
    // 后端按播放口径输出 timeline_start/timeline_end（兼容 camelCase 序列化）
    timelineStart: num(rec.timeline_start ?? rec.timelineStart),
    timelineEnd: num(rec.timeline_end ?? rec.timelineEnd),
  }
}

/** 算法结果扁平项（_expand_rounds 展开 @round:N 的 snake_case 字段 → 域模型） */
function toAlgorithmResult(raw: Record<string, unknown>): import('@/domain/models/report').ReportAlgorithmResult {
  return {
    paramCode: str(raw.param_code ?? raw.paramCode ?? '') ?? '',
    paramType:
      raw.param_type !== undefined ? str(raw.param_type) : raw.paramType !== undefined ? str(raw.paramType) : undefined,
    roundNumber: num(raw.round_number ?? raw.roundNumber),
    dimensionName:
      raw.dimension_name !== undefined ? str(raw.dimension_name) : raw.dimensionName !== undefined ? str(raw.dimensionName) : undefined,
    device: raw.device !== undefined ? str(raw.device) : undefined,
    label: raw.label !== undefined ? str(raw.label) : undefined,
    value: raw.value,
    rounds: raw.rounds,
  }
}

/** 用例项 snake_case → 域模型（metrics 双格式原样保留；域模型见 report.ts ReportCaseItem） */
function toReportCaseItem(raw: unknown): ReportCaseItem {
  const rec = (raw ?? {}) as Record<string, unknown>
  const algoResults = rec.algorithm_results ?? rec.algorithmResults
  return {
    id: str(rec.id ?? rec.case_id ?? '') ?? '',
    name: str(rec.name ?? rec.case_name ?? '') ?? '',
    description: rec.description !== undefined ? str(rec.description) : undefined,
    category: str(rec.category ?? rec.test_case_type ?? undefined),
    // 标签实测为对象数组 [{id,name}]（report_service build_case_item）→ 域模型只用名称
    tags: Array.isArray(rec.tags)
      ? (rec.tags as unknown[])
          .map((t) =>
            typeof t === 'string' ? t : String((t as { name?: unknown; tag_name?: unknown })?.name ?? (t as { tag_name?: unknown })?.tag_name ?? '')
          )
          .filter((t) => t.length > 0)
      : [],
    metrics: (rec.metrics ?? {}) as ReportCaseItem['metrics'],
    caseParams: toParamDict(rec.case_params ?? rec.caseParams),
    metricScore: (rec.metric_score ?? rec.metricScore) as ReportCaseItem['metricScore'],
    metricError: (rec.metric_error ?? rec.metricError) as ReportCaseItem['metricError'],
    // 结果行实测为 snake_case（start_time / end_time / result_type）→ 域模型 camelCase（§1.3）
    results: Array.isArray(rec.results)
      ? (rec.results as Record<string, unknown>[]).map((r) => ({
          resource: String(r.resource ?? ''),
          status: r.status !== undefined ? String(r.status) : undefined,
          result_type:
            r.result_type !== undefined && r.result_type !== null
              ? String(r.result_type)
              : undefined,
          startTime:
            r.startTime !== undefined
              ? String(r.startTime)
              : r.start_time !== undefined && r.start_time !== null
                ? String(r.start_time)
                : undefined,
          endTime:
            r.endTime !== undefined
              ? String(r.endTime)
              : r.end_time !== undefined && r.end_time !== null
                ? String(r.end_time)
                : undefined,
        }))
      : [],
    audios: Array.isArray(rec.audios)
      ? (rec.audios as Record<string, unknown>[]).map(toReportAudioItem)
      : [],
    referenceParams: toParamDict(rec.reference_params ?? rec.referenceParams),
    algorithmResults: Array.isArray(algoResults)
      ? (algoResults as Record<string, unknown>[]).map(toAlgorithmResult)
      : undefined,
    algorithmType: str(rec.algorithm_type ?? rec.algorithmType ?? undefined),
    logs: rec.logs !== undefined ? str(rec.logs) : undefined,
    overall_status: (rec.overall_status ?? rec.overallStatus) as ReportCaseItem['overall_status'],
  }
}

// ---------------------------------------------------------------------------
// 报告详情归一（report_service 实际输出与域模型差异收敛；唯一知道后端字段的层）
// ---------------------------------------------------------------------------

/** 分组统计 {id,name} → 域模型 {category_id,category_name}（report_service 实测口径） */
function toCaseCategories(raw: unknown): ReportCaseCategory[] {
  if (!Array.isArray(raw)) return []
  return raw.map((entry) => {
    const rec = (entry ?? {}) as Record<string, unknown>
    return {
      id: rec.id as string | undefined,
      category_id: (rec.category_id as string) ?? (rec.id as string),
      category_name: String(rec.category_name ?? rec.name ?? ''),
      metrics: Array.isArray(rec.metrics)
        ? (rec.metrics as ReportMetricValue[])
        : undefined,
    }
  })
}

/** 用例标签 {id,name} → 域模型 {tag_id,tag_name}（report_service 实测口径） */
function toReportTags(raw: unknown): ReportTag[] {
  if (!Array.isArray(raw)) return []
  return raw.map((entry) => {
    const rec = (entry ?? {}) as Record<string, unknown>
    return {
      id: rec.id as string | undefined,
      tag_id: (rec.tag_id as string) ?? (rec.id as string),
      tag_name: String(rec.tag_name ?? rec.name ?? ''),
      category_id: (rec.category_id as string) ?? undefined,
      category_name: (rec.category_name as string) ?? undefined,
    }
  })
}

/** 详情摘要归一：case_categories/all_case_tags/all_tags 按 report_service 输出转域模型 */
function toReportDetailData(raw: unknown): ReportDetailData {
  const rec = (raw ?? {}) as Record<string, unknown>
  const summary = (rec.summary ?? {}) as Record<string, unknown>
  const normalizedSummary: ReportSummary = {
    ...(summary as unknown as ReportSummary),
    case_categories: toCaseCategories(summary.case_categories),
    all_case_tags: toReportTags(summary.all_case_tags),
    ...(summary.all_tags !== undefined ? { all_tags: toReportTags(summary.all_tags) } : {}),
  }
  return {
    ...(rec as unknown as ReportDetailData),
    // 报告级灵犀分析：历史报告无该字段，统一补 status=none（页面据此回退原报告视图）
    ai_analysis: normalizeAiAnalysis(rec.ai_analysis),
    summary: normalizedSummary,
  }
}

/** 详情 ai_analysis 归一（缺失/未知状态按 none 处理，避免页面拿到 undefined 分支） */
function normalizeAiAnalysis(raw: unknown): ReportAiAnalysis {
  const rec = (raw ?? {}) as Record<string, unknown>
  const status = String(rec.status ?? 'none')
  const allowed: ReportAiAnalysisStatus[] = ['none', 'running', 'completed', 'failed']
  return {
    ...(rec as unknown as ReportAiAnalysis),
    status: allowed.includes(status as ReportAiAnalysisStatus)
      ? (status as ReportAiAnalysisStatus)
      : 'none',
  }
}
