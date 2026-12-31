/**
 * 批量操作结构化计数解包公共工具（infrastructure/api 层）。
 * 后端计数字段统一为 snake_case 非负整数；缺省/非法/负值归一为 null，
 * 0 是有效值（调用方据此提示「未发生变更」，不可按假值回退）。
 */
export function parseCount(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 0) return null
  return value
}
