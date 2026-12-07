/**
 * 用例级报告卡片（15_报告域.md §3.5，TestCaseReportDetail 对位——七块复杂结构）。
 * 块一评分指标 / 块二多轮对话结果 / 块三执行结果（含参考数据、用例参数、评估结果、
 * 设备·API 执行结果、时间轴对比、音频时间轴、结果音频）+ 用例描述 + 详细日志。
 *
 * **轮次轴（INT-1774）**：块一/块三共享同一个 `activeRoundTab`。展开区场景由
 * `case-report-expanded.tsx` 注入（与叶表轮次 Tab 共用，一张卡一个轮次轴）；
 * 详情 Dialog 走 `CaseReportDetail`，自建一份、始终全显、不受叶表 Tab 影响。
 *
 * **INT-1738 §3.5.10 显示设置裁剪**：传入 `display`（区级一份状态）时按「卡片内容」一级开关 +
 * 「评估维度 / 轮次 / 资源」二级选择裁剪；不传（详情 Dialog §4.7）→ 全显七块。
 */
import { useId, useMemo, useState } from 'react'
import { FileText } from 'lucide-react'

import { Button } from '@/components/ui/button'
import type { ReportCaseItem, ReportDetailData } from '@/domain/models/report'
import {
  isBlockVisible,
  type CaseDisplaySettings,
} from '@/application/report-view/use-case-display-settings'
import { useCaseRoundTabs, type CaseRoundState } from '@/application/report-view/use-case-round-tabs'
import { caseResourceKeys } from '@/application/report-view/report-case-view-model'
import { exportShowMarker } from '@/features/report-view/export/export-markers'

import { getDeviceName, resourceColumnLabel } from './case-report-utils'
import { TargetFilterBar, matchTargetFilter, type TargetFilterValue } from './target-filter-bar'
import { MetricTable } from './metric-table'
import { MultiRoundResult } from './multi-round-result'
import { ExecutionResults } from './execution-results'

interface CaseReportDetailProps {
  caseItem: ReportCaseItem
  report: ReportDetailData
  /** 区级显示设置（不传 = 全显，详情 Dialog 口径） */
  display?: CaseDisplaySettings
  /** 隐藏全部内容时的「恢复默认」回调（§3.5.10 兜底） */
  onRestoreDisplay?: () => void
  /**
   * 导出态（INT-2434）：轮次 / 评估维度 / 设备·API 三类 Tab 打 `data-export-tab` 白名单标记，
   * 内容全量渲染并按轴打标记；克隆时 Tab 不再被当操作按钮剪掉，产物内由脚本纯 DOM 切换。
   */
  isExporting?: boolean
}

/**
 * 详情 Dialog 口径：自建一份轮次轴（全显、不受叶表 Tab 影响，§3.3.7）。
 * 展开区请直接用 `CaseReportDetailView` 并注入展开区容器的 `roundState`。
 */
export function CaseReportDetail({
  caseItem,
  report,
  display,
  onRestoreDisplay,
}: CaseReportDetailProps) {
  const roundState = useCaseRoundTabs(caseItem)
  return (
    <CaseReportDetailView
      caseItem={caseItem}
      report={report}
      display={display}
      onRestoreDisplay={onRestoreDisplay}
      roundState={roundState}
    />
  )
}

interface CaseReportDetailViewProps extends CaseReportDetailProps {
  /** 轮次轴状态（展开区注入，与叶表共用；详情 Dialog 自建） */
  roundState: CaseRoundState
}

export function CaseReportDetailView({
  caseItem,
  report,
  display,
  onRestoreDisplay,
  roundState,
  isExporting = false,
}: CaseReportDetailViewProps) {
  const settings = display
  // 导出内 Tab 组前缀（每张卡唯一，避免产物里跨卡联动）；React id 含冒号，属性值里去掉。
  // 只在导出态下发：正常页面的 Tab 不带导出标记（INT-2434 四轮审计遗留 1）。
  const exportGroupId = `case-${useId().replace(/[^A-Za-z0-9_-]/g, '')}`
  const exportGroup = isExporting ? exportGroupId : undefined
  const visible = (key: Parameters<typeof isBlockVisible>[1]) =>
    settings ? isBlockVisible(settings, key) : true

  const showMetric = visible('metricTable')
  const showMultiRound = visible('multiRound')
  const showExecution = visible('execution')
  const showDescription = visible('description')
  const showLogs = visible('logs')

  const nothingVisible =
    settings !== undefined &&
    !showMetric &&
    !showMultiRound &&
    !showExecution &&
    !showDescription &&
    !showLogs

  const resourceLogs = (caseItem as ReportCaseItem & { resourceLogs?: Record<string, string> })
    .resourceLogs

  // ── 一级目标筛选（设备/API × 结果类型），二级为轮次轴（roundState 既有）；hooks 必须在早退前 ──
  const [targetFilter, setTargetFilter] = useState<TargetFilterValue>({})
  const resourceKeys = useMemo(() => caseResourceKeys(caseItem), [caseItem])
  const headers = report.summary.resource_headers
  const scopedCaseItem = useMemo(
    // 导出态不裁剪：全部目标渲染出来，由导出脚本按目标 Tab 显示 / 隐藏
    () => (isExporting ? caseItem : scopeCaseItemByFilter(caseItem, headers, targetFilter)),
    [caseItem, headers, targetFilter, isExporting]
  )
  const scopedResourceLogs = useMemo(() => {
    if (isExporting) return resourceLogs
    if (!resourceLogs) return resourceLogs
    const hit = Object.entries(resourceLogs).filter(([resource]) =>
      matchTargetFilter(resource, headers, targetFilter)
    )
    return hit.length > 0 ? Object.fromEntries(hit) : resourceLogs
  }, [resourceLogs, headers, targetFilter, isExporting])

  if (nothingVisible) {
    return (
      <div className='bg-muted/40 text-muted-foreground flex flex-wrap items-center justify-between gap-2 rounded-lg px-3 py-2 text-xs'>
        <span>已按显示设置隐藏全部内容</span>
        {onRestoreDisplay && (
          <Button
            variant='outline'
            size='sm'
            className='h-7 px-2 text-xs'
            onClick={onRestoreDisplay}
          >
            恢复默认
          </Button>
        )}
      </div>
    )
  }

  return (
    <div className='space-y-4'>
      {/* 顶部资源筛选：设备/API（多选）× 结果类型（多选），收窄评分指标与以下全部模块 */}
      {!isExporting && (
        <TargetFilterBar
          resourceKeys={resourceKeys}
          headers={headers}
          selected={targetFilter}
          onChange={setTargetFilter}
        />
      )}

      {/* 块一：评分指标 */}
      {showMetric && (
        <section className='space-y-1.5'>
          <p className='text-sm font-semibold'>评分指标</p>
          <MetricTable
            caseItem={scopedCaseItem}
            report={report}
            resourceKeys={resourceKeys}
            roundTabs={roundState.roundTabs}
            activeRoundTab={roundState.activeRoundTab}
            setActiveRoundTab={roundState.setActiveRoundTab}
            currentRoundMetricKeys={roundState.currentRoundMetricKeys}
            noRoundSelected={roundState.noRoundSelected}
            display={settings}
            isExporting={isExporting}
            exportGroup={exportGroup}
          />
        </section>
      )}

      {/* 块二：多轮对话结果 */}
      {showMultiRound && <MultiRoundResult caseItem={scopedCaseItem} />}

      {/* 块三：执行结果（子项受「卡片内容 · 执行结果」子开关控制） */}
      {showExecution && (
        <ExecutionResults
          caseItem={scopedCaseItem}
          report={report}
          roundTabs={roundState.roundTabs}
          activeRoundTab={roundState.activeRoundTab}
          setActiveRoundTab={roundState.setActiveRoundTab}
          activeRoundTag={roundState.activeRoundTag}
          resourceKeys={resourceKeys}
          display={settings}
          isExporting={isExporting}
          exportGroup={exportGroup}
        />
      )}

      {/* 用例描述 */}
      {showDescription && caseItem.description && (
        <section className='space-y-1.5'>
          <p className='text-sm font-semibold'>用例描述</p>
          <p className='text-muted-foreground text-sm leading-relaxed'>{caseItem.description}</p>
        </section>
      )}

      {/* 详细日志（多资源日志不同时按资源分节，§3.3.7 合并口径） */}
      {showLogs && (
        <section className='space-y-1.5'>
          <p className='flex items-center gap-1.5 text-sm font-semibold'>
            <FileText aria-hidden='true' className='text-muted-foreground size-4' />
            详细日志
          </p>
          {scopedResourceLogs ? (
            <div className='space-y-2'>
              {Object.entries(scopedResourceLogs).map(([resource, logs]) => (
                <div
                  key={resource}
                  data-export-show={
                    isExporting
                      ? exportShowMarker(
                          `${exportGroup}-target`,
                          getDeviceName(resource, report.summary.resource_headers)
                        )
                      : undefined
                  }
                  className='space-y-1'
                >
                  <p className='text-muted-foreground text-xs font-medium'>
                    {resourceColumnLabel(resource, report.summary.resource_headers, resourceKeys)}
                  </p>
                  <pre className='bg-muted/40 overflow-x-auto rounded-lg border p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap'>
                    {logs || '暂无日志信息'}
                  </pre>
                </div>
              ))}
            </div>
          ) : (
            <pre className='bg-muted/40 overflow-x-auto rounded-lg border p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap'>
              {caseItem.logs ?? '暂无日志信息'}
            </pre>
          )}
        </section>
      )}
    </div>
  )
}

/**
 * 资源筛选作用域：按设备/API 与结果类型收窄 metrics 与 results。
 * 两项均为「全部」时返回原对象，保持现状。
 */
function scopeCaseItemByFilter(
  caseItem: ReportCaseItem,
  headers: ReportDetailData['summary']['resource_headers'],
  filter: TargetFilterValue
): ReportCaseItem {
  const all = filter.resources === undefined && filter.resultTypes === undefined
  if (all) return caseItem
  const keep = (resource: string | null | undefined) =>
    matchTargetFilter(String(resource ?? ''), headers ?? [], filter)
  const metrics: ReportCaseItem['metrics'] = Array.isArray(caseItem.metrics)
    ? caseItem.metrics.filter((group) => keep(group.resource))
    : Object.fromEntries(
        Object.entries(caseItem.metrics ?? {}).filter(([resource]) => keep(resource))
      )
  return {
    ...caseItem,
    metrics,
    results: (caseItem.results ?? []).filter((result) => keep(result.resource)),
  }
}
