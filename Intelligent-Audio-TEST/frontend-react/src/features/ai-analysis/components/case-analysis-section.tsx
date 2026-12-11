/** 用例详情的灵犀分析区（执行分析 + 评估分析）。 */
import { useRetryAnalysis, useTaskAnalysis } from '@/application/analysis/use-analysis'
import { useAnalysisFollowUp } from '@/application/analysis/use-analysis-follow-up'
import { AnalysisCard } from '@/features/ai-analysis/components/analysis-card'
import type { AnalysisRecord } from '@/domain/models/aiAnalysis'

function pickRecords(records: AnalysisRecord[] | undefined, scope: string) {
  return (records ?? []).filter((record) => record.scope === scope)
}

export function CaseAnalysisSection(props: {
  taskId: number
  caseId: string
  enabled?: boolean
}) {
  const query = useTaskAnalysis(props.taskId, {
    testCaseId: props.caseId,
    enabled: (props.enabled ?? true) && !!props.caseId,
  })
  const retry = useRetryAnalysis(props.taskId)
  const followUp = useAnalysisFollowUp()
  const execution = pickRecords(query.data, 'case_execution')
  const evaluation = pickRecords(query.data, 'case_evaluation')
  if (!query.isLoading && execution.length === 0 && evaluation.length === 0) return null

  return (
    <div className='space-y-3'>
      <AnalysisCard
        title='灵犀执行分析'
        records={execution}
        isLoading={query.isLoading}
        onRetry={retry.mutate}
        onFollowUp={(record) =>
          followUp({ taskId: props.taskId, caseId: props.caseId, record })
        }
      />
      <AnalysisCard
        title='灵犀评估分析'
        records={evaluation}
        isLoading={false}
        onRetry={retry.mutate}
        onFollowUp={(record) =>
          followUp({ taskId: props.taskId, caseId: props.caseId, record })
        }
      />
    </div>
  )
}
