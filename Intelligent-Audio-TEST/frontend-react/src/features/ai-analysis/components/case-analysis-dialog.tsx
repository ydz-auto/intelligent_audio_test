/**
 * 用例「灵犀分析」弹窗（任务详情关联用例行的开关入口）。
 * 勾选项：执行分析 / 评估分析，默认全勾（与开始任务的灵犀分析选择同口径）；
 * 取消勾选即隐藏对应分组，记录可「追问灵犀」或失败时「重新分析」。
 */
import { Sparkles } from 'lucide-react'
import { useEffect, useState } from 'react'

import {
  useRetryAnalysis,
  useRunAnalysis,
  useTaskAnalysis,
} from '@/application/analysis/use-analysis'
import { useAnalysisFollowUp } from '@/application/analysis/use-analysis-follow-up'
import { AiButton } from '@/components/common/ai-button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { AnalysisCard } from '@/features/ai-analysis/components/analysis-card'
import type { AnalysisScope } from '@/domain/models/aiAnalysis'

/** 可勾选的分析项（任务详情用例级只有执行/评估两类） */
const CASE_ANALYSIS_ITEMS = [
  { key: 'case_execution', label: '执行分析' },
  { key: 'case_evaluation', label: '评估分析' },
] as const

type CaseAnalysisItemKey = (typeof CASE_ANALYSIS_ITEMS)[number]['key']

export function CaseAnalysisDialog(props: {
  open: boolean
  onOpenChange: (open: boolean) => void
  taskId: number
  caseId: string
  caseName?: string
}) {
  const query = useTaskAnalysis(props.taskId, {
    testCaseId: props.caseId,
    enabled: props.open && !!props.caseId,
  })
  const retry = useRetryAnalysis(props.taskId)
  const run = useRunAnalysis(props.taskId)
  const followUp = useAnalysisFollowUp()
  const [runError, setRunError] = useState<string | null>(null)
  /** 分析项勾选（每次打开重置为全勾） */
  const [selected, setSelected] = useState<Record<CaseAnalysisItemKey, boolean>>({
    case_execution: true,
    case_evaluation: true,
  })
  useEffect(() => {
    if (props.open) setSelected({ case_execution: true, case_evaluation: true })
  }, [props.open])

  const records = query.data ?? []
  const recordsOf = (scope: CaseAnalysisItemKey) =>
    records.filter((record) => record.scope === scope)
  const showEmpty = !query.isLoading && records.length === 0

  /** 立即灵犀分析：按勾选项逐个手动触发（忽略任务勾选，强制分析该用例） */
  const handleRun = async () => {
    setRunError(null)
    const scopes: AnalysisScope[] = []
    if (selected.case_execution) scopes.push('case_execution')
    if (selected.case_evaluation) scopes.push('case_evaluation')
    try {
      for (const scope of scopes) {
        await run.mutateAsync({ scope, caseId: props.caseId })
      }
    } catch (err) {
      setRunError(err instanceof Error ? err.message : '触发灵犀分析失败')
    }
  }

  return (
    <Dialog open={props.open} onOpenChange={props.onOpenChange}>
      <DialogContent className='sm:max-w-2xl' data-slot='case-analysis-dialog'>
        <DialogHeader className='text-start'>
          <DialogTitle className='text-base font-semibold'>灵犀分析</DialogTitle>
          <DialogDescription className='text-muted-foreground text-xs'>
            {props.caseName ? `用例「${props.caseName}」` : '当前用例'}
            · 结论由灵犀Agent 依据平台数据生成
          </DialogDescription>
        </DialogHeader>
        <div className='flex flex-wrap items-center gap-4 rounded-lg border px-3 py-2'>
          {CASE_ANALYSIS_ITEMS.map((item) => (
            <label key={item.key} className='flex items-center gap-1.5 text-xs'>
              <Checkbox
                checked={selected[item.key]}
                onCheckedChange={(checked) =>
                  setSelected((prev) => ({ ...prev, [item.key]: checked === true }))
                }
              />
              <span>{item.label}</span>
            </label>
          ))}
        </div>
        <div className='max-h-[60dvh] space-y-3 overflow-y-auto pe-1'>
          {/* 手动触发进行中：同步执行期间先给「分析中」反馈，完成后自动刷新为结论卡 */}
          {run.isPending && (
            <div className='text-muted-foreground flex items-center gap-2 rounded-lg border border-dashed px-3 py-3 text-xs'>
              <span aria-hidden='true' className='bg-primary size-1.5 animate-pulse rounded-full' />
              灵犀分析中…正在取数与调用模型，完成后自动展示结论
            </div>
          )}
          {query.isLoading ? (
            <p className='text-muted-foreground text-xs'>分析结果加载中…</p>
          ) : null}
          {showEmpty && !run.isPending && !query.isFetching ? (
            <div className='space-y-2 rounded-lg border border-dashed px-3 py-6 text-center'>
              <p className='text-sm font-medium'>该用例暂无灵犀分析记录</p>
              <p className='text-muted-foreground text-xs'>
                勾选分析项后手动分析一次（执行/评估需已产出结果）
              </p>
              <AiButton
                size='sm'
                className='text-foreground mx-auto'
                disabled={run.isPending}
                onClick={() => void handleRun()}
              >
                <Sparkles aria-hidden='true' className='size-3.5' />
                {run.isPending ? '分析中…' : '立即灵犀分析'}
              </AiButton>
              {runError && <p className='text-destructive text-xs'>{runError}</p>}
            </div>
          ) : null}
          {selected.case_execution && (
            <AnalysisCard
              title='灵犀执行分析'
              records={recordsOf('case_execution')}
              onRetry={retry.mutate}
              onFollowUp={(record) =>
                followUp({ taskId: props.taskId, caseId: props.caseId, record })
              }
            />
          )}
          {selected.case_evaluation && (
            <AnalysisCard
              title='灵犀评估分析'
              records={recordsOf('case_evaluation')}
              onRetry={retry.mutate}
              onFollowUp={(record) =>
                followUp({ taskId: props.taskId, caseId: props.caseId, record })
              }
            />
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
