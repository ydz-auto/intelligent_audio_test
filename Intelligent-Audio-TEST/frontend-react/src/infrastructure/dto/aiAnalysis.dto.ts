/** LLM 分析 API DTO（infrastructure 层唯一接触 snake_case 的位置）。 */

export interface AnalysisRecordDto {
  id: number
  scope: string
  status: string
  task_id: number
  test_case_id: string
  algorithm_type?: string | null
  severity?: string | null
  verdict?: string | null
  conclusion?: string | null
  findings?: Record<string, unknown> | null
  model?: string | null
  skill_name?: string | null
  skill_version?: string | null
  tokens_in?: number | null
  tokens_out?: number | null
  latency_ms?: number | null
  error_code?: string | null
  error_message?: string | null
  created_at?: string | null
  updated_at?: string | null
  completed_at?: string | null
}

export interface AnalysisListDto {
  items: AnalysisRecordDto[]
}
