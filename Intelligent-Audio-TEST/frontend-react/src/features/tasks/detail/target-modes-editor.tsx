/**
 * 逐目标执行方式编辑器（INT-1115 target_modes 契约）。
 * 用于「重新执行」弹窗的执行前配置：每个设备/API 选并行或串行；
 * 串行目标按列表顺序依次执行，同一 SN 的设备仍由物理锁强制串行。
 */
import type { TaskDetailData } from '@/domain/models/task'
import type {
  ExecutionMode,
  TargetMode,
  TargetType,
} from '@/domain/models/testExecution'
import { ExecutionModeControl } from '@/features/test-execution/components/execution-mode-control'

export interface TargetEntry {
  key: string
  targetType: TargetType
  targetId: number
  name: string
  /** 执行路由类型（physical/http_api/websocket_api），供执行示意选图标 */
  deviceType: string | null
}

export function targetModeKey(targetType: TargetType, targetId: number): string {
  return `${targetType}:${targetId}`
}

/** 从详情用例的执行行收集全部目标（去重；API 行 deviceId 即 apis.id）。 */
export function collectTargets(detail: TaskDetailData | undefined): TargetEntry[] {
  const entries = new Map<string, TargetEntry>()
  for (const caseItem of detail?.cases ?? []) {
    for (const target of caseItem.targets ?? []) {
      const targetType: TargetType =
        target.targetType ?? (target.apiId != null ? 'api' : 'device')
      const rawId = targetType === 'api' ? (target.apiId ?? target.deviceId) : target.deviceId
      const targetId = Number(rawId)
      if (!Number.isInteger(targetId)) continue
      const key = targetModeKey(targetType, targetId)
      if (entries.has(key)) continue
      entries.set(key, {
        key,
        targetType,
        targetId,
        name:
          target.targetName?.trim() ||
          `${targetType === 'api' ? 'API' : '设备'} #${targetId}`,
        deviceType: target.deviceType,
      })
    }
  }
  return [...entries.values()]
}

/** 已配置的目标顺序优先（串行链顺序），新增目标追加在后。 */
export function orderTargets(
  targets: TargetEntry[],
  modes: TargetMode[]
): TargetEntry[] {
  const remaining = new Map(targets.map((target) => [target.key, target]))
  const ordered: TargetEntry[] = []
  for (const item of modes) {
    const key = targetModeKey(item.targetType, item.targetId)
    const target = remaining.get(key)
    if (!target) continue
    ordered.push(target)
    remaining.delete(key)
  }
  return [...ordered, ...remaining.values()]
}

/** 当前配置 → {目标键: 模式}（未配置=并行）。 */
export function toModeMap(modes: TargetMode[]): Record<string, ExecutionMode> {
  return Object.fromEntries(
    modes.map((item) => [targetModeKey(item.targetType, item.targetId), item.mode])
  )
}

/** {目标键: 模式} → 提交载荷（按目标列表顺序完整覆盖；缺省并行）。 */
export function buildTargetModePayload(
  targets: TargetEntry[],
  modes: Record<string, ExecutionMode>
): TargetMode[] {
  return targets.map((target) => ({
    targetType: target.targetType,
    targetId: target.targetId,
    mode: modes[target.key] ?? 'parallel',
  }))
}

export function TargetModesEditor({
  targets,
  modes,
  onChange,
  disabled = false,
}: {
  targets: TargetEntry[]
  modes: Record<string, ExecutionMode>
  onChange: (key: string, mode: ExecutionMode) => void
  disabled?: boolean
}) {
  if (targets.length === 0) {
    return (
      <p className='text-muted-foreground py-2 text-center text-xs'>
        该任务暂无可配置的执行目标
      </p>
    )
  }
  return (
    <div className='flex max-h-52 flex-col gap-1.5 overflow-y-auto'>
      {targets.map((target, index) => (
        <div
          key={target.key}
          className='flex items-center justify-between gap-3 rounded-md border bg-background px-2.5 py-1.5'
        >
          <div className='flex min-w-0 items-center gap-2'>
            <span className='text-muted-foreground w-4 shrink-0 text-xs tabular-nums'>
              {index + 1}
            </span>
            <span className='truncate text-sm'>{target.name}</span>
            <span className='text-muted-foreground shrink-0 text-xs'>
              {target.targetType === 'api' ? 'API' : '设备'}
            </span>
          </div>
          <ExecutionModeControl
            compact
            value={modes[target.key] ?? 'parallel'}
            onChange={(mode) => onChange(target.key, mode)}
            ariaLabel={`${target.name} 执行模式`}
            disabled={disabled}
          />
        </div>
      ))}
    </div>
  )
}
