/**
 * 用例行标签徽章（11_用例域.md §3.3 标签列 + INT-487 按分类呈现）：
 * 依 TagItem.categoryName 分组着色、分类名小字角标；分类色值走标签 color 字段
 * （数据驱动色，非主题色——Badge 内联 style backgroundColor 照规范 §6 口径）。
 * 未登记到标签表 / 缺 color 的标签回退主题语义 token（--muted-foreground），
 * 不再硬编码低对比灰色 #94a3b8（浅色下 2.43:1 < WCAG AA，E2E-KNOWN-007）。
 * 展示最多 2 个 + 「+N」tooltip 全量（BadgeListCell 语义）。
 */
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip'
import type { TagItem } from '@/domain/models/testTag'

/** 标签缺 color 时的回退色：主题语义 token，深浅色下文字对比度均满足 WCAG AA */
export const TAG_FALLBACK_COLOR = 'var(--muted-foreground)'

/** 数据驱动 hex 色按旧口径追加 alpha；主题 token 走 color-mix 派生淡底/描边 */
function withAlpha(color: string, hexAlpha: string, percent: string): string {
  if (color.startsWith('#')) return `${color}${hexAlpha}`
  return `color-mix(in srgb, ${color} ${percent}, transparent)`
}

/** 单枚标签徽章（数据驱动色 + 分类角标） */
export function TagBadge({
  tag,
  className,
}: {
  tag: TagItem
  className?: string
}) {
  const color = tag.color?.trim() || TAG_FALLBACK_COLOR
  return (
    <Badge
      variant='outline'
      className={cn('h-5 gap-1 rounded-md px-1.5', className)}
      title={`${tag.name} · 分类：${tag.categoryName ?? '未分类'}`}
      style={{
        backgroundColor: withAlpha(color, '1a', '10%'),
        borderColor: withAlpha(color, '40', '25%'),
        color,
      }}
    >
      <span
        aria-hidden='true'
        className='size-1.5 shrink-0 rounded-full'
        style={{ backgroundColor: color }}
      />
      <span className='font-medium'>{tag.name}</span>
      {tag.categoryName && (
        <span className='text-[10px] leading-none opacity-70'>
          {tag.categoryName}
        </span>
      )}
    </Badge>
  )
}

/** 标签列单元格：最多 2 枚 + 「+N」tooltip 全量 */
export function TagCell({
  tagNames,
  tagRegistry,
}: {
  tagNames: string[]
  tagRegistry: TagItem[]
}) {
  if (tagNames.length === 0) return <span className='text-muted-foreground'>—</span>

  const registry = new Map(tagRegistry.map((t) => [t.name, t]))
  const resolve = (name: string): TagItem =>
    registry.get(name) ?? {
      id: -1,
      name,
      description: null,
      color: null,
      categoryId: null,
      categoryName: null,
      createdAt: null,
      updatedAt: null,
    }

  const visible = tagNames.slice(0, 2)
  const hidden = tagNames.slice(2)

  return (
    <div className='flex flex-wrap items-center gap-1'>
      {visible.map((name) => (
        <TagBadge key={name} tag={resolve(name)} />
      ))}
      {hidden.length > 0 && (
        <Tooltip>
          <TooltipTrigger
            render={
              <Badge variant='secondary' className='rounded-md px-1.5' tabIndex={0} />
            }
          >
            +{hidden.length}
          </TooltipTrigger>
          <TooltipContent className='max-w-64'>
            <div className='flex flex-wrap gap-1'>
              {hidden.map((name) => (
                <TagBadge key={name} tag={resolve(name)} />
              ))}
            </div>
          </TooltipContent>
        </Tooltip>
      )}
    </div>
  )
}
