/**
 * 分组/标签对比矩阵展示（15_报告域.md §3.6：每个评估维度一个 .metric-container）。
 * 显示类型切换：表格 / 柱状图 / 折线图 / 雷达图 / 正态分布图（默认表格）。
 * 单元格 formatMetricForDisplay + 单位；表头/单元格可编辑（commitEditCategory 重命名分组键——
 * 演示态本地改，编辑持久化见 use-report-summary-edit）。
 */
import { ChevronDown } from 'lucide-react'
import { Fragment, useMemo, useState } from 'react'

import { cn } from '@/lib/utils'
import { Input } from '@/components/ui/input'
import type { MetricMatrix, ReportMetricConfig } from '@/domain/models/report'
import { useReportCharts, type DisplayType } from '@/application/report-view/use-report-charts'
import { formatMetricForDisplay, getMetricUnit } from '@/application/report-view/use-report-summary'
import { readMatrixCell } from '@/application/report-view/case-matrix'
import { DISPLAY_TYPE_OPTIONS } from '@/application/report-view/use-case-category-comparison'

import { ReportChart } from '@/components/common/report-chart'

interface MetricMatrixTableProps {
  metric: ReportMetricConfig
  matrix: MetricMatrix
  groups: string[]
  resources: string[]
  displayType: DisplayType
  onDisplayTypeChange: (type: DisplayType) => void
  /** 导出模式（强制展开卡片；视图保持页面当前选择，canvas 图表静态化为内联图） */
  isExporting?: boolean
  /** 分组/标签重命名映射（old → new；矩阵键保持原名，展示名跟随映射） */
  groupLabels?: Record<string, string>
  /** 表头/单元格重命名（分组名/资源 label 编辑） */
  onRename?: (group: string, resource: string | undefined, next: string) => void
  /**
   * 表格行按组头分区（INT-504 标签分类体系）：分类段头行 + 组内标签行；
   * 仅影响表格渲染（图表 series 仍按 groups 平铺、每标签独立均值）。
   */
  groupSections?: Array<{ label: string; groups: string[] }>
}

export function MetricMatrixTable({
  metric,
  matrix,
  groups,
  resources,
  displayType,
  onDisplayTypeChange,
  isExporting,
  groupLabels,
  onRename,
  groupSections,
}: MetricMatrixTableProps) {
  const [collapsed, setCollapsed] = useState(false)
  const [editingGroup, setEditingGroup] = useState<string | null>(null)
  const [editValue, setEditValue] = useState('')
  const [editingResource, setEditingResource] = useState<string | null>(null)
  const [editResourceValue, setEditResourceValue] = useState('')
  const { series, distribution } = useReportCharts(matrix, groups, resources, metric.name, displayType)
  // 导出态只强制展开卡片；视图仍按页面当前选择（表格/柱状图/折线图…），图表由 canvas 静态化
  const forceExpanded = Boolean(isExporting)
  const isDistribution = displayType === 'distribution'

  const startRename = (group: string) => {
    if (!onRename) return
    setEditingGroup(group)
    setEditValue(groupLabels?.[group] ?? group)
  }
  const commitRename = () => {
    if (editingGroup && onRename && editValue.trim()) {
      const current = groupLabels?.[editingGroup] ?? editingGroup
      if (editValue.trim() !== current) {
        onRename(editingGroup, undefined, editValue.trim())
      }
    }
    setEditingGroup(null)
  }

  /** 资源表头 label 编辑（§3.6：commitEditResource → resourceHeaders[].label） */
  const startResourceRename = (resource: string) => {
    if (!onRename) return
    setEditingResource(resource)
    setEditResourceValue(resource)
  }
  const commitResourceRename = () => {
    if (editingResource && onRename && editResourceValue.trim()) {
      if (editResourceValue.trim() !== editingResource) {
        onRename(editingResource, editingResource, editResourceValue.trim())
      }
    }
    setEditingResource(null)
  }

  /** 表格数据行模型（不含段头；INT-504 分类段头随首行渲染；无 groupSections 时全为普通行） */
  const tableGroups = useMemo(() => {
    if (!groupSections) {
      return groups.map((group) => ({
        section: null as string | null,
        group,
        cells: resources.map((resource) =>
          readMatrixCell(matrix, group, resource, metric.name)
        ),
      }))
    }
    return groupSections.flatMap((section) =>
      section.groups.map((group) => ({
        section: section.label,
        group,
        cells: resources.map((resource) =>
          readMatrixCell(matrix, group, resource, metric.name)
        ),
      }))
    )
  }, [groupSections, groups, matrix, resources, metric.name])

  // 表格分页（长矩阵行数过多；图表/导出不受影响）
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const totalRows = tableGroups.length
  const pageCount = Math.max(1, Math.ceil(totalRows / pageSize))
  const currentPage = Math.min(page, pageCount)
  const pageRows = isExporting
    ? tableGroups
    : tableGroups.slice((currentPage - 1) * pageSize, currentPage * pageSize)
  const showPagination = !isExporting && totalRows > 10

  const unit = metric.unit ?? getMetricUnit([], metric.name)

  return (
    <div className='rounded-xl border'>
      <div className='flex flex-wrap items-center justify-between gap-2 px-3 pt-3'>
        <button
          type='button'
          data-export-keep-text=''
          className='flex items-center gap-1 text-sm font-medium'
          onClick={() => !forceExpanded && setCollapsed((v) => !v)}
        >
          {metric.name} 对比（单位：{unit || '—'}）
          {!forceExpanded && (
            <ChevronDown
              aria-hidden='true'
              className={cn('text-muted-foreground size-4 transition-transform', collapsed && 'rotate-180')}
            />
          )}
        </button>
        <div className='flex flex-wrap gap-1'>
          {DISPLAY_TYPE_OPTIONS.map((option) => (
            <button
              key={option.value}
              type='button'
              className={cn(
                'rounded-md px-2 py-1 text-xs transition-colors',
                displayType === option.value
                  ? 'bg-primary text-primary-foreground'
                  : 'text-muted-foreground hover:bg-muted'
              )}
              onClick={() => onDisplayTypeChange(option.value)}
            >
              {option.label}
            </button>
          ))}
        </div>
      </div>

      {(!collapsed || forceExpanded) && (
        <div className='p-3'>
          {displayType === 'table' ? (
            <div className='rounded-lg border'>
              <div className='overflow-x-auto'>
              <table className='w-full min-w-[420px] text-sm'>
                <thead>
                  <tr className='text-muted-foreground border-b bg-muted/30'>
                    <th className='px-3 py-2 text-left font-medium'>
                      {metric.dimension_type === 'sub' ? '子维度' : '分组'}
                    </th>
                    {resources.map((resource) => (
                      <th key={resource} className='px-3 py-2 text-left font-medium'>
                        {editingResource === resource ? (
                          <Input
                            autoFocus
                            value={editResourceValue}
                            onChange={(e) => setEditResourceValue(e.target.value)}
                            onBlur={commitResourceRename}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') commitResourceRename()
                              if (e.key === 'Escape') setEditingResource(null)
                            }}
                            aria-label='重命名资源'
                            className='h-7 w-36 text-xs'
                          />
                        ) : onRename ? (
                          <button
                            type='button'
                            data-export-keep-text=''
                            className='hover:text-foreground text-muted-foreground text-left transition-colors'
                            onClick={() => startResourceRename(resource)}
                            title='点击重命名资源'
                          >
                            {resource}
                          </button>
                        ) : (
                          resource
                        )}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {pageRows.map((row, index) => {
                    // 分类段头：每页首行或段名变化处补一行（跨页时下一页重复段头）
                    const showSection =
                      row.section != null && row.section !== pageRows[index - 1]?.section
                    const group = row.group
                    return (
                      <Fragment key={`${row.section ?? ''}:${group}`}>
                        {showSection && (
                          <tr className='border-b bg-muted/40'>
                            <td
                              colSpan={resources.length + 1}
                              className='px-3 py-1.5 text-xs font-semibold'
                            >
                              {row.section}
                            </td>
                          </tr>
                        )}
                        <tr className='hover:bg-muted/30 border-b last:border-0'>
                          <td className='px-3 py-2 text-sm font-medium'>
                            {editingGroup === group ? (
                              <Input
                                autoFocus
                                value={editValue}
                                onChange={(e) => setEditValue(e.target.value)}
                                onBlur={commitRename}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter') commitRename()
                                  if (e.key === 'Escape') setEditingGroup(null)
                                }}
                                aria-label='重命名分组'
                                className='h-7 w-44 text-xs'
                              />
                            ) : onRename ? (
                              <button
                                type='button'
                                data-export-keep-text=''
                                className='hover:text-foreground text-muted-foreground text-left transition-colors'
                                onClick={() => startRename(group)}
                                title='点击重命名分组'
                              >
                                {groupLabels?.[group] ?? group}
                              </button>
                            ) : (
                              groupLabels?.[group] ?? group
                            )}
                          </td>
                          {row.cells.map((cell, i) => (
                            <td key={i} className='px-3 py-2 font-mono text-xs tabular-nums'>
                              {formatMetricForDisplay(cell.average)}
                              {unit && <span className='text-muted-foreground ms-0.5'>{unit}</span>}
                            </td>
                          ))}
                        </tr>
                      </Fragment>
                    )
                  })}
                </tbody>
              </table>
              </div>
              {showPagination && (
                <div className='flex flex-wrap items-center justify-between gap-2 border-t px-3 py-2 text-xs'>
                  <span className='text-muted-foreground'>共 {totalRows} 项</span>
                  <div className='flex items-center gap-2'>
                    <select
                      aria-label='每页条数'
                      value={pageSize}
                      onChange={(e) => {
                        setPageSize(Number(e.target.value))
                        setPage(1)
                      }}
                      className='rounded-md border bg-transparent px-1.5 py-1'
                    >
                      {[10, 20, 50].map((size) => (
                        <option key={size} value={size}>
                          {size} 条/页
                        </option>
                      ))}
                    </select>
                    <button
                      type='button'
                      className='hover:bg-muted rounded-md px-2 py-1 disabled:opacity-40'
                      disabled={currentPage <= 1}
                      onClick={() => setPage(currentPage - 1)}
                    >
                      上一页
                    </button>
                    <span className='text-muted-foreground'>
                      {currentPage} / {pageCount}
                    </span>
                    <button
                      type='button'
                      className='hover:bg-muted rounded-md px-2 py-1 disabled:opacity-40'
                      disabled={currentPage >= pageCount}
                      onClick={() => setPage(currentPage + 1)}
                    >
                      下一页
                    </button>
                  </div>
                </div>
              )}
              {totalRows === 0 && (
                <p className='text-muted-foreground p-6 text-center text-sm'>暂无数据</p>
              )}
            </div>
          ) : (
            <ReportChart
              title={isDistribution ? '正态分布分析' : `${metric.name} 对比`}
              subtitle={isDistribution ? `不同区间的${metric.name}，每资源独立系列` : `单位：${unit || '—'} · 每资源独立系列`}
              type={displayType === 'distribution' ? 'distribution' : (displayType === 'bar' ? 'bar' : displayType === 'line' ? 'line' : 'radar')}
              series={series}
              distribution={distribution}
              xAxisTitle={isDistribution ? `不同区间的${metric.name}` : undefined}
              height={280}
            />
          )}
        </div>
      )}
    </div>
  )
}
