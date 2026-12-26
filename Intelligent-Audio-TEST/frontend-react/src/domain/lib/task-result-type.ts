/**
 * 任务结果类型（TestResult.result_type）展示文案。
 *
 * 产品口径只有三类：real-time（实时）/ non-real-time（非实时）/ default（默认）。
 * 空值与其他非结果类型通道标记均归入 default（后端 normalize_result_type 同口径）。
 */
const TASK_RESULT_TYPE_LABELS: Record<string, string> = {
  'real-time': '实时',
  'non-real-time': '非实时',
  default: '默认',
}

export function taskResultTypeLabel(code?: string | null): string {
  const key = String(code ?? '').trim().toLowerCase()
  if (key === 'realtime' || key === 'real_time') {
    return TASK_RESULT_TYPE_LABELS['real-time']
  }
  return TASK_RESULT_TYPE_LABELS[key] ?? TASK_RESULT_TYPE_LABELS.default
}
