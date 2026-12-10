/** 任务详情的 AI 任务总结卡。 */
import { useRetryAnalysis, useTaskAnalysis } from '@/application/analysis/use-analysis'
import { AnalysisCard } from '@/features/ai-analysis/components/analysis-card'

export function TaskAnalysisCard(props: { taskId: number }) {
  const query = useTaskAnalysis(props.taskId, { scope: 'task' })
  const retry = useRetryAnalysis(props.taskId)
  const records = query.data ?? []
  if (!query.isLoading && records.length === 0) return null

  return (
    <div className='bg-card rounded-xl border p-4'>
      <AnalysisCard
        title='AI 任务总结'
        records={records}
        isLoading={query.isLoading}
        onRetry={retry.mutate}
      />
    </div>
  )
}
