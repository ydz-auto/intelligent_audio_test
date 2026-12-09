/**
 * 分组/标签对比矩阵重算（application 层，15_报告域.md §3.3.5/3.3.6 平移）。
 * 从用例聚合：{分组|标签 : {资源 : {指标: 平均值, `${指标}_raw`: 原始值集合}}}——
 * 每分组/标签独立平均值（不共用），_raw 供正态分布图（§3.6）。
 */
import type {
  ReportCaseItem,
  ReportMetricConfig,
  ReportMetricValue,
  MetricMatrix,
  ReportSummary,
} from '@/domain/models/report'
import type { ReportCaseAveragesData } from '@/domain/models/report-statistics'

/** 用例指标读取（dict/list 双格式）→ 每资源指标值 */
export function extractCaseResourceMetrics(
  item: ReportCaseItem
): Record<string, Record<string, number>> {
  if (Array.isArray(item.metrics)) {
    const result: Record<string, Record<string, number>> = {}
    for (const group of item.metrics) {
      result[group.resource] = {}
      for (const m of group.metrics ?? []) result[group.resource][m.metric] = m.value
    }
    return result
  }
  return item.metrics
}

/** 每分组/标签独立平均值：MetricAccumulator 累加（sum/count → average，_raw 独立保存） */
export function buildCaseMetricMatrix(
  cases: ReportCaseItem[],
  /** 取分组键：category 或 单个 tag */
  groupKeyOf: (item: ReportCaseItem) => string[],
  allMetrics: ReportMetricConfig[]
): MetricMatrix {
  const matrix: MetricMatrix = {}
  for (const item of cases) {
    const keys = groupKeyOf(item)
    if (keys.length === 0) continue
    const resourceMetrics = extractCaseResourceMetrics(item)
    for (const key of keys) {
      const groupRow = matrix[key] ?? (matrix[key] = {})
      for (const [resource, metrics] of Object.entries(resourceMetrics)) {
        const resourceCol = groupRow[resource] ?? (groupRow[resource] = {})
        for (const metric of allMetrics) {
          const value = metrics[metric.name]
          if (value === undefined) continue
          const averageKey = metric.name
          const rawKey = `${metric.name}_raw`
          const prev = resourceCol[averageKey]
          const prevRaw = Array.isArray(resourceCol[rawKey]) ? (resourceCol[rawKey] as number[]) : []
          const count = (resourceCol[`${metric.name}_count`] as number | undefined) ?? 0
          const sum = (prev as number | undefined) ?? 0
          resourceCol[averageKey] = sum + value
          resourceCol[`${metric.name}_count`] = count + 1
          resourceCol[rawKey] = [...prevRaw, value]
        }
      }
    }
  }
  // 平均 = sum / count（每分组独立）
  for (const groupRow of Object.values(matrix)) {
    for (const resourceCol of Object.values(groupRow)) {
      for (const key of Object.keys(resourceCol)) {
        if (key.endsWith('_count')) {
          const count = resourceCol[key] as number
          const metric = key.replace('_count', '')
          if (count > 0 && typeof resourceCol[metric] === 'number') {
            resourceCol[metric] = (resourceCol[metric] as number) / count
          }
          delete resourceCol[key]
        }
      }
    }
  }
  return matrix
}

/** 矩阵读取：单分组×单资源×单指标（含 _raw 集合） */
export function readMatrixCell(
  matrix: MetricMatrix,
  group: string,
  resource: string,
  metric: string
): { average?: number; raw: number[] } {
  const resourceCol = matrix[group]?.[resource]
  if (!resourceCol) return { raw: [] }
  const raw = Array.isArray(resourceCol[`${metric}_raw`])
    ? (resourceCol[`${metric}_raw`] as number[])
    : []
  const average = typeof resourceCol[metric] === 'number' ? (resourceCol[metric] as number) : undefined
  return { average, raw }
}

/** 资源级原始值集合（raw_data → {metric: values[]}；供矩阵 _raw 合并，§3.6） */
function rawDataForResource(
  summary: ReportSummary,
  resource: string
): Record<string, number[]> {
  const group = summary.raw_data.find((r) => r.resource === resource)
  if (!group) return {}
  const map: Record<string, number[]> = {}
  for (const m of group.metrics) map[m.metric] = m.values
  return map
}

/** 优先级①：按用例标签对比矩阵（§3.3.6）——tag_metric_data 数组行 + raw_data `{metric}_raw` 合并 */
export function buildTagMatrixFromSummary(
  summary: ReportSummary,
  _allMetrics: ReportMetricConfig[]
): MetricMatrix {
  const matrix: MetricMatrix = {}
  for (const group of summary.tag_metric_data) {
    const resource = group.resource
    const rawValues = rawDataForResource(summary, resource)
    for (const tag of group.tags) {
      // 真实库存在 tag_name 为空的聚合行（INT-2089 实测报告 395 tag_metric_data 46 行全空）：
      // 空名标签无法展示，跳过避免矩阵出现 `null` / `undefined` 假行与 React key 冲突
      const name = tag.tag_name
      if (!name || !String(name).trim()) continue
      const row = matrix[name] ?? (matrix[name] = {})
      const col = row[resource] ?? (row[resource] = {})
      for (const m of tag.metrics) {
        col[m.metric] = m.value
        const raw = rawValues[m.metric] ?? []
        if (raw.length > 0) col[`${m.metric}_raw`] = raw
      }
    }
  }
  return matrix
}

/** 优先级①：按用例分组对比矩阵（§3.3.5）——metric_data categories[] 分类聚合 + raw_data 合并 */
export function buildCategoryMatrixFromSummary(
  summary: ReportSummary,
  _allMetrics: ReportMetricConfig[]
): MetricMatrix {
  const matrix: MetricMatrix = {}
  // 已知分组（case_categories 域模型 {category_name, category_id}；对齐 Vue extractInitialMetricData）
  const knownCategories = (summary.case_categories ?? [])
    .map((c) => c.category_name || c.category_id || '')
    .filter(Boolean)

  const fillRow = (
    row: Record<string, unknown>,
    resource: string,
    metrics: ReportMetricValue[] | undefined,
    rawValues: Record<string, number[]>
  ) => {
    const existing = row[resource]
    const col: Record<string, unknown> =
      typeof existing === 'object' && existing !== null
        ? (existing as Record<string, unknown>)
        : {}
    row[resource] = col
    for (const m of metrics ?? []) {
      col[m.metric] = m.value
      const raw = rawValues[m.metric] ?? []
      if (raw.length > 0) col[`${m.metric}_raw`] = raw
    }
  }

  for (const group of summary.metric_data) {
    if (!group) continue
    const resource = group.resource
    const rawValues = rawDataForResource(summary, resource)
    if (group.categories?.length) {
      for (const cat of group.categories) {
        const row = matrix[cat.categoryName] ?? (matrix[cat.categoryName] = {})
        fillRow(row, resource, cat.metrics, rawValues)
      }
    } else {
      // 扁平行（resource 级全局平均，无 category 维度）：复制到所有已知分组，
      // 保证按已知分组查找能命中（对齐 Vue extractInitialMetricData 兜底行为）
      const categories = knownCategories.length > 0 ? knownCategories : ['未分类']
      for (const category of categories) {
        const row = matrix[category] ?? (matrix[category] = {})
        fillRow(row, resource, group.metrics, rawValues)
      }
    }
  }
  return matrix
}

/** case-averages raw_data（[{resource, metrics:[{metric, values}]}]）→ {资源: {指标: 原始值[]}} */
function rawValuesFromAverages(rawData: unknown): Record<string, Record<string, number[]>> {
  const out: Record<string, Record<string, number[]>> = {}
  if (!Array.isArray(rawData)) return out
  for (const item of rawData) {
    if (!item || typeof item !== 'object') continue
    const group = item as Record<string, unknown>
    const resource = group.resource == null ? '' : String(group.resource)
    if (!resource) continue
    const perMetric = out[resource] ?? (out[resource] = {})
    const metrics = Array.isArray(group.metrics) ? group.metrics : []
    for (const entry of metrics) {
      if (!entry || typeof entry !== 'object') continue
      const m = entry as Record<string, unknown>
      const metric = m.metric == null ? '' : String(m.metric)
      if (!metric) continue
      perMetric[metric] = Array.isArray(m.values) ? (m.values as number[]) : []
    }
  }
  return out
}

/** 单资源指标写入矩阵行（值 + `_raw` 原始值集合；与快照矩阵同口径） */
function fillResourceMetrics(
  row: Record<string, Record<string, number | number[]>>,
  resource: string,
  metrics: Array<{ metric: string; value: number }> | undefined,
  rawValues: Record<string, number[]>
): void {
  const col = row[resource] ?? (row[resource] = {})
  for (const m of metrics ?? []) {
    col[m.metric] = m.value
    const raw = rawValues[m.metric] ?? []
    if (raw.length > 0) col[`${m.metric}_raw`] = raw
  }
}

/**
 * 筛选聚合①：case-averages metric_data（分组×资源）→ 矩阵。
 * 对齐 Vue extractInitialMetricData：categories[] 逐分类落行；扁平行（无分组维度）复制到已知分组。
 */
export function buildCategoryMatrixFromCaseAverages(
  averages: ReportCaseAveragesData,
  knownCategories: string[] = []
): MetricMatrix {
  const matrix: MetricMatrix = {}
  const rawMap = rawValuesFromAverages(averages.rawData)
  const known = knownCategories.filter(Boolean)
  for (const group of averages.metricData) {
    if (!group) continue
    const resource = group.resource
    const rawValues = rawMap[resource] ?? {}
    if (group.categories?.length) {
      for (const cat of group.categories) {
        const name = cat.categoryName
        if (!name || !String(name).trim()) continue
        const row = matrix[name] ?? (matrix[name] = {})
        fillResourceMetrics(row, resource, cat.metrics, rawValues)
      }
    } else {
      const categories = known.length > 0 ? known : ['未分类']
      for (const category of categories) {
        const row = matrix[category] ?? (matrix[category] = {})
        fillResourceMetrics(row, resource, group.metrics, rawValues)
      }
    }
  }
  return matrix
}

/**
 * 筛选聚合②：case-averages tag_metric_data（标签×资源）→ 矩阵。
 * 对齐 Vue extractInitialTagMetricData：按标签名逐行落值，空名标签跳过。
 */
export function buildTagMatrixFromCaseAverages(averages: ReportCaseAveragesData): MetricMatrix {
  const matrix: MetricMatrix = {}
  const rawMap = rawValuesFromAverages(averages.rawData)
  for (const group of averages.tagMetricData ?? []) {
    if (!group) continue
    const resource = group.resource
    const rawValues = rawMap[resource] ?? {}
    for (const tag of group.tags) {
      const name = tag.tagName
      if (!name || !String(name).trim()) continue
      const row = matrix[name] ?? (matrix[name] = {})
      fillResourceMetrics(row, resource, tag.metrics, rawValues)
    }
  }
  return matrix
}
