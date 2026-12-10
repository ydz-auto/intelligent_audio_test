/** 任务详情的 AI 分析状态条（按 scope 汇总，进行中一眼可见）。 */
import { useTaskAnalysis } from '@/application/analysis/use-analysis'
import {
  ANALYSIS_STATUS_LABELS,
  type AnalysisStatus,
} from '@/domain/models/aiAnalysis'

const ORDER: AnalysisStatus[] = ['running', 'pending', 'completed', 'failed', 'skipped']

const STATUS_CLASS: Record<AnalysisStatus, string> = {
  pending: 'text-muted-foreground',
  running: 'text-blue-600',
  completed: 'text-emerald-600',
  failed: 'text-destructive',
  skipped: 'text-muted-foreground',
}

export function TaskAnalysisStatusBar(props: { taskId: number }) {
  const query = useTaskAnalysis(props.taskId)
  const records = query.data ?? []
  if (!query.isLoading && records.length === 0) return null

  const counts = new Map<AnalysisStatus, number>()
  for (const record of records) {
    counts.set(record.status, (counts.get(record.status) ?? 0) + 1)
  }
  const running = (counts.get('running') ?? 0) + (counts.get('pending') ?? 0)

  return (
    <div className='bg-card flex flex-wrap items-center gap-x-4 gap-y-1 rounded-xl border px-4 py-2 text-xs'>
      <span className='font-medium'>AI 分析</span>
      {query.isLoading ? (
        <span className='text-muted-foreground'>状态加载中…</span>
      ) : (
        ORDER.filter((status) => (counts.get(status) ?? 0) > 0).map((status) => (
          <span key={status} className={STATUS_CLASS[status]}>
            {ANALYSIS_STATUS_LABELS[status]} {counts.get(status)}
          </span>
        ))
      )}
      {running > 0 && (
        <span className='text-muted-foreground'>完成后自动刷新</span>
      )}
    </div>
  )
}
