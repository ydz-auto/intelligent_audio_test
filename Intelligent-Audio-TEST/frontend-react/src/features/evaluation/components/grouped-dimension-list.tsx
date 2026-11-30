/**
 * 评估维度页分组视图（features/evaluation；11_用例域.md §4.1 分组视图）。
 * 按分类聚合卡（Collapsible 组头：分类 icon + 组名 + 计数 Badge + 描述 + 组内全选
 * Checkbox + 「添加维度」钮 + 分类行操作「编辑分类/删除分类」ghost 钮）。
 * 分类删除前拦截：分类下含维度时删除钮禁用 + Tooltip；组内嵌同款维度表格。
 * 空分类（维度已删光）仍渲染分组卡，否则「删除分类」入口随之消失、分类永远删不掉
 * （INT-1550）；可删除判定用该分类不受筛选影响的维度总数，避免筛选后误判为空分类。
 * 组头「涉及算法」由组内维度关联算法派生（只读并集，分类本身不落算法字段——
 * 维度可多算法关联，分类级单值会与之冲突）。
 */
import { ChevronDown, Folder, Pencil, Plus, Trash2 } from 'lucide-react'
import { useState } from 'react'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import {
  DimensionTable,
  type HierarchicalDimension,
} from '@/features/evaluation/components/dimension-table'
import type {
  Dimension,
  EvaluationCategory,
} from '@/domain/models/evaluationDimension'
import { cn } from '@/lib/utils'

export interface DimensionGroup {
  key: string
  category: EvaluationCategory | null
  /** 当前筛选口径下的组内维度（空分类分组为 []） */
  items: HierarchicalDimension[]
  /** 该分类下的维度总数（不受筛选影响；分类「可删除」判定必须用总数——
   *  否则筛掉维度后会把有维度的分类误判为空分类，INT-1550） */
  totalCount: number
}

export function GroupedDimensionList({
  groups,
  selectedIds,
  onToggleSelection,
  canManage,
  canRead,
  canMoveUp,
  canMoveDown,
  weightPendingIds,
  algorithmLabels,
  onEdit,
  onDelete,
  onDuplicate,
  onAddSub,
  onTestApi,
  onRuleCalc,
  onToggleStatus,
  onMove,
  onWeightCommit,
  onAddDimension,
  onEditCategory,
  onDeleteCategory,
}: {
  groups: DimensionGroup[]
  selectedIds: Set<number | string>
  onToggleSelection: (id: number | string) => void
  canManage: boolean
  canRead: boolean
  canMoveUp: (dimension: HierarchicalDimension) => boolean
  canMoveDown: (dimension: HierarchicalDimension) => boolean
  weightPendingIds: Set<number | string>
  /** 算法类型码 → 中文名（真实 /algorithm/options 的 value→label；组内表格徽章用） */
  algorithmLabels?: Record<string, string>
  onEdit: (dimension: Dimension) => void
  onDelete: (dimension: Dimension) => void
  onDuplicate: (dimension: Dimension) => void
  onAddSub: (dimension: Dimension) => void
  onTestApi: (dimension: Dimension) => void
  onRuleCalc: (dimension: Dimension) => void
  onToggleStatus: (dimension: Dimension) => void
  onMove: (dimension: Dimension, direction: -1 | 1) => void
  onWeightCommit: (dimension: Dimension, weight: number) => void
  onAddDimension: (category: EvaluationCategory | null) => void
  onEditCategory: (category: EvaluationCategory) => void
  onDeleteCategory: (category: EvaluationCategory) => void
}) {
  const [collapsedKeys, setCollapsedKeys] = useState<Set<string>>(new Set())

  const toggleCollapsed = (key: string) => {
    setCollapsedKeys((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  return (
    <div className='flex flex-col gap-3'>
      {groups.map((group) => {
        const key = group.key
        const collapsed = collapsedKeys.has(key)
        const groupAllSelected =
          group.items.length > 0 &&
          group.items.every((item) => selectedIds.has(item.id))
        const canDeleteCategory =
          !!group.category && group.totalCount === 0
        // 涉及算法：组内（当前筛选口径）维度关联算法的去重并集，仅展示不落库
        const groupAlgorithmTypes = Array.from(
          new Set(
            group.items.flatMap((item) =>
              (item.associatedAlgorithms ?? []).map((algo) => algo.algorithmType)
            )
          )
        )
        const groupAlgorithmLabel = (algorithmType: string) =>
          algorithmLabels?.[algorithmType] ?? algorithmType

        return (
          <div
            key={key}
            className='bg-card ring-foreground/10 overflow-hidden rounded-xl ring-1'
          >
            {/* 组头 */}
            <div className='border-border/50 flex items-center gap-2 border-b px-3 py-2'>
              <Checkbox
                aria-label={`全选分组 ${group.category?.name ?? '未分类'}`}
                checked={groupAllSelected}
                onCheckedChange={() => {
                  if (groupAllSelected) {
                    group.items.forEach((item) => {
                      if (selectedIds.has(item.id))
                        onToggleSelection(item.id)
                    })
                  } else {
                    group.items.forEach((item) => {
                      if (!selectedIds.has(item.id))
                        onToggleSelection(item.id)
                    })
                  }
                }}
              />
              <button
                type='button'
                onClick={() => toggleCollapsed(key)}
                aria-expanded={!collapsed}
                className='flex min-w-0 flex-1 items-center gap-2 text-start'
              >
                <ChevronDown
                  aria-hidden='true'
                  className={cn(
                    'text-muted-foreground size-4 transition-transform',
                    collapsed && '-rotate-90'
                  )}
                />
                <Folder
                  aria-hidden='true'
                  className='text-muted-foreground size-4 shrink-0'
                />
                <span className='min-w-0 flex-1 truncate font-medium'>
                  {group.category?.name ?? '未分类'}
                </span>
                <span className='bg-muted text-muted-foreground shrink-0 rounded-full px-1.5 text-xs tabular-nums'>
                  {group.items.length === group.totalCount
                    ? group.totalCount
                    : `${group.items.length}/${group.totalCount}`}
                </span>
                {group.category?.description && (
                  <span className='text-muted-foreground hidden truncate text-xs sm:inline'>
                    {group.category.description}
                  </span>
                )}
              </button>
              {groupAlgorithmTypes.length > 0 && (
                <span
                  className='text-muted-foreground hidden shrink-0 items-center gap-1 text-xs md:inline-flex'
                  title={`涉及算法：${groupAlgorithmTypes.map(groupAlgorithmLabel).join('、')}`}
                >
                  <span>算法</span>
                  {groupAlgorithmTypes.slice(0, 2).map((algorithmType) => (
                    <Badge
                      key={algorithmType}
                      variant='secondary'
                      className='rounded-md px-1.5 font-normal'
                    >
                      {groupAlgorithmLabel(algorithmType)}
                    </Badge>
                  ))}
                  {groupAlgorithmTypes.length > 2 && (
                    <span className='tabular-nums'>
                      +{groupAlgorithmTypes.length - 2}
                    </span>
                  )}
                </span>
              )}
              <div className='flex shrink-0 items-center gap-1'>
                <Tooltip>
                  <TooltipTrigger
                    render={
                      <span
                        tabIndex={0}
                        className={cn('inline-flex', !canManage && 'cursor-not-allowed')}
                      >
                        <Button
                          variant='outline'
                          size='sm'
                          className='h-7 gap-1.5'
                          disabled={!canManage}
                          onClick={() => onAddDimension(group.category)}
                        >
                          <Plus aria-hidden='true' className='size-3.5' />
                          添加维度
                        </Button>
                      </span>
                    }
                  />
                  <TooltipContent>
                    {canManage ? '添加维度' : '无 evaluation:dim_manage 权限'}
                  </TooltipContent>
                </Tooltip>
                {group.category && (
                  <>
                    <Tooltip>
                      <TooltipTrigger
                        render={
                          <Button
                            variant='ghost'
                            size='icon-sm'
                            aria-label={`编辑分类 ${group.category.name}`}
                            disabled={!canManage}
                            onClick={() => onEditCategory(group.category!)}
                          >
                            <Pencil aria-hidden='true' className='size-3.5' />
                          </Button>
                        }
                      />
                      <TooltipContent>
                        {canManage ? '编辑分类' : '无 evaluation:category_manage 权限'}
                      </TooltipContent>
                    </Tooltip>
                    <Tooltip>
                      <TooltipTrigger
                        render={
                          <span
                            tabIndex={0}
                            className={cn(
                              'inline-flex cursor-not-allowed',
                              (canDeleteCategory || !canManage) && 'inline-flex'
                            )}
                          >
                            <Button
                              variant='ghost'
                              size='icon-sm'
                              className='text-destructive'
                              aria-label={`删除分类 ${group.category.name}`}
                              disabled={!canManage || !canDeleteCategory}
                              onClick={() => onDeleteCategory(group.category!)}
                            >
                              <Trash2 aria-hidden='true' className='size-3.5' />
                            </Button>
                          </span>
                        }
                      />
                      <TooltipContent>
                        {!canDeleteCategory
                          ? `该分类下还有 ${group.totalCount} 个维度，请先迁移或删除维度`
                          : !canManage
                            ? '无 evaluation:category_manage 权限'
                            : '删除分类'}
                      </TooltipContent>
                    </Tooltip>
                  </>
                )}
              </div>
            </div>

            {/* 组内容（组内嵌同款表格；空分类也保留分组，删除入口才可达——INT-1550） */}
            {!collapsed && (
              <div className='p-3'>
                {group.items.length === 0 ? (
                  <p className='text-muted-foreground px-1 py-3 text-sm'>
                    {group.totalCount === 0
                      ? '该分类下暂无维度'
                      : '当前筛选下无匹配维度'}
                  </p>
                ) : (
                  <DimensionTable
                    items={group.items}
                    selectedIds={selectedIds}
                    onToggleSelection={onToggleSelection}
                    showHeaderCheckbox={false}
                    categories={group.category ? [group.category] : []}
                    canManage={canManage}
                    canRead={canRead}
                    canMoveUp={canMoveUp}
                    canMoveDown={canMoveDown}
                    weightPendingIds={weightPendingIds}
                    algorithmLabels={algorithmLabels}
                    onEdit={onEdit}
                    onDelete={onDelete}
                    onDuplicate={onDuplicate}
                    onAddSub={onAddSub}
                    onTestApi={onTestApi}
                    onRuleCalc={onRuleCalc}
                    onToggleStatus={onToggleStatus}
                    onMove={onMove}
                    onWeightCommit={onWeightCommit}
                  />
                )}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}
