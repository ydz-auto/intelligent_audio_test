/** LLM 分析 DTO → domain 模型（snake_case → camelCase）。 */
import type {
  AnalysisFinding,
  AnalysisRecord,
  AnalysisScope,
  AnalysisSeverity,
  AnalysisStatus,
  AnalysisVerdict,
} from '@/domain/models/aiAnalysis'
import type { AnalysisRecordDto } from '@/infrastructure/dto/aiAnalysis.dto'

const SCOPES: AnalysisScope[] = ['case_execution', 'case_evaluation', 'task']
const STATUSES: AnalysisStatus[] = ['pending', 'running', 'completed', 'failed', 'skipped']
const SEVERITIES: AnalysisSeverity[] = ['info', 'warning', 'critical']
const VERDICTS: AnalysisVerdict[] = ['accept', 'accept_with_risk', 'reject', 'insufficient_data']

function pick<T extends string>(values: T[], value: unknown, fallback: T): T {
  return values.includes(value as T) ? (value as T) : fallback
}

function toFinding(raw: unknown): AnalysisFinding | null {
  if (!raw || typeof raw !== 'object') return null
  const source = raw as Record<string, unknown>
  return {
    rootCauses: source.root_causes as AnalysisFinding['rootCauses'],
    anomalies: source.anomalies as AnalysisFinding['anomalies'],
    suggestions: source.suggestions as AnalysisFinding['suggestions'],
    confidence: typeof source.confidence === 'number' ? source.confidence : undefined,
    facts: (source.facts as Record<string, unknown>) ?? undefined,
  }
}

export function analysisFromDto(dto: AnalysisRecordDto): AnalysisRecord {
  return {
    id: dto.id,
    scope: pick(SCOPES, dto.scope, 'case_execution'),
    status: pick(STATUSES, dto.status, 'pending'),
    taskId: dto.task_id,
    testCaseId: dto.test_case_id ?? '',
    algorithmType: dto.algorithm_type ?? null,
    severity: dto.severity ? pick(SEVERITIES, dto.severity, 'info') : null,
    verdict: dto.verdict ? pick(VERDICTS, dto.verdict, 'insufficient_data') : null,
    conclusion: dto.conclusion ?? null,
    findings: toFinding(dto.findings),
    model: dto.model ?? null,
    skillName: dto.skill_name ?? null,
    skillVersion: dto.skill_version ?? null,
    errorCode: dto.error_code ?? null,
    errorMessage: dto.error_message ?? null,
    createdAt: dto.created_at ?? null,
    updatedAt: dto.updated_at ?? null,
    completedAt: dto.completed_at ?? null,
  }
}

export function analysisListFromDto(items: AnalysisRecordDto[] | undefined): AnalysisRecord[] {
  return (items ?? []).map(analysisFromDto)
}
