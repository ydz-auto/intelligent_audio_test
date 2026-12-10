/**
 * 任务级报告面板（15_报告域.md §3.3，TaskReportPanel 对位）。
 * 分区顺序固定：总览 → 设备与API → 分析结论 → 对比表格（动态）→ 用例分组 → 用例标签 → 具体用例。
 */
import { useMemo, useState } from 'react'

import type { ReportDetailData } from '@/domain/models/report'
import { getValidResources } from '@/application/report-view/use-report-summary'
import {
  TargetFilterBar,
  type TargetFilterValue,
} from '../case-report-detail/target-filter-bar'

import { ReportOverviewCard } from './report-overview-card'
import { ReportResourceStats } from '../report-resource-stats'
import { AnalysisEditor } from './analysis-editor'
import { ComparisonTable } from './comparison-table'
import { CaseCategoryComparison } from './case-category-comparison'
import { CaseTagComparison } from './case-tag-comparison'
import { SpecificCaseComparison } from './specific-case-comparison'
import { TaskAnalysisCard } from '@/features/ai-analysis/components/task-analysis-card'

interface TaskReportPanelProps {
  report: ReportDetailData
  isExporting?: boolean
  editing: boolean
  /** report:update 权限（§6 RBAC：无权限 readonly 冻结快照，隐藏编辑钮） */
  canEdit: boolean
  onStartEditing: () => void
  onExitEditing: () => void
  onSaveAnalysis: (content: string) => void
}

/** 对比表格稳定 key（P3：弃 index key，避免表格排序/过滤后 React 状态串用；标题+列+首行内容指纹） */
function comparisonTableKey(table: { title: string; columns: { key: string }[]; data: Record<string, unknown>[] }): string {
  const columns = table.columns.map((c) => c.key).join(',')
  const head = table.data[0] ? Object.values(table.data[0]).join('|') : ''
  return `${table.title}:${columns}:${table.data.length}:${head}`
}

export function TaskReportPanel({
  report,
  isExporting,
  editing,
  canEdit,
  onStartEditing,
  onExitEditing,
  onSaveAnalysis,
}: TaskReportPanelProps) {
  const tables = report.summary.tables ?? []

  // 报告级资源筛选（设备/API × 结果类型）：总览、分组/标签对比矩阵与具体用例共用同一份筛选，
  // 避免各区块口径不一致（具体用例服务端 searchCases 返回全量，须在前端按资源收窄）。
  const [targetFilter, setTargetFilter] = useState<TargetFilterValue>({})
  const resourceKeys = useMemo(() => getValidResources(report.summary), [report.summary])
  // 导出态按全量渲染（与用例详情导出裁剪口径一致）
  const scopedFilter = isExporting ? {} : targetFilter

  return (
    <div className='space-y-6'>
      <TargetFilterBar
        resourceKeys={resourceKeys}
        headers={report.summary.resource_headers ?? []}
        selected={targetFilter}
        onChange={setTargetFilter}
      />

      {/* §3.3.1 总览 */}
      <section id='report-overview' className='scroll-mt-20 space-y-3'>
        <h3 className='text-sm font-semibold'>总览</h3>
        <ReportOverviewCard report={report} filter={scopedFilter} />
      </section>

      {/* §3.3.2 设备与 API */}
      <section id='report-resource-stats' className='scroll-mt-20'>
        <ReportResourceStats report={report} isExporting={isExporting} />
      </section>

      {/* §3.3.3 分析结论 */}
      <section id='report-conclusion' className='scroll-mt-20'>
        <AnalysisEditor
          title='分析结论'
          analysis={report.analysis}
          readonly={!canEdit}
          editing={editing}
          onStartEditing={onStartEditing}
          onExitEditing={onExitEditing}
          onSaveAnalysis={onSaveAnalysis}
        />
      </section>

      {/* LLM 任务总结（与人工「分析结论」并列，互不覆盖） */}
      {report.task_id != null && (
        <section id='report-ai-analysis' className='scroll-mt-20'>
          <TaskAnalysisCard taskId={report.task_id} />
        </section>
      )}

      {/* §3.3.4 对比表格（动态） */}
      {tables.length > 0 && (
        <section id='report-comparison-tables' className='scroll-mt-20 space-y-3'>
          <h3 className='text-sm font-semibold'>对比表格</h3>
          {tables.map((table) => (
            <ComparisonTable key={comparisonTableKey(table)} table={table} isExporting={isExporting} />
          ))}
        </section>
      )}

      {/* §3.3.5 按用例分组对比 */}
      <section id='report-case-category' className='scroll-mt-20'>
        <CaseCategoryComparison report={report} isExporting={isExporting} filter={scopedFilter} />
      </section>

      {/* §3.3.6 按用例标签对比 */}
      <section id='report-case-tag' className='scroll-mt-20'>
        <CaseTagComparison report={report} isExporting={isExporting} filter={scopedFilter} />
      </section>

      {/* §3.3.7 具体用例 */}
      <section id='report-specific-cases' className='scroll-mt-20'>
        <SpecificCaseComparison
          report={report}
          isExporting={isExporting}
          filter={scopedFilter}
        />
      </section>
    </div>
  )
}
