/**
 * 任务名称弹窗（§5.1；interfaces/features/test-execution/modals；newAPI Dialog 基元）。
 * 字段：任务名称*（Input maxlength 50，默认预填「测试任务_{YYYY-MM-DD HH:mm}」）；
 * 说明行 + 执行摘要一行；主钮「开始测试」（进行中「正在启动…」+ Loader）——
 * 确认即创建+启动+跳 step=3（useTestLaunch.launch）。
 * INT-486 2026-10-16 口径：设备+API 混合执行，摘要含设备/API 双计数。
 * INT-1119 2026-10-21：摘要存在串行目标时附「· 串行 {s} 个目标」，全并行时省略（§5.1）。
 * INT-1528 2026-10-23：重置默认名称挂 open 副作用——取消/清空后从底部「开始测试」重开也恢复默认名。
 */
import { useEffect, useState } from 'react'

import { useTestLaunch } from '@/application/test-execution/useTestLaunch'
import { useTargetModes } from '@/application/test-execution/useTargetModes'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Switch } from '@/components/ui/switch'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Spinner } from '@/components/ui/spinner'
import type { ApiConfig } from '@/domain/models/apiConfig'
import {
  ANALYSIS_ITEM_LABELS,
  DEFAULT_ANALYSIS_SELECTION,
  type AnalysisItemKey,
  type AnalysisSelection,
} from '@/domain/models/aiAnalysis'
import type { ExecutionParams } from '@/domain/models/testExecution'

interface TaskNameDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  algorithmType: string | null | undefined
  caseCount: number
  deviceCount: number
  apiCount: number
  deviceIds: number[]
  apiIds: number[]
  /** 被测 API 全量配置（INT-1433：launch 组装 case_devices 取 deviceType/端点协议派生） */
  apis: ApiConfig[]
  params: ExecutionParams
}

export function TaskNameDialog({
  open,
  onOpenChange,
  algorithmType,
  caseCount,
  deviceCount,
  apiCount,
  deviceIds,
  apiIds,
  apis,
  params,
}: TaskNameDialogProps) {
  const { defaultTaskName, launch } = useTestLaunch()
  const { serialCount } = useTargetModes()
  const [name, setName] = useState(() => defaultTaskName())
  const [starting, setStarting] = useState(false)
  const [analysis, setAnalysis] = useState<AnalysisSelection>(
    () => params.analysis ?? DEFAULT_ANALYSIS_SELECTION
  )

  // open 变更时重置默认名称（INT-1528：父组件以受控 open 直接置 true，base-ui Dialog 不会以
  // true 回调 onOpenChange，故重置必须挂在 open 副作用上，保证取消/清空后重开仍为默认名）
  useEffect(() => {
    if (open) {
      setName(defaultTaskName())
      setAnalysis(params.analysis ?? DEFAULT_ANALYSIS_SELECTION)
    }
    // params.analysis 仅在打开时取一次快照，避免运行中被外部重渲染覆盖
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, defaultTaskName])

  // §5.1 摘要：存在串行目标时附「· 串行 {s} 个目标」，全并行时省略
  const summary = `${caseCount} 条 · ${deviceCount} 台 · ${apiCount} 个 · 并发 ${params.concurrency}${
    serialCount > 0 ? ` · 串行 ${serialCount} 个目标` : ''
  }`

  const analysisInvalid =
    analysis.enabled && !Object.values(analysis.items).some(Boolean)

  const toggleItem = (key: AnalysisItemKey, checked: boolean | 'indeterminate') => {
    setAnalysis((prev) => ({
      ...prev,
      items: { ...prev.items, [key]: checked === true },
    }))
  }

  const handleStart = async () => {
    if (!name.trim() || analysisInvalid) return
    setStarting(true)
    try {
      await launch(name.trim(), {
        algorithmType,
        deviceIds,
        apiIds,
        apis,
        params: { ...params, analysis },
      })
      onOpenChange(false)
    } finally {
      setStarting(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className='sm:max-w-sm'>
        <DialogHeader>
          <DialogTitle>任务名称</DialogTitle>
          <DialogDescription>
            请输入一个描述性的任务名称，便于后续查看测试结果
          </DialogDescription>
        </DialogHeader>

        <div className='space-y-3'>
          <div className='space-y-1.5'>
            <Label htmlFor='task-name'>任务名称 *</Label>
            <Input
              id='task-name'
              value={name}
              maxLength={50}
              onChange={(e) => setName(e.target.value)}
              placeholder='请输入任务名称'
            />
          </div>
          <p className='text-muted-foreground text-xs'>{summary}</p>

          {/* LLM 分析选择（落 Task.config.analysis；额度按「谁跑用谁」记在任务执行人名下） */}
          <div className='space-y-2 rounded-lg border p-3'>
            <label className='flex items-center gap-2 text-sm'>
              <Checkbox
                checked={analysis.enabled}
                onCheckedChange={(checked) =>
                  setAnalysis((prev) => ({ ...prev, enabled: checked === true }))
                }
              />
              <span>启用灵犀分析（消耗执行人的模型额度）</span>
            </label>
            {analysis.enabled && (
              <div className='space-y-1.5 pl-6'>
                {(Object.keys(ANALYSIS_ITEM_LABELS) as AnalysisItemKey[]).map((key) => (
                  <label key={key} className='flex items-center gap-2 text-xs'>
                    <Checkbox
                      checked={analysis.items[key]}
                      onCheckedChange={(checked) => toggleItem(key, checked)}
                    />
                    <span>{ANALYSIS_ITEM_LABELS[key]}</span>
                  </label>
                ))}
                <label className='flex items-center justify-between gap-2 pt-1 text-xs'>
                  <span className='text-muted-foreground'>
                    仅分析异常用例（控制模型消耗）
                  </span>
                  <Switch
                    checked={analysis.onlyAbnormalCases}
                    onCheckedChange={(checked) =>
                      setAnalysis((prev) => ({ ...prev, onlyAbnormalCases: checked }))
                    }
                  />
                </label>
                {analysisInvalid && (
                  <p className='text-destructive text-xs'>请至少选择一项分析</p>
                )}
              </div>
            )}
          </div>
        </div>

        <DialogFooter>
          <Button variant='outline' onClick={() => onOpenChange(false)} disabled={starting}>
            取消
          </Button>
          <Button disabled={!name.trim() || starting || analysisInvalid} onClick={() => void handleStart()}>
            {starting ? (
              <>
                <Spinner className='size-3.5' />
                正在启动…
              </>
            ) : (
              '开始测试'
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
