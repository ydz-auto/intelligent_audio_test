/**
 * 按用例标签对比（15_报告域.md §3.3.6，CaseTagComparison 对位）。
 * 标签筛选器按分类分组展示（分类组头 + 组内标签，标签带 category_id/category_name）；
 * 矩阵行按单标签独立均值；+ 评估维度多选 + 每维度矩阵（表格/图表）。
 * 「应用筛选」提交草稿条件生效（draft→applied）；标签名可点击内联重命名 → 防抖 PUT 回写
 * （useReportSummaryEdit，§3.6/验收 #3）。
 */
import { ChevronDown, Search } from 'lucide-react'
import { useCallback, useMemo, useState } from 'react'
import { toast } from 'sonner'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import { Checkbox } from '@/components/ui/checkbox'
import { useCaseTagComparison } from '@/application/report-view/use-case-tag-comparison'
import { useReportFilterTaxonomy } from '@/application/report-view/use-report-filter-taxonomy'
import { getValidResources } from '@/application/report-view/use-report-summary'
import { useReportSummaryEdit } from '@/application/report-view/use-report-summary-edit'
import type { ReportDetailData, ReportTag } from '@/domain/models/report'
import { cn } from '@/lib/utils'

import { FilterDimensionTree } from './filter-dimension-tree'
import { MetricMatrixTable } from './metric-matrix-table'
import { MultiSelectFilter, SelectedConditionsBar } from './multi-select-filter'
import {
  matchTargetFilter,
  type TargetFilterValue,
} from '../case-report-detail/target-filter-bar'

export function CaseTagComparison({
  report,
  isExporting,
  filter,
}: {
  report: ReportDetailData
  isExporting?: boolean
  /** 报告级资源筛选（设备/API × 结果类型）；导出态忽略 */
  filter?: TargetFilterValue
}) {
  const {
    allTags,
    tagGroups,
    groupKeys,
    matrix,
    comparableTags,
    filteredTags,
    allMetrics,
    availableMetrics,
    selectedMetrics,
    setSelectedMetrics,
    selectedTags,
    setSelectedTags,
    selectedGroups,
    setSelectedGroups,
    activeDisplayType,
    setActiveDisplayType,
    effectiveMetrics,
    filtering,
    applyFilters,
    resetFilters,
  } = useCaseTagComparison(report)
  /** 报告级资源筛选（导出态忽略）：矩阵列按设备/API × 结果类型收窄，与总览/具体用例同口径 */
  const effectiveFilter = useMemo(() => (isExporting ? {} : (filter ?? {})), [isExporting, filter])
  /** 稳定引用：每次渲染新建数组会让每个维度矩阵重算图表数据 */
  const resources = useMemo(() => {
    const headers = report.summary.resource_headers ?? []
    return getValidResources(report.summary).filter((r) =>
      matchTargetFilter(r, headers, effectiveFilter)
    )
  }, [report.summary, effectiveFilter])
  /** 评估维度三级树（分类 → 主维度 → 子维度；只影响展示，不改筛选请求） */
  const taxonomy = useReportFilterTaxonomy(
    availableMetrics,
    allMetrics,
    allTags,
    allTags.map((tag) => tag.tag_name)
  )
  const [collapsed, setCollapsed] = useState(false)
  /** 标签筛选关键词（标签名/分类名命中；无命中的分类整组隐藏） */
  const [tagKeyword, setTagKeyword] = useState('')
  const { scheduleSaveSummary } = useReportSummaryEdit(report.id)

  // 标签重命名本地映射（old→new；矩阵键保持原名，展示名跟随）
  const [renames, setRenames] = useState<Record<string, string>>({})

  const handleRename = useCallback(
    (tag: string, resource: string | undefined, next: string) => {
      // 资源表头 label 编辑（§3.6 commitEditResource → resourceHeaders[].label → 防抖 PUT）
      if (resource !== undefined) {
        scheduleSaveSummary({
          resourceHeaders: report.summary.resource_headers.map((h) =>
            h.key === resource || h.label === resource || h.name === resource
              ? { ...h, label: next }
              : h
          ),
        })
        return
      }
      setRenames((prev) => ({ ...prev, [tag]: next }))
      const renameIn = (list: ReportTag[]) =>
        list.map((t) => (t.tag_name === tag ? { ...t, tag_name: next } : t))
      // 持久化：更新源 allCaseTags + allTags 中对应标签名 → 200ms 防抖 → PUT /reports/{id}
      scheduleSaveSummary({
        allCaseTags: renameIn(report.summary.all_case_tags ?? []),
        allTags: renameIn(report.summary.all_tags ?? []),
      })
    },
    [report.summary.all_case_tags, report.summary.all_tags, report.summary.resource_headers, scheduleSaveSummary]
  )

  const showTags = useMemo(() => filteredTags, [filteredTags])

  /** 关键词过滤标签分组（分类名整体命中保留整组；无命中分类隐藏）。
   *  comparableTags 取自全量标签（all_case_tags 等），筛选后不收缩筛选项。 */
  const filteredTagGroups = useMemo(() => {
    const kw = tagKeyword.trim().toLowerCase()
    return tagGroups
      .flatMap(([category, tags]) => {
        const inScope = tags.filter((tag) => comparableTags.has(tag.tag_name))
        if (inScope.length === 0) return []
        const categoryHit = category.toLowerCase().includes(kw)
        if (!kw || categoryHit) return [[category, inScope] as const]
        const matched = inScope.filter((tag) => tag.tag_name.toLowerCase().includes(kw))
        if (matched.length === 0) return []
        return [[category, matched] as const]
      })
  }, [tagGroups, tagKeyword, comparableTags])

  /** 矩阵行按分类分区（INT-504：组头=分类名，组内每标签独立均值；无分类兜底「其他」） */
  const matrixSections = useMemo(() => {
    const catOf = new Map<string, string>()
    for (const tag of allTags) catOf.set(tag.tag_name, tag.category_name ?? '其他')
    const map = new Map<string, string[]>()
    for (const tag of showTags) {
      const cat = catOf.get(tag) ?? '其他'
      const list = map.get(cat) ?? []
      list.push(tag)
      map.set(cat, list)
    }
    return [...map.entries()].map(([label, tags]) => ({ label, groups: tags }))
  }, [allTags, showTags])

  return (
    <Collapsible open={!collapsed || isExporting} onOpenChange={setCollapsed} className='space-y-3'>
      <div className='flex items-center justify-between'>
        <CollapsibleTrigger
          render={<Button variant='ghost' size='sm' className='text-foreground -ml-2 h-8' />}
        >
          <span className='flex items-center gap-2 text-sm font-semibold'>
            按用例标签对比
            <Badge variant='secondary' className='font-mono tabular-nums'>
              {showTags.length}
            </Badge>
          </span>
          <ChevronDown
            aria-hidden='true'
            className={cn('text-muted-foreground size-4 transition-transform', collapsed && 'rotate-180')}
          />
        </CollapsibleTrigger>
      </div>

      <CollapsibleContent className='space-y-3'>
        {/* 标签筛选卡（按分类分组）+ 用例分组多选（§3.3.6 筛选卡；导出快照里整块隐藏，
            避免留下没有输入框的空表单骨架） */}
        <div className='rounded-xl border p-3' data-export-hide>
          <p className='text-muted-foreground text-xs'>用例标签（按分类分组）：</p>
          {/* 标签筛选搜索（长标签列表按名过滤；分类无命中整组隐藏） */}
          <div className='mt-1.5 flex items-center gap-2'>
            <div className='relative min-w-0 flex-1'>
              <Search
                aria-hidden='true'
                className='text-muted-foreground absolute start-2 top-1/2 size-3 -translate-y-1/2'
              />
              <Input
                value={tagKeyword}
                onChange={(e) => setTagKeyword(e.target.value)}
                placeholder='搜索用例标签'
                aria-label='搜索用例标签'
                className='h-7 max-w-52 ps-6 text-xs'
              />
            </div>
            <span className='text-muted-foreground shrink-0 text-xs tabular-nums'>
              已选 {selectedTags.length}
            </span>
          </div>
          {filteredTagGroups.length === 0 ? (
            <p className='text-muted-foreground py-2 text-center text-xs'>无匹配标签</p>
          ) : (
            <div className='mt-2 max-h-48 space-y-2 overflow-y-auto pe-1'>
              {filteredTagGroups.map(([category, tags]) => (
                <div key={category}>
                  <p className='text-muted-foreground text-xs font-medium'>{category}</p>
                  <div className='mt-1 flex flex-wrap gap-x-4 gap-y-1'>
                    {tags.map((tag) => (
                      <label key={tag.tag_id ?? tag.tag_name} className='flex items-center gap-1.5 text-xs'>
                        <Checkbox
                          checked={selectedTags.includes(tag.tag_name)}
                          onCheckedChange={(checked) => {
                            setSelectedTags((prev) =>
                              checked ? [...prev, tag.tag_name] : prev.filter((t) => t !== tag.tag_name)
                            )
                          }}
                        />
                        {renames[tag.tag_name] ?? tag.tag_name}
                      </label>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
          <div className='mt-2 space-y-1.5 border-t pt-2'>
            {/* 多选组带搜索+分页（§3.3.7/3.3.8；原全铺 checkbox 无界） */}
            <MultiSelectFilter
              label='用例分组'
              options={groupKeys}
              selected={selectedGroups}
              variant='checkbox'
              onToggle={(g) =>
                setSelectedGroups((prev) =>
                  prev.includes(g) ? prev.filter((x) => x !== g) : [...prev, g]
                )
              }
            />
            {/* 评估维度：分类 → 主维度 → 子维度三级树（§3.3.7 同一 filter-dimension-tree） */}
            <div className='rounded-lg border p-2'>
              <FilterDimensionTree
                sections={taxonomy.dimensionSections}
                selected={selectedMetrics}
                pageSize={8}
                onToggle={(names, checked) =>
                  setSelectedMetrics((prev) =>
                    checked
                      ? [...new Set([...prev, ...names])]
                      : prev.filter((x) => !names.includes(x))
                  )
                }
              />
            </div>
          </div>
          <SelectedConditionsBar
            conditions={[
              ...selectedTags.map((t) => ({ key: `tag:${t}`, label: `标签·${renames[t] ?? t}` })),
              ...selectedGroups.map((g) => ({ key: `group:${g}`, label: `分组·${g}` })),
              ...selectedMetrics.map((m) => ({ key: `metric:${m}`, label: `维度·${m}` })),
            ]}
            onRemove={(key) => {
              const [kind, ...rest] = key.split(':')
              const value = rest.join(':')
              if (kind === 'tag') setSelectedTags((prev) => prev.filter((x) => x !== value))
              else if (kind === 'group') setSelectedGroups((prev) => prev.filter((x) => x !== value))
              else if (kind === 'metric') setSelectedMetrics((prev) => prev.filter((x) => x !== value))
            }}
          />
          <div className='mt-2 flex items-center justify-end gap-2'>
            <Button
              variant='ghost'
              size='sm'
              onClick={() => {
                resetFilters()
                toast.success('筛选已重置')
              }}
            >
              重置
            </Button>
            <Button
              size='sm'
              disabled={filtering}
              onClick={async () => {
                const ok = await applyFilters()
                if (ok) toast.success('筛选已应用')
                else toast.error('筛选失败，已保留原数据')
              }}
            >
              {filtering ? '筛选中...' : '应用筛选'}
            </Button>
          </div>
        </div>

        {showTags.length === 0 ? (
          <div className='text-muted-foreground flex h-20 items-center justify-center rounded-lg border text-xs'>
            暂无可用的用例标签
          </div>
        ) : (
          effectiveMetrics.map((metricName) => {
            const metric = allMetrics.find((m) => m.name === metricName) ?? { name: metricName }
            return (
              <MetricMatrixTable
                key={metricName}
                metric={metric}
                matrix={matrix}
                groups={showTags}
                groupSections={matrixSections}
                resources={resources}
                displayType={activeDisplayType}
                onDisplayTypeChange={setActiveDisplayType}
                isExporting={isExporting}
                groupLabels={renames}
                onRename={handleRename}
              />
            )
          })
        )}
      </CollapsibleContent>
    </Collapsible>
  )
}
