/**
 * 报告结果类型解析（实时 / 最终 / 录音 / 默认）。
 *
 * 资源键统一格式 `...-版本[-结果类型]`；历史报告可能只有 `resource_headers[].result_type`
 * 或只能从资源键后缀解析。该模块被报告视图与资源展示名共用，避免各处口径不一致。
 */
import type { ReportResourceHeader } from '@/domain/models/report'

/** 结果类型白名单（仅用于中文映射；未知值原样显示） */
export const RESULT_TYPE_CODES = ['realtime', 'final', 'recording', 'default'] as const
export const DEFAULT_RESULT_TYPE = 'default'

const RESULT_TYPE_LABELS: Record<string, string> = {
  realtime: '实时',
  final: '最终',
  recording: '录音',
  default: '默认',
}

/** 结果类型 → 中文（实时 / 最终 / 录音 / 默认；未知值原样） */
export function resultTypeText(code?: string | null): string {
  const key = String(code ?? '').trim().toLowerCase()
  if (!key) return RESULT_TYPE_LABELS[DEFAULT_RESULT_TYPE]
  return RESULT_TYPE_LABELS[key] ?? key
}

/**
 * 资源 → 结果类型：
 * ① `resource_headers[].result_type` 非空即用 → ② 资源键最后一个 `-` 段命中白名单 → ③「默认」。
 */
export function parseResultType(
  resourceKey?: string | null,
  headers: ReportResourceHeader[] = []
): string {
  const key = String(resourceKey ?? '')
  const declared = headers.find((h) => String(h.key) === key)?.result_type
  if (declared && String(declared).trim()) return String(declared).trim().toLowerCase()
  const tail = key.split('-').filter(Boolean).pop()?.toLowerCase()
  if (tail && (RESULT_TYPE_CODES as readonly string[]).includes(tail)) return tail
  return DEFAULT_RESULT_TYPE
}

/** 至少一个非「默认」结果类型 */
export function hasNonDefaultResultType(
  resourceKeys: string[],
  headers: ReportResourceHeader[] = []
): boolean {
  return resourceKeys.some((k) => parseResultType(k, headers) !== DEFAULT_RESULT_TYPE)
}

/**
 * 展示名追加非默认结果类型后缀（同设备多结果类型时消歧）。
 * 名称本身已含类型文案则不重复追加；默认类型保持原名。
 */
export function withResultTypeLabel(label: string, code?: string | null): string {
  const type = String(code ?? '').trim().toLowerCase() || DEFAULT_RESULT_TYPE
  if (type === DEFAULT_RESULT_TYPE) return label
  const text = resultTypeText(type)
  return label.includes(text) || label.toLowerCase().includes(type)
    ? label
    : `${label}（${text}）`
}
