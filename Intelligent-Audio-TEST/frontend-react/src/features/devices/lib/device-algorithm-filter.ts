/**
 * 测试设备 × 全局算法过滤（16_设备域.md §2.2；INT-1622）。
 * 口径＝后端 DeviceListQuery.algorithm_type 的 `supported_algorithms` contains：
 * 列表为全量拉取（GET /test-devices?per_page=1000），故在 feature 层按同一语义过滤。
 * algorithmId 为空串＝「全部算法」（useAlgorithmStore 契约），原样返回。
 */
export function filterTestDevicesByAlgorithm<
  T extends { supportedAlgorithms?: string[] | null },
>(devices: T[], algorithmId: string): T[] {
  if (!algorithmId) return devices
  return devices.filter((device) => (device.supportedAlgorithms ?? []).includes(algorithmId))
}


/**
 * 测试 API × 全局算法过滤（与设备同口径：算法类型码精确匹配，null 不视为通用）。
 * algorithmId 为空串＝「全部算法」，原样返回。
 */
export function filterApiDevicesByAlgorithm<T extends { algorithmType: string | null }>(
  apis: T[],
  algorithmId: string
): T[] {
  if (!algorithmId) return apis
  return apis.filter((api) => api.algorithmType === algorithmId)
}
