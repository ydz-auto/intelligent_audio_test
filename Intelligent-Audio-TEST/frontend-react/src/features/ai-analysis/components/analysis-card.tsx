/** AI 分析结果卡片（展示层；用例详情与任务详情共用）。 */
import { AlertTriangle, ChevronDown, ChevronUp, RefreshCw, Sparkles } from 'lucide-react'
import { useState } from 'react'

import {
  ANALYSIS_SEVERITY_LABELS,
  ANALYSIS_STATUS_LABELS,
  ANALYSIS_VERDICT_LABELS,
  type AnalysisRecord,
  type AnalysisSeverity,
  type AnalysisStatus,
} from '@/domain/models/aiAnalysis'
import { AiButton } from '@/components/common/ai-button'
import { Button } from '@/components/ui/button'
import { withBasePath } from '@/lib/base-path'
import { formatDateTime } from '@/lib/date-time'
import { cn } from '@/lib/utils'

const STATUS_CLASS: Record<AnalysisStatus, string> = {
  pending: 'text-muted-foreground',
  running: 'text-blue-600',
  completed: 'text-emerald-600',
  failed: 'text-destructive',
  skipped: 'text-muted-foreground',
}

/** 严重级别：颜色 + 加粗（提示蓝、注意琥珀、严重红） */
const SEVERITY_CLASS: Record<AnalysisSeverity, string> = {
  info: 'text-sky-600 dark:text-sky-400',
  warning: 'text-amber-600 dark:text-amber-400',
  critical: 'text-destructive',
}

/** 根因分类徽标（加粗 + 主题色底） */
const CATEGORY_CLASS: Record<string, string> = {
  env: 'bg-amber-500/10 text-amber-700 dark:text-amber-400',
  device: 'bg-cyan-500/10 text-cyan-700 dark:text-cyan-400',
  case_config: 'bg-violet-500/10 text-violet-700 dark:text-violet-400',
  algorithm: 'bg-blue-500/10 text-blue-700 dark:text-blue-400',
  scoring: 'bg-indigo-500/10 text-indigo-700 dark:text-indigo-400',
  data_quality: 'bg-orange-500/10 text-orange-700 dark:text-orange-400',
  data_incomplete: 'bg-muted text-muted-foreground',
  product: 'bg-destructive/10 text-destructive',
}

/** 折叠态结论长度上限（超过即给「展开全文」） */
const COLLAPSED_CONCLUSION_CHARS = 220
/** 折叠态每组条目上限 */
const COLLAPSED_ITEMS = 2

interface AnalysisCardProps {
  title: string
  records: AnalysisRecord[]
  isLoading?: boolean
  onRetry?: (analysisId: number) => void
  /** 「追问灵犀」：把该条分析结论并入灵犀Agent 主对话继续追问（无 handler 时不显示入口） */
  onFollowUp?: (record: AnalysisRecord) => void
}

function FindingList(props: {
  heading: string
  items: Array<{
    key: string
    primary?: string
    secondary?: string
    category?: string
    evidence?: string[]
  }>
  collapsed?: boolean
}) {
  if (props.items.length === 0) return null
  const limit = props.collapsed ? COLLAPSED_ITEMS : props.items.length
  const visible = props.items.slice(0, limit)
  const hidden = props.items.length - visible.length
  return (
    <div className='space-y-1'>
      <p className='text-xs font-semibold'>{props.heading}</p>
      <ul className='space-y-1'>
        {visible.map((item) => (
          <li key={item.key} className='text-xs leading-relaxed'>
            {item.category && (
              <span
                className={cn(
                  'mr-1 rounded px-1 py-0.5 text-[10px] font-bold',
                  CATEGORY_CLASS[item.category] ?? 'bg-muted text-muted-foreground'
                )}
              >
                {item.category}
              </span>
            )}
            <span className='font-medium'>{item.primary}</span>
            {item.secondary && (
              <span className='text-muted-foreground'> {item.secondary}</span>
            )}
            {item.evidence && item.evidence.length > 0 && (
              <span
                className={cn(
                  'text-muted-foreground block',
                  props.collapsed ? 'truncate' : undefined
                )}
              >
                依据：{item.evidence.join('；')}
              </span>
            )}
          </li>
        ))}
      </ul>
      {hidden > 0 && (
        <p className='text-muted-foreground text-[11px]'>还有 {hidden} 条，展开查看</p>
      )}
    </div>
  )
}

function RecordBlock(props: {
  record: AnalysisRecord
  onRetry?: (id: number) => void
  onFollowUp?: (record: AnalysisRecord) => void
}) {
  const record = props.record
  const [expanded, setExpanded] = useState(false)
  const findings = record.findings
  const rootCauses = (findings?.rootCauses ?? []).map((item, index) => ({
    key: `cause-${index}`,
    primary: item.summary || item.category || '未命名根因',
    category: item.category,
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
  const conclusion = record.conclusion ?? ''
  const totalItems = rootCauses.length + anomalies.length + suggestions.length
  const collapsible =
    conclusion.length > COLLAPSED_CONCLUSION_CHARS || totalItems > COLLAPSED_ITEMS
  const shownConclusion =
    expanded || conclusion.length <= COLLAPSED_CONCLUSION_CHARS
      ? conclusion
      : `${conclusion.slice(0, COLLAPSED_CONCLUSION_CHARS)}…`
  /** 追问入口：仅已完成且确有结论的记录可带入主对话追问 */
  const canFollowUp =
    record.status === 'completed' && conclusion.trim().length > 0 && !!props.onFollowUp
  /** 重跑入口：失败或跳过（数据不完整）都可再分析一次 */
  const canRetry =
    (record.status === 'failed' || record.status === 'skipped') && !!props.onRetry

  return (
    <div className='space-y-2 rounded-lg border p-3'>
      <div className='flex flex-wrap items-center gap-2 text-xs'>
        <span className={cn('font-medium', STATUS_CLASS[record.status])}>
          {ANALYSIS_STATUS_LABELS[record.status]}
        </span>
        {record.severity && (
          <span className={cn('font-semibold', SEVERITY_CLASS[record.severity])}>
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
                本次执行人未配置模型，无法分析。请先到
                <a className='underline' href={withBasePath('/agent-providers')}>模型供应商</a>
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
          跳过原因：{record.errorMessage || '没有可分析的数据'}
        </p>
      )}

      {shownConclusion && (
        <p className='text-sm leading-relaxed whitespace-pre-wrap'>{shownConclusion}</p>
      )}
      <FindingList heading='根因' items={rootCauses} collapsed={!expanded} />
      <FindingList heading='异常' items={anomalies} collapsed={!expanded} />
      <FindingList heading='建议' items={suggestions} collapsed={!expanded} />
      {collapsible && (
        <Button
          variant='ghost'
          size='sm'
          className='text-muted-foreground h-6 w-fit gap-1 px-1 text-[11px]'
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? (
            <ChevronUp aria-hidden='true' className='size-3' />
          ) : (
            <ChevronDown aria-hidden='true' className='size-3' />
          )}
          {expanded ? '收起' : '展开全文'}
        </Button>
      )}

      <div className='text-muted-foreground flex items-center gap-3 text-[11px]'>
        {record.skillName && (
          <span>
            {record.skillName}
            {record.skillVersion ? ` v${record.skillVersion}` : ''}
          </span>
        )}
        {record.updatedAt && <span>{formatDateTime(record.updatedAt)}</span>}
        {canFollowUp || canRetry ? (
          <span className='ml-auto flex items-center gap-1'>
            {canFollowUp && (
              <AiButton
                size='xs'
                className='text-foreground h-6 px-2'
                onClick={() => props.onFollowUp?.(record)}
              >
                <Sparkles aria-hidden='true' className='size-3' />
                追问灵犀
              </AiButton>
            )}
            {canRetry && (
              <AiButton
                size='xs'
                className='text-foreground h-6 px-2'
                onClick={() => props.onRetry?.(record.id)}
              >
                <RefreshCw aria-hidden='true' className='size-3' />
                重新分析
              </AiButton>
            )}
          </span>
        ) : null}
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
            <RecordBlock
              key={record.id}
              record={record}
              onRetry={props.onRetry}
              onFollowUp={props.onFollowUp}
            />
          ))}
        </div>
      )}
    </section>
  )
}
