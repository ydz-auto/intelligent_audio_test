/**
 * 任务列表「灵犀分析」弹窗（interfaces 层 features/ai-analysis）。
 * 入口：任务行操作菜单「灵犀分析」——聚合该任务的灵犀分析结论（任务总结 + 用例执行/评估分析），
 * 不必先进任务详情即可查看，并可直接「追问灵犀」或对失败记录「重新分析」；
 * 用例级记录数量可能很大，这里只预览最近若干条，完整明细仍在任务详情用例抽屉内。
 */
import { Sparkles } from 'lucide-react'
import { useEffect, useState } from 'react'

import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Checkbox } from '@/components/ui/checkbox'
import { AiButton } from '@/components/common/ai-button'
import { useRetryAnalysis, useRunAnalysis, useTaskAnalysis } from '@/application/analysis/use-analysis'
import { useAnalysisFollowUp } from '@/application/analysis/use-analysis-follow-up'
import { AnalysisCard } from '@/features/ai-analysis/components/analysis-card'
import type { AnalysisRecord } from '@/domain/models/aiAnalysis'

/** 用例级分析预览条数上限（完整明细在任务详情） */
const CASE_PREVIEW_LIMIT = 5

/** 可勾选的分析项（与开始任务的灵犀分析选择同口径，默认全勾） */
const ANALYSIS_ITEMS = [
  { key: 'task', label: '任务总结' },
  { key: 'case_execution', label: '执行分析' },
  { key: 'case_evaluation', label: '评估分析' },
] as const

type AnalysisItemKey = (typeof ANALYSIS_ITEMS)[number]['key']

/** 按记录 id 倒序取最近若干条（分析记录 id 自增，约等于时间序） */
function recentRecords(records: AnalysisRecord[]): AnalysisRecord[] {
  return [...records].sort((a, b) => b.id - a.id).slice(0, CASE_PREVIEW_LIMIT)
}

/** 卡片标题带总数（预览截断时让用户知道全量规模） */
function titled(scopeLabel: string, records: AnalysisRecord[]): string {
  return records.length > CASE_PREVIEW_LIMIT
    ? `${scopeLabel}（共 ${records.length} 条）`
    : scopeLabel
}

export function TaskAnalysisDialog(props: {
  open: boolean
  onOpenChange: (open: boolean) => void
  taskId: number | null
  taskName?: string
}) {
  const taskId = props.taskId ?? 0
  const query = useTaskAnalysis(taskId, { enabled: props.open && taskId > 0 })
  const retry = useRetryAnalysis(taskId)
  const run = useRunAnalysis(taskId)
  const followUp = useAnalysisFollowUp()
  const [runError, setRunError] = useState<string | null>(null)
  /** 分析项勾选（每次打开重置为全勾，取消勾选隐藏对应分组） */
  const [selected, setSelected] = useState<Record<AnalysisItemKey, boolean>>({
    task: true,
    case_execution: true,
    case_evaluation: true,
  })
  useEffect(() => {
    if (props.open) {
      setSelected({ task: true, case_execution: true, case_evaluation: true })
    }
  }, [props.open])
  const records = query.data ?? []
  const taskRecords = records.filter((record) => record.scope === 'task')
  const executionRecords = records.filter((record) => record.scope === 'case_execution')
  const evaluationRecords = records.filter((record) => record.scope === 'case_evaluation')
  const showEmpty = !query.isLoading && records.length === 0

  /** 立即灵犀分析：手动触发任务总结（忽略任务勾选，评估收敛后可用） */
  const handleRun = async () => {
    setRunError(null)
    try {
      await run.mutateAsync({ scope: 'task' })
    } catch (err) {
      setRunError(err instanceof Error ? err.message : '触发灵犀分析失败')
    }
  }

  return (
    <Dialog open={props.open} onOpenChange={props.onOpenChange}>
      <DialogContent className='sm:max-w-2xl' data-slot='task-analysis-dialog'>
        <DialogHeader className='text-start'>
          <DialogTitle className='text-base font-semibold'>灵犀分析</DialogTitle>
          <DialogDescription className='text-muted-foreground text-xs'>
            {props.taskName ? `任务「${props.taskName}」` : '当前任务'}
            · 结论由灵犀Agent 依据平台数据分析生成；用例级明细进入任务详情查看
          </DialogDescription>
        </DialogHeader>
        <div className='flex flex-wrap items-center gap-4 rounded-lg border px-3 py-2'>
          {ANALYSIS_ITEMS.map((item) => (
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
        <div className='max-h-[65dvh] space-y-3 overflow-y-auto pe-1'>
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
              <p className='text-sm font-medium'>该任务暂无灵犀分析记录</p>
              <p className='text-muted-foreground text-xs'>
                开启任务时勾选「启用灵犀分析」会自动生成；也可现在手动分析一次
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
          {selected.task && (
            <AnalysisCard
              title='灵犀任务总结'
              records={taskRecords}
              isLoading={query.isLoading}
              onRetry={retry.mutate}
              onFollowUp={(record) => followUp({ taskId, record })}
            />
          )}
          {selected.case_execution && (
            <AnalysisCard
              title={titled('灵犀执行分析', executionRecords)}
              records={recentRecords(executionRecords)}
              onRetry={retry.mutate}
              onFollowUp={(record) =>
                followUp({ taskId, caseId: record.testCaseId, record })
              }
            />
          )}
          {selected.case_evaluation && (
            <AnalysisCard
              title={titled('灵犀评估分析', evaluationRecords)}
              records={recentRecords(evaluationRecords)}
              onRetry={retry.mutate}
              onFollowUp={(record) =>
                followUp({ taskId, caseId: record.testCaseId, record })
              }
            />
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
