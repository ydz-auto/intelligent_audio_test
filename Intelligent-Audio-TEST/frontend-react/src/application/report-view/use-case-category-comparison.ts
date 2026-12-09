/**
 * 按用例分组对比（application 层，15_报告域.md §3.3.5）。
 * 矩阵数据源优先级：① 后端 metric_data/case_categories ② summary.cases 重算
 * （分组取 caseItem.category，缺省「未分类」）。显示类型切换：表格/柱状/折线/雷达/正态分布图。
 */
import { useMemo, useState } from 'react'

import type {
  MetricMatrix,
  ReportDetailData,
  ReportMetricConfig,
} from '@/domain/models/report'
import { fetchCaseAverages } from '@/infrastructure/api/reports-api'
import {
  buildCaseMetricMatrix,
  buildCategoryMatrixFromCaseAverages,
  buildCategoryMatrixFromSummary,
} from './case-matrix'

export type DisplayType = 'table' | 'bar' | 'line' | 'radar' | 'distribution'

export const DISPLAY_TYPE_OPTIONS: { value: DisplayType; label: string }[] = [
  { value: 'table', label: '表格' },
  { value: 'bar', label: '柱状图' },
  { value: 'line', label: '折线图' },
  { value: 'radar', label: '雷达图' },
  { value: 'distribution', label: '正态分布图' },
]

export function useCaseCategoryComparison(report: ReportDetailData) {
  const summary = report.summary
  const allMetrics: ReportMetricConfig[] = summary.all_metrics
  const [activeDisplayType, setActiveDisplayType] = useState<DisplayType>('table')
  // 表单草稿态（筛选卡绑定；「应用筛选」提交后才生效）
  const [selectedMetrics, setSelectedMetrics] = useState<string[]>([])
  const [selectedGroups, setSelectedGroups] = useState<string[]>([])
  const [selectedTags, setSelectedTags] = useState<string[]>([])
  const [keyword, setKeyword] = useState('')
  // 已应用态（驱动结果）
  const [appliedMetrics, setAppliedMetrics] = useState<string[]>([])
  const [appliedGroups, setAppliedGroups] = useState<string[]>([])
  const [appliedKeyword, setAppliedKeyword] = useState('')
  // 筛选聚合结果（POST /reports/case-averages，V9.7.10 同口径）；null=未筛选，用快照矩阵
  const [remoteMatrix, setRemoteMatrix] = useState<MetricMatrix | null>(null)
  const [filtering, setFiltering] = useState(false)

  const groupKeys = useMemo(
    () => summary.case_categories.map((c) => c.category_name ?? c.category_id ?? ''),
    [summary.case_categories]
  )

  /** 全量标签（all_case_tags[含分类] + all_tags 兼容旧名 + tag_metric_data 提取；去重） */
  const allTags = useMemo(() => {
    const set = new Set<string>()
    for (const t of summary.all_case_tags ?? []) set.add(t.tag_name)
    for (const t of summary.all_tags ?? []) set.add(t.tag_name)
    for (const group of summary.tag_metric_data) {
      for (const tag of group.tags) set.add(tag.tag_name)
    }
    return [...set]
  }, [summary])

  const matrix: MetricMatrix = useMemo(() => {
    // 筛选聚合结果优先（服务端按分组/标签过滤用例后重算，对齐 V9.7.10 applyFilters）
    if (remoteMatrix) return remoteMatrix
    // 优先级①：后端 metric_data categories[] 分类聚合（raw_data `{metric}_raw` 合并，§3.6）
    const categoryMatrix = buildCategoryMatrixFromSummary(summary, allMetrics)
    if (Object.keys(categoryMatrix).length > 0) return categoryMatrix
    // 优先级②：summary.cases 重算（分组取 caseItem.category，缺省「未分类」）
    const cases = summary.cases ?? []
    return buildCaseMetricMatrix(
      cases,
      (item) => [item.category ?? '未分类'],
      allMetrics
    )
  }, [summary, allMetrics, remoteMatrix])

  const filteredGroups = useMemo(() => {
    // 行集合对齐 V9.7.10：未筛选时用报告分组全集（快照 matrix 缺分类时也能列出分组）
    const all = groupKeys.length > 0 ? groupKeys : Object.keys(matrix)
    if (appliedGroups.length > 0) return appliedGroups
    if (appliedKeyword) return all.filter((g) => g.includes(appliedKeyword))
    return all
  }, [matrix, groupKeys, appliedGroups, appliedKeyword])

  const availableMetrics = useMemo(
    () => allMetrics.map((m) => m.name),
    [allMetrics]
  )
  const effectiveMetrics =
    appliedMetrics.length > 0 ? appliedMetrics : availableMetrics

  /**
   * 「应用筛选」：提交表单草稿；分组/标签筛选走后端聚合（POST /reports/case-averages），
   * 避免从快照 cases[].tags 前端手写平均导致筛选为空/口径偏差（V9.7.10 同实现）。
   * 返回是否成功，供卡片提示。
   */
  const applyFilters = async (): Promise<boolean> => {
    setAppliedKeyword(keyword)
    setAppliedGroups(selectedGroups)
    setAppliedMetrics(selectedMetrics)
    if (selectedGroups.length === 0 && selectedTags.length === 0) {
      setRemoteMatrix(null)
      return true
    }
    setFiltering(true)
    try {
      // 「未标记」不是真实标签，转为 includeUntagged（对齐 V9.7.10）
      const includeUntagged =
        selectedTags.includes('未标记') || selectedTags.includes('无标签')
      const tags = selectedTags.filter((t) => t !== '未标记' && t !== '无标签')
      const averages = await fetchCaseAverages(report.task_id, {
        reportId: report.id,
        categories: selectedGroups,
        tags,
        includeUntagged,
      })
      const next = buildCategoryMatrixFromCaseAverages(averages, groupKeys)
      // 空结果守卫（V9.7.10）：API 返回空矩阵时保留默认值，不清空为 0
      if (Object.keys(next).length > 0) setRemoteMatrix(next)
      return true
    } catch {
      // 后端聚合失败保留原矩阵（与 V9.7.10 降级一致）
      return false
    } finally {
      setFiltering(false)
    }
  }

  /** 「重置」：清空草稿与已应用条件 */
  const resetFilters = () => {
    setKeyword('')
    setSelectedGroups([])
    setSelectedTags([])
    setSelectedMetrics([])
    setAppliedKeyword('')
    setAppliedGroups([])
    setAppliedMetrics([])
    setRemoteMatrix(null)
  }

  return {
    groupKeys,
    allTags,
    matrix,
    filteredGroups,
    allMetrics,
    availableMetrics,
    selectedMetrics,
    setSelectedMetrics,
    selectedGroups,
    setSelectedGroups,
    selectedTags,
    setSelectedTags,
    keyword,
    setKeyword,
    activeDisplayType,
    setActiveDisplayType,
    effectiveMetrics,
    filtering,
    applyFilters,
    resetFilters,
  }
}
