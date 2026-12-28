/**
 * 用例 DTO→Domain 适配器（infrastructure/adapters 层；10_测试执行.md §9）。
 * 消费 dto/ 原始 snake_case 类型，产出 domain 模型；现 Vue testCaseAdapter.ts 平移。
 */
import type {
  CaseAudioResult,
  CaseDeviceResult,
  CaseExecutionDetail,
  CaseExecutionTarget,
  CaseMetricConfig,
  CaseMetricPoint,
  CaseMetricRow,
  CaseReferenceParam,
  CaseResultAudioField,
  CaseRoundTab,
} from '@/domain/models/testExecution'
import type { CaseResultForReview } from '@/domain/models/review'
import type {
  TestCase,
  TestCaseExportFormat,
  TestCaseExportJob,
  TestCaseExportJobPhase,
  TestCaseExportJobStatus,
  TestCaseExportMissingReason,
  TestCaseImportDuplicate,
  TestCaseImportPreview,
  TestCaseImportResult,
  TestCaseListItem,
  TestCasePreview,
  TestCaseRevision,
  TestCaseRevisionList,
  TestCaseVersion,
  TestCaseVersionDiff,
  TestCaseVersionList,
} from '@/domain/models/testCase'
import type {
  CaseDetailDto,
  TestCaseExportJobDto,
  TestCaseImportPreviewDto,
  TestCaseImportResultDto,
  TestCaseListItemDto,
  TestCasePreviewDto,
  TestCaseRevisionDto,
  TestCaseRevisionListDto,
  TestCaseVersionDto,
  TestCaseVersionDiffDto,
  TestCaseVersionListDto,
} from '@/infrastructure/dto/testcase.dto'

/**
 * 结果类型展示名（与报告视图 resultTypeText 同口径；适配层不跨层依赖 application）。
 */
const RESULT_TYPE_TEXT: Record<string, string> = {
  realtime: '实时',
  final: '最终',
  recording: '录音',
  default: '默认',
}

/** 结果类型归一：空值落 default（与后端「NULL=待补充桶」口径配对） */
function normalizeResultType(type?: string | null): string {
  const value = String(type ?? '').trim()
  return value || 'default'
}

/** 同名多结果类型时列头追加类型后缀消歧（名称本身含类型文案则不重复追加） */
function resultTypeColumnLabel(baseName: string, type: string): string {
  const text = RESULT_TYPE_TEXT[type] ?? type
  if (baseName.includes(text) || baseName.toLowerCase().includes(type)) return baseName
  return `${baseName}（${text}）`
}

/**
 * 用例试听 DTO → Domain（§5.2；preview_type/playback_mode 后端默认 backend，这里归一为二值）。
 * audio_stream_urls 多轮时优先使用，单轮回退到 audio_stream_url（后端两键并存）。
 */
export function testCasePreviewFromDto(dto: TestCasePreviewDto): TestCasePreview {
  const urls = (dto.audio_stream_urls ?? []).filter(
    (url): url is string => typeof url === 'string' && url.length > 0
  )
  const single =
    typeof dto.audio_stream_url === 'string' && dto.audio_stream_url.length > 0
      ? dto.audio_stream_url
      : null
  return {
    testCaseId: dto.test_case_id,
    previewTaskId: dto.preview_task_id ?? null,
    status: dto.status,
    message: dto.message ?? null,
    duration:
      dto.duration != null && Number.isFinite(Number(dto.duration))
        ? Number(dto.duration)
        : null,
    playbackMode: dto.playback_mode === 'frontend' ? 'frontend' : 'backend',
    audioId: dto.audio_id ?? null,
    audioStreamUrl: single ?? urls[0] ?? null,
    audioStreamUrls: urls.length > 0 ? urls : single ? [single] : [],
  }
}

export function testCaseFromDto(dto: TestCaseListItemDto): TestCase {
  const rounds = dto.config.rounds?.length ?? 1
  return {
    id: dto.id,
    name: dto.name,
    description: dto.description,
    groupId: dto.group_id,
    groupName: dto.group_name,
    tags: dto.tags ?? [],
    algorithmType: dto.algorithm_type,
    rounds,
    totalDuration: dto.total_duration,
    updatedAt: dto.updated_at ?? null,
  }
}

/** 用例列表项 DTO → Domain（11_用例域.md §3.3 表格版式；INT-141 收藏/回收站字段） */
export function testCaseListItemFromDto(
  dto: TestCaseListItemDto
): TestCaseListItem {
  const rounds = dto.config.rounds?.length ?? 1
  // 音频条数由 config.rounds[].audios 派生（schemas/testcase.py RoundConfigItem.audios
  // 实测；0=无关联音频 → 预览钮置灰，11_用例域.md §3.3.2）
  const audioCount = (dto.config.rounds ?? []).reduce(
    (sum, round) => sum + ((round as { audios?: unknown[] }).audios?.length ?? 0),
    0
  )
  return {
    id: dto.id,
    name: dto.name,
    description: dto.description,
    groupId: dto.group_id,
    groupName: dto.group_name,
    tags: dto.tags ?? [],
    algorithmType: dto.algorithm_type,
    createdAt: dto.created_at ?? null,
    updatedAt: dto.updated_at ?? null,
    isFavorite: dto.is_favorite ?? null,
    deleted: dto.deleted ?? null,
    deletedAt: dto.deleted_at ?? null,
    deletedByUserId: dto.deleted_by_user_id ?? null,
    createdByUserId: dto.created_by_user_id ?? null,
    updatedByUserId: dto.updated_by_user_id ?? null,
    totalDuration: dto.total_duration,
    rounds,
    audioCount,
    // 编辑回填/保存合并用：原始 config / algorithm_params / reference_params 透传
    // （值内 snake_case 契约与 Vue 基准一致，见 domain/models/testCase.ts 注释）
    config: dto.config ?? null,
    algorithmParams: dto.algorithm_params ?? null,
    referenceParams: dto.reference_params ?? null,
    currentRevisionNo: dto.current_revision_no ?? null,
    currentVersionId: dto.current_version_id ?? null,
    currentVersionName: dto.current_version_name ?? null,
    hasUnversionedChanges: dto.has_unversioned_changes ?? null,
  }
}

/** 版本 DTO → Domain */
export function testCaseVersionFromDto(dto: TestCaseVersionDto): TestCaseVersion {
  return {
    id: dto.id,
    testCaseId: dto.test_case_id ?? '',
    versionName: dto.version_name,
    revisionNo: dto.revision_no,
    note: dto.note ?? null,
    createdByUserId: dto.created_by_user_id ?? null,
    createdAt: dto.created_at ?? null,
    isCurrent: Boolean(dto.is_current),
    snapshot: dto.snapshot ?? null,
  }
}

export function testCaseVersionListFromDto(dto: TestCaseVersionListDto): TestCaseVersionList {
  return {
    items: (dto.items ?? []).map(testCaseVersionFromDto),
    total: dto.total ?? (dto.items?.length ?? 0),
    currentVersionId: dto.current_version_id ?? null,
    currentVersionName: dto.current_version_name ?? null,
    currentRevisionNo: dto.current_revision_no ?? null,
    hasUnversionedChanges: Boolean(dto.has_unversioned_changes),
  }
}

export function testCaseVersionDiffFromDto(dto: TestCaseVersionDiffDto): TestCaseVersionDiff {
  return {
    from: {
      id: dto.from?.id ?? '',
      versionName: dto.from?.version_name ?? null,
      revisionNo: dto.from?.revision_no ?? null,
    },
    to: {
      id: dto.to?.id ?? '',
      versionName: dto.to?.version_name ?? null,
      revisionNo: dto.to?.revision_no ?? null,
    },
    changes: (dto.changes ?? []).map((c) => ({
      path: c.path ?? '',
      before: c.before,
      after: c.after,
    })),
    hasChanges: Boolean(dto.has_changes),
  }
}

export function testCaseRevisionFromDto(dto: TestCaseRevisionDto): TestCaseRevision {
  return {
    id: dto.id,
    testCaseId: dto.test_case_id ?? '',
    revisionNo: dto.revision_no,
    changeType: dto.change_type ?? 'update',
    changeSource: dto.change_source ?? null,
    changeNote: dto.change_note ?? null,
    batchId: dto.batch_id ?? null,
    createdByUserId: dto.created_by_user_id ?? null,
    createdAt: dto.created_at ?? null,
    snapshot: dto.snapshot ?? null,
  }
}

export function testCaseRevisionListFromDto(dto: TestCaseRevisionListDto): TestCaseRevisionList {
  return {
    items: (dto.items ?? []).map(testCaseRevisionFromDto),
    total: dto.total ?? (dto.items?.length ?? 0),
    currentRevisionNo: dto.current_revision_no ?? null,
  }
}

/**
 * 指标行（行=指标、列=设备，V9.7.10 currentRoundTableData 同口径）：
 * 指标顺序以 metric_configs 为准，再补数据里出现但配置外的维度；只对「本 Tab 有数据」的维度出行。
 */
function buildMetricRows(
  devices: CaseDeviceResult[],
  metricConfigs: CaseMetricConfig[],
  accept: (round: number | undefined) => boolean
): CaseMetricRow[] {
  const present: string[] = []
  for (const device of devices) {
    for (const point of device.metrics) {
      if (accept(point.round) && !present.includes(point.dimension)) present.push(point.dimension)
    }
  }
  const configured = metricConfigs.map((c) => c.name)
  const dimensionOrder = [
    ...configured.filter((name) => present.includes(name)),
    ...present.filter((name) => !configured.includes(name)),
  ]

  return dimensionOrder.map((dimension) => {
    const values: Record<string, string> = {}
    for (const device of devices) {
      const point = device.metrics.find(
        (m) => m.dimension === dimension && accept(m.round)
      )
      if (point) values[device.deviceName] = point.value
    }
    return { dimension, values }
  })
}

/**
 * 轮次 Tab（V9.7.10 TestCaseReportDetail roundTabs:1119-1155 同口径）：
 * - 有轮次标记 → 「第1轮…第N轮」，轮次由维度 round + 结果音频轮次合并升序；
 * - 「整体」仅在整体维度有评估值时才出现（照 tabHasMetricData）；
 * - 无任何轮次标记 → 单个「指标」Tab（不渲染 Tab 栏；旧 Vue 的「单轮」形态）。
 * `@round:{n}` / `@overall` 只是内部键，不再作为列头（INT-1723 规范回写）。
 */
function buildRoundTabs(
  devices: CaseDeviceResult[],
  metricConfigs: CaseMetricConfig[],
  extraRounds: Array<number | null | undefined>
): CaseRoundTab[] {
  const allPoints = devices.flatMap((d) => d.metrics)
  // 维度逐轮评估的轮次（round_number 非空）
  const metricRounds = [
    ...new Set(allPoints.filter((p) => p.round != null).map((p) => p.round as number)),
  ].sort((a, b) => a - b)
  // 轮次轴 = 维度轮次 ∪ 结果字段/参考音频/algorithm_results 的轮次标记
  // （多轮用例的维度可能是整体评估，此时轮次只能从结果字段提取，不能退化成单「指标」Tab）
  const rounds = [
    ...new Set([...metricRounds, ...extraRounds.filter((r): r is number => r != null)]),
  ].sort((a, b) => a - b)
  if (rounds.length === 0) {
    return [
      {
        key: 'all',
        label: '指标',
        round: null,
        kind: 'all',
        rows: buildMetricRows(devices, metricConfigs, () => true),
      },
    ]
  }

  const tabs: CaseRoundTab[] = rounds.map((round) => ({
    key: `round:${round}`,
    label: `第${round}轮`,
    round,
    kind: 'round',
    // 维度无逐轮数据时（整体评估），各轮 Tab 复用同一份整体指标行，避免空表
    rows: buildMetricRows(
      devices,
      metricConfigs,
      metricRounds.length > 0 ? (r) => r === round : () => true
    ),
  }))

  // 「整体」仅在维度确有整体评估值、且存在逐轮维度时出现（照 V9.7.10 tabHasMetricData）
  const overallPoints = allPoints.filter((p) => p.round == null)
  const hasOverallData = overallPoints.some((p) => p.value !== '—')
  if (hasOverallData && metricRounds.length > 0) {
    tabs.push({
      key: 'overall',
      label: '整体',
      round: null,
      kind: 'overall',
      rows: buildMetricRows(devices, metricConfigs, (r) => r == null),
    })
  }
  return tabs
}

/** param_code 的 `@round:{n}` 后缀 → 轮次（1 起）；无后缀返回 null */
function roundFromParamCode(code: string | null | undefined): number | null {
  const matched = code?.match(/@round:(\d+)$/i)
  return matched ? Number(matched[1]) : null
}

/**
 * 设备标识 → 可读设备名（V9.7.10 getDeviceName:1001-1014 同口径）：
 * `result_audios` 的键与 `algorithm_results.device` 可能是设备 id（`9`）、
 * 算法侧内部标识（`9-pura90小艺-1.0.0`）或 `t<id>-<时间戳>-…`。先按 /results 结果行的
 * deviceId 匹配（最可靠），再退回内部标识 / 时间戳形态，都没有则原样展示。
 */
function resolveDeviceName(key: string, rows: CaseResultForReview[]): string {
  if (!key) return ''
  for (const row of rows) {
    if (row.deviceId != null && row.deviceName) {
      const id = String(row.deviceId)
      if (key === id || key.startsWith(`${id}-`)) return row.deviceName
    }
  }
  if (/^t\d+-\d{12}-/.test(key)) {
    const parts = key.split('-')
    if (parts.length >= 4) return parts.slice(3).join('-')
  }
  const internal = key.match(/^\d+-(.+?)-\d+(?:\.\d+)*$/)
  if (internal) return internal[1]
  return key
}

/** 目标类型中文（后端未回填 target_name 时的兜底展示前缀） */
const TARGET_TYPE_LABELS: Record<CaseExecutionTarget['targetType'], string> = {
  api: 'API',
  device: '设备',
}

/** 路由 id 缺失时的占位 */
const UNKNOWN_TARGET_ID = '—'

/**
 * 结果音频（detail `result_audios`：设备键 → 音频项，无轮次信息）。
 * 10 §5.2 ①（INT-1723 ②）：**不随轮次 Tab 过滤**，按设备分组全量展示
 * （组标题＝设备名，行＝filename，缺省 param_code，再缺省「音频N」）。
 */
function buildResultAudios(
  dto: CaseDetailDto,
  rows: CaseResultForReview[]
): CaseAudioResult[] {
  return Object.entries(dto.result_audios ?? {}).flatMap(([device, audios]) =>
    (audios ?? []).map((audio, index) => ({
      audioName: audio.filename || audio.param_code || `音频${index + 1}`,
      deviceName: resolveDeviceName(device, rows) || null,
      round: null,
      url: audio.url ?? null,
      path: null,
    }))
  )
}

/**
 * 执行结果音频字段（detail `algorithm_results` 里 `param_type=audio_file` 的项）。
 * V9.7.10 把这类项当**结果字段**（TestCaseReportDetail.vue:246/:297 播放钮），轮次标记取自
 * param_code 的 `@round:N` / `@overall` 后缀，回退 `round_number`；**不能**并进不按轮过滤的
 * 「结果音频」块（否则 7 轮用例会在每个 Tab 铺满全部音频）。
 * label 用原始参数名去掉内部后缀，轮次信息只在 chip 上展示一次（不重复）。
 */
function buildResultAudioFields(
  dto: CaseDetailDto,
  rows: CaseResultForReview[]
): CaseResultAudioField[] {
  return (dto.algorithm_results ?? [])
    .filter((r) => r.param_type === 'audio_file' && typeof r.value === 'string' && r.value)
    .map((r) => {
      const paramCode = r.param_code ?? ''
      const roundMatch = paramCode.match(/@round:(\d+)$/i)
      const overall = /@overall$/i.test(paramCode)
      const round = roundMatch
        ? Number(roundMatch[1])
        : overall
          ? null
          : (r.round_number ?? null)
      const base = paramCode.replace(/@round:\d+$/i, '').replace(/@overall$/i, '').trim()
      return {
        paramCode,
        label: base || r.label || paramCode || '音频',
        round,
        overall,
        dimensionName: r.dimension_name ?? null,
        // algorithm_results.device 是内部标识（实测 `9-pura90小艺-1.0.0`）→ 还原可读设备名
        deviceName: r.device ? resolveDeviceName(r.device, rows) || null : null,
        url: null,
        path: r.value as string,
      }
    })
}

/** 参考/输入音频（detail audio_list；音频库 id 用于 /audios/{id}/stream 取流） */
function buildReferenceAudios(dto: CaseDetailDto): CaseAudioResult[] {
  return (dto.audio_list ?? []).map((audio) => ({
    audioName: audio.filename || `音频 ${audio.id}`,
    deviceName: null,
    audioId: audio.id ?? null,
    // audio_list 项为 camelCase（roundNumber 1 起；旧用例可能缺省）
    round: audio.roundNumber ?? audio.round_number ?? null,
    url: audio.url ?? null,
    path: null,
  }))
}

/**
 * 用例执行详情 DTO → Domain（INT-1688）。
 * 真实契约：detail.devices 是**设备名字符串数组**；维度值只在 /results 结果行的 dimensions 里
 * （round_number: null=整体、0 起=第 n+1 轮）。因此这里把 detail（名称/维度配置/音频）与
 * results（结果行/维度值/ASR）组合成弹窗需要的设备×维度结构。
 */
export function caseDetailFromDto(
  dto: CaseDetailDto,
  results: CaseResultForReview[] = []
): CaseExecutionDetail {
  const resultRows = results ?? []
  /** 维度名 → 主/子层级信息（results dimensions；后端 ACL 现不下发 → 缺省按主维度平铺，V9.7.10 同口径） */
  const dimTypeByName = new Map<string, Pick<CaseMetricConfig, 'dimensionType' | 'parentDimensionName'>>()
  for (const row of resultRows) {
    for (const d of row.dimensions ?? []) {
      if (!dimTypeByName.has(d.name)) {
        dimTypeByName.set(d.name, {
          dimensionType: (d.dimensionType === 'sub' ? 'sub' : 'main') as 'main' | 'sub',
          parentDimensionName: d.parentDimensionName ?? undefined,
        })
      }
    }
  }
  const metricConfigs: CaseMetricConfig[] = (dto.metric_configs ?? []).map((c) => ({
    code: c.code,
    name: c.name,
    ...(c.unit != null ? { unit: c.unit } : {}),
    ...(c.decimal_places != null ? { decimalPlaces: c.decimal_places } : {}),
    // 具体用例视图用维度单位（score_unit，为空回退展示 unit）
    ...((c.score_unit ?? c.unit) != null ? { scoreUnit: c.score_unit ?? c.unit } : {}),
    ...(dimTypeByName.get(c.name) ?? {}),
  }))
  // /results 行按目标 id 索引（API 行 api_id / 设备行 device_id；同目标多条取首条）
  const rowByTargetKey = new Map<string, CaseResultForReview>()
  for (const row of resultRows) {
    if (row.deviceId != null && !rowByTargetKey.has(`device:${row.deviceId}`)) {
      rowByTargetKey.set(`device:${row.deviceId}`, row)
    }
    if (row.apiId != null && !rowByTargetKey.has(`api:${row.apiId}`)) {
      rowByTargetKey.set(`api:${row.apiId}`, row)
    }
  }

  // 用例级执行目标（含未执行目标）：详情内逐目标 Tab / 指标列 / 执行结果全量展示。
  // INT-2194：历史任务 targets 可能只下发占位行（target_name / device_id / api_id 全空，
  // 仅带执行状态）——没有目标身份，兜底成「设备 —」会与 detail.devices 的真实设备并列出
  // 幽灵列 / 目标 Tab，无执行数据的用例还会因此误判 hasDeviceTable、丢掉「暂无执行结果」空态；
  // 这类占位行直接丢弃（真实设备列由下方 detail.devices 回填）。
  const targets: CaseExecutionTarget[] = (dto.targets ?? [])
    .filter((t) => !!t.target_name || t.device_id != null || t.api_id != null)
    .map((t) => {
      const targetType: CaseExecutionTarget['targetType'] =
        t.target_type === 'api' ? 'api' : 'device'
      const routeId = t.device_id ?? (t.api_id != null ? String(t.api_id) : null)
      const row = rowByTargetKey.get(
        targetType === 'api'
          ? `api:${t.api_id ?? routeId ?? ''}`
          : `device:${t.device_id ?? ''}`
      )
      return {
        taskCaseId: t.task_case_id ?? null,
        targetType,
        targetName:
          t.target_name ||
          row?.deviceName ||
          row?.apiName ||
          `${TARGET_TYPE_LABELS[targetType]} ${routeId ?? UNKNOWN_TARGET_ID}`,
        deviceId: t.device_id ?? null,
        apiId: t.api_id ?? null,
        executionStatus: t.execution_status ?? row?.executionStatus ?? null,
        evaluationStatus: t.evaluation_status ?? null,
      }
    })

  // 目标列：优先 targets 全量（API + 设备）；旧契约无 targets 时退回 detail.devices /
  // 结果行 api_name·device_name（与报告侧按设备/API 资源合并对比同口径）
  const targetNames: string[] =
    targets.length > 0
      ? targets.map((t) => t.targetName)
      : dto.devices && dto.devices.length > 0
        ? [...dto.devices]
        : Array.from(
            new Set(
              resultRows
                .map((r) => r.apiName ?? r.deviceName)
                .filter((n): n is string => !!n)
            )
          )
  for (const name of dto.devices ?? []) {
    if (name && !targetNames.includes(name)) targetNames.push(name)
  }
  for (const row of resultRows) {
    const name = row.deviceName ?? row.apiName
    if (name && !targetNames.includes(name)) targetNames.push(name)
  }

  // 结果行按「目标名 + 结果类型」索引：同设备多结果类型（实时/最终/录音）不再互相覆盖
  const rowByTargetAndType = new Map<string, CaseResultForReview>()
  const resultTypesByName = new Map<string, string[]>()
  for (const row of resultRows) {
    const name = row.deviceName ?? row.apiName
    if (!name) continue
    const type = normalizeResultType(row.resultType)
    const key = `${name}\u0000${type}`
    if (!rowByTargetAndType.has(key)) rowByTargetAndType.set(key, row)
    const types = resultTypesByName.get(name) ?? []
    if (!types.includes(type)) types.push(type)
    resultTypesByName.set(name, types)
  }
  const targetByName = new Map(targets.map((t) => [t.targetName, t]))

  const toDevice = (baseName: string, resultType: string | null): CaseDeviceResult => {
    const row =
      resultType == null ? undefined : rowByTargetAndType.get(`${baseName}\u0000${resultType}`)
    const multipleTypes = (resultTypesByName.get(baseName)?.length ?? 0) > 1
    const metrics: CaseMetricPoint[] = (row?.dimensions ?? []).map((d) => ({
      dimension: d.name,
      // round_number 0 起 = 第 n+1 轮；null = 整体评估（无轮次标记）
      round: d.roundNumber == null ? undefined : d.roundNumber + 1,
      value: d.value == null ? '—' : String(d.value),
      // INT-2088：得分/错误（评分指标「得分 / 详情·错误」数据源）
      score: d.score ?? null,
      error: d.errorMessage ?? null,
    }))
    return {
      resultId: row?.id ?? null,
      deviceId: row?.deviceId ?? null,
      // 同名存在多种结果类型时列头追加「（实时/最终/录音/默认）」消歧
      deviceName:
        multipleTypes && resultType ? resultTypeColumnLabel(baseName, resultType) : baseName,
      resultType,
      // 未执行目标：/results 无行 → 取目标行执行状态（pending 等），不再一律 null
      executionStatus: row?.executionStatus ?? targetByName.get(baseName)?.executionStatus ?? null,
      metrics,
      asrReference: row?.asrResult ?? null,
      translationReference: row?.translationResult ?? null,
    }
  }

  const devices: CaseDeviceResult[] = targetNames.flatMap((targetName) => {
    const types = resultTypesByName.get(targetName) ?? []
    return types.length > 0
      ? types.map((type) => toDevice(targetName, type))
      : [toDevice(targetName, null)]
  })

  const resultAudios = buildResultAudios(dto, resultRows)
  const resultAudioFields = buildResultAudioFields(dto, resultRows)
  const referenceAudios = buildReferenceAudios(dto)
  const algorithmResults = (dto.algorithm_results ?? []).map((r) => ({
    paramCode: r.param_code,
    paramType: r.param_type ?? undefined,
    label: r.label ?? undefined,
    roundNumber: r.round_number ?? undefined,
    dimensionName: r.dimension_name ?? undefined,
    device: r.device ?? undefined,
    deviceId: r.device_id ?? undefined,
    resultType: r.result_type ?? undefined,
    value: r.value,
    rounds: r.rounds,
  }))

  return {
    caseId: dto.test_case_id,
    taskId: dto.task_id,
    // 后端实测返回 case_name（无 name 字段）；name 留底兼容
    name: dto.case_name ?? dto.name ?? '',
    executionStatus: dto.execution_status,
    evaluationStatus: dto.evaluation_status,
    errorMessage: dto.error_message ?? null,
    // INT-1066 返工 P3：后端 duration 为 null 时保持 null（头部不渲染「耗时」，旧 Vue 同口径）
    duration: dto.duration ?? null,
    score: dto.score,
    algorithmType: dto.algorithm_type ?? null,
    algorithmResults,
    metricConfigs,
    // 轮次 Tab 吸收结果字段（algorithm_results 的 @round 标记）/ 参考音频 / 参考参数的轮次
    // （照 V9.7.10 roundTabs 从指标 key + 字段提取轮次；多轮用例维度可能整体评估）
    roundTabs: buildRoundTabs(devices, metricConfigs, [
      ...resultAudioFields.map((a) => a.round),
      ...referenceAudios.map((a) => a.round),
      ...algorithmResults.flatMap((r) => [r.roundNumber ?? null, roundFromParamCode(r.paramCode)]),
      ...Object.keys(dto.reference_params ?? {}).map(roundFromParamCode),
    ]),
    devices,
    targets,
    resultAudios,
    resultAudioFields,
    referenceAudios,
    results: resultRows,
    // INT-2088：参考参数 / 字段映射（网关 detail 实测已下发；用例参数缺数据源 → 恒空）
    referenceParams: normalizeReferenceParams(dto),
    fieldMapping: {
      result: toFieldParamCodes(dto.field_mapping?.result),
      reference: toFieldParamCodes(dto.field_mapping?.reference),
    },
    caseParams: {},
  }
}

/** 参考参数 DTO → Domain（{code: {type,value,segments,text,json,...}} → 补 code 键，透传其余） */
function normalizeReferenceParams(dto: CaseDetailDto): Record<string, CaseReferenceParam> {
  const result: Record<string, CaseReferenceParam> = {}
  for (const [code, value] of Object.entries(dto.reference_params ?? {})) {
    if (!value || typeof value !== 'object') continue
    result[code] = { code, ...(value as Record<string, unknown>) }
  }
  return result
}

/** 字段映射项（param_code / source_param）→ param_code 清单（report 域 field_mappings 同口径） */
function toFieldParamCodes(items?: Array<Record<string, unknown>>): string[] {
  return (items ?? [])
    .map((f) =>
      typeof f?.param_code === 'string'
        ? f.param_code
        : typeof f?.source_param === 'string'
          ? f.source_param
          : ''
    )
    .filter(Boolean)
}

/** 用例 ID（后端不同来源可能为字符串或数字）→ Domain 统一字符串 */
function toCaseId(value?: string | number | null): string | null {
  return value == null || value === '' ? null : String(value)
}

/** 导入预览 DTO → Domain（duplicates 的 existingId 统一字符串，缺失计数按清单长度兜底） */
export function testCaseImportPreviewFromDto(
  dto: TestCaseImportPreviewDto | null | undefined
): TestCaseImportPreview {
  const duplicates: TestCaseImportDuplicate[] = (dto?.duplicates ?? []).map(
    (item) => ({
      row: item.row ?? 0,
      name: item.name ?? null,
      id: toCaseId(item.id),
      existingId: toCaseId(item.existingId),
      existingName: item.existingName ?? null,
      matchedBy: item.matchedBy ?? null,
    })
  )
  return {
    totalRows: dto?.totalRows ?? 0,
    duplicates,
    duplicateCount: dto?.duplicateCount ?? duplicates.length,
    duplicateScanTruncated: dto?.duplicateScanTruncated ?? false,
    errors: (dto?.errors ?? []).map((e) => String(e)),
    audioPackageCount: dto?.audioPackageCount ?? 0,
  }
}

/** 导入回执 DTO → Domain（snake_case 计数 → camelCase；音频四字段老后端/老包缺省） */
export function testCaseImportResultFromDto(
  dto: TestCaseImportResultDto | null | undefined
): TestCaseImportResult {
  return {
    importedCount: dto?.imported_count ?? 0,
    updatedCount: dto?.updated_count ?? 0,
    skippedCount: dto?.skipped_count ?? 0,
    copiedCount: dto?.copied_count ?? 0,
    errors: (dto?.errors ?? []).map((e) => String(e)),
    audioRegisteredCount: dto?.audio_registered_count ?? 0,
    audioReusedCount: dto?.audio_reused_count ?? 0,
    audioFailed: (dto?.audio_failed ?? [])
      .filter((item) => item?.source_id != null && item.source_id !== '')
      .map((item) => ({
        sourceId: String(item.source_id),
        reason: item.reason ? String(item.reason) : '未知原因',
      })),
    audioOrphanedIds: (dto?.audio_orphaned_ids ?? []).filter(
      (id) => typeof id === 'number'
    ),
  }
}

const EXPORT_JOB_STATUSES: readonly TestCaseExportJobStatus[] = [
  'queued',
  'running',
  'done',
  'failed',
  'expired',
]

const EXPORT_JOB_PHASES: readonly TestCaseExportJobPhase[] = [
  'fetching',
  'packaging',
  'uploading',
]

const EXPORT_MISSING_REASONS: readonly TestCaseExportMissingReason[] = [
  'not_found',
  'rpc_error',
]

const EXPORT_FORMATS: readonly TestCaseExportFormat[] = ['zip', 'json', 'xlsx']

function toJobStatus(value: unknown): TestCaseExportJobStatus {
  // 未知状态按 running 处理：宁可多轮询一次，也不要误判终态提前收尾
  return EXPORT_JOB_STATUSES.find((status) => status === value) ?? 'running'
}

function toJobPhase(value: unknown): TestCaseExportJobPhase | null {
  return EXPORT_JOB_PHASES.find((phase) => phase === value) ?? null
}

function toExportFormat(value: unknown): TestCaseExportFormat | null {
  return EXPORT_FORMATS.find((format) => format === value) ?? null
}

/**
 * 异步导出作业 DTO → Domain（INT-2315）。
 * 后端该端点不带 success 信封，字段为 snake_case；缺失的进度/结果/错误一律归一为 null，
 * 页面据此判空，不做假值填充。
 */
export function testCaseExportJobFromDto(
  dto: TestCaseExportJobDto | null | undefined,
  fallbackTaskId = ''
): TestCaseExportJob {
  const progressDto = dto?.progress
  const resultDto = dto?.result
  const errorDto = dto?.error
  return {
    taskId: dto?.task_id ?? fallbackTaskId,
    status: toJobStatus(dto?.status),
    phase: toJobPhase(dto?.phase),
    progress:
      progressDto == null
        ? null
        : {
            total: progressDto.total ?? 0,
            processed: progressDto.processed ?? 0,
            exported: progressDto.exported ?? 0,
            missing: (progressDto.missing ?? [])
              .filter((item) => typeof item?.id === 'string' && item.id !== '')
              .map((item) => ({
                id: String(item.id),
                reason:
                  EXPORT_MISSING_REASONS.find((reason) => reason === item.reason) ??
                  'not_found',
              })),
          },
    result:
      resultDto == null
        ? null
        : {
            format: toExportFormat(resultDto.format),
            filename: resultDto.filename ?? '',
            size: resultDto.size ?? null,
            downloadUrl:
              typeof resultDto.download_url === 'string' && resultDto.download_url
                ? resultDto.download_url
                : null,
          },
    error:
      errorDto == null
        ? null
        : {
            code: errorDto.code ?? null,
            message: errorDto.message ?? null,
          },
    total: dto?.total ?? null,
    createdAt: dto?.created_at ?? null,
    expiresAt: dto?.expires_at ?? null,
    pollAfterMs: dto?.poll_after_ms ?? null,
  }
}
