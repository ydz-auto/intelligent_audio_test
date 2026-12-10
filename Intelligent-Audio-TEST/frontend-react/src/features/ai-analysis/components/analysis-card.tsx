/** AI 分析结果卡片（展示层；用例详情与任务详情共用）。 */
import { AlertTriangle, RefreshCw, Sparkles } from 'lucide-react'

import {
  ANALYSIS_SEVERITY_LABELS,
  ANALYSIS_STATUS_LABELS,
  ANALYSIS_VERDICT_LABELS,
  type AnalysisRecord,
  type AnalysisStatus,
} from '@/domain/models/aiAnalysis'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

const STATUS_CLASS: Record<AnalysisStatus, string> = {
  pending: 'text-muted-foreground',
  running: 'text-blue-600',
  completed: 'text-emerald-600',
  failed: 'text-destructive',
  skipped: 'text-muted-foreground',
}

interface AnalysisCardProps {
  title: string
  records: AnalysisRecord[]
  isLoading?: boolean
  onRetry?: (analysisId: number) => void
}

function FindingList(props: {
  heading: string
  items: Array<{ key: string; primary?: string; secondary?: string; evidence?: string[] }>
}) {
  if (props.items.length === 0) return null
  return (
    <div className='space-y-1'>
      <p className='text-muted-foreground text-xs font-medium'>{props.heading}</p>
      <ul className='space-y-1'>
        {props.items.map((item) => (
          <li key={item.key} className='text-xs leading-relaxed'>
            <span>{item.primary}</span>
            {item.secondary && (
              <span className='text-muted-foreground'> {item.secondary}</span>
            )}
            {item.evidence && item.evidence.length > 0 && (
              <span className='text-muted-foreground block truncate'>
                依据：{item.evidence.join('；')}
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

function RecordBlock(props: { record: AnalysisRecord; onRetry?: (id: number) => void }) {
  const record = props.record
  const findings = record.findings
  const rootCauses = (findings?.rootCauses ?? []).map((item, index) => ({
    key: `cause-${index}`,
    primary: item.summary || item.category || '未命名根因',
    secondary: item.category ? `（${item.category}）` : '',
    evidence: item.evidence,
  }))
  const anomalies = (findings?.anomalies ?? []).map((item, index) => ({
    key: `anomaly-${index}`,
    primary: item.subject || item.type || '异常',
    secondary: `实测 ${item.observed ?? '-'} / 基线 ${item.baseline ?? '-'}`,
    evidence: item.evidence ? [item.evidence] : undefined,
  }))
  const suggestions = (findings?.suggestions ?? []).map((item, index) => ({
    key: `suggestion-${index}`,
    primary: item.action || '',
    secondary: [item.priority, item.reason].filter(Boolean).join(' · '),
  }))

  return (
    <div className='space-y-2 rounded-lg border p-3'>
      <div className='flex flex-wrap items-center gap-2 text-xs'>
        <span className={cn('font-medium', STATUS_CLASS[record.status])}>
          {ANALYSIS_STATUS_LABELS[record.status]}
        </span>
        {record.severity && (
          <span className='text-muted-foreground'>
            级别：{ANALYSIS_SEVERITY_LABELS[record.severity]}
          </span>
        )}
        {record.verdict && (
          <span className='text-muted-foreground'>
            结论：{ANALYSIS_VERDICT_LABELS[record.verdict]}
          </span>
        )}
        {record.model && (
          <span className='text-muted-foreground ml-auto'>
            模型：{record.model}
          </span>
        )}
      </div>

      {record.status === 'failed' && (
        <div className='text-destructive flex items-start gap-2 text-xs'>
          <AlertTriangle aria-hidden='true' className='mt-0.5 size-3.5 shrink-0' />
          <span>
            {record.errorCode === 'PROVIDER_NOT_CONFIGURED' ? (
              <>
                任务创建人未配置模型，无法分析。请先到
                <a className='underline' href='/agent-providers'>模型供应商</a>
                配置默认模型后重试。
              </>
            ) : (
              record.errorMessage || '分析失败，可稍后重试'
            )}
          </span>
        </div>
      )}
      {record.status === 'skipped' && (
        <p className='text-muted-foreground text-xs'>
          已跳过：{record.errorMessage || '没有可分析的数据'}
        </p>
      )}

      {record.conclusion && (
        <p className='text-sm leading-relaxed whitespace-pre-wrap'>{record.conclusion}</p>
      )}
      <FindingList heading='根因' items={rootCauses} />
      <FindingList heading='异常' items={anomalies} />
      <FindingList heading='建议' items={suggestions} />

      <div className='text-muted-foreground flex items-center gap-3 text-[11px]'>
        {record.skillName && (
          <span>
            {record.skillName}
            {record.skillVersion ? ` v${record.skillVersion}` : ''}
          </span>
        )}
        {record.updatedAt && <span>{record.updatedAt}</span>}
        {record.status === 'failed' && props.onRetry && (
          <Button
            variant='ghost'
            size='sm'
            className='ml-auto h-6 gap-1 px-1 text-[11px]'
            onClick={() => props.onRetry?.(record.id)}
          >
            <RefreshCw aria-hidden='true' className='size-3' />
            重新分析
          </Button>
        )}
      </div>
    </div>
  )
}

export function AnalysisCard(props: AnalysisCardProps) {
  if (!props.isLoading && props.records.length === 0) return null
  return (
    <section className='space-y-2'>
      <h4 className='flex items-center gap-1.5 text-sm font-semibold'>
        <Sparkles aria-hidden='true' className='text-muted-foreground size-4' />
        {props.title}
      </h4>
      {props.isLoading ? (
        <p className='text-muted-foreground text-xs'>分析结果加载中…</p>
      ) : (
        <div className='space-y-2'>
          {props.records.map((record) => (
            <RecordBlock key={record.id} record={record} onRetry={props.onRetry} />
          ))}
        </div>
      )}
    </section>
  )
}
