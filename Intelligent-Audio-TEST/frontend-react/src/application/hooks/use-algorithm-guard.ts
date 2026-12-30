/**
 * 全局算法必选守卫（任务/用例/设备等创建与开始测试的入口统一使用）。
 * 右上角算法切换器选「全部算法」时 store.algorithmId 为空串；此类写操作必须先选定
 * 一个在线算法（新增对象要关联算法，开始测试要落任务 algorithm_type）。
 */
import { useCallback } from 'react'
import { toast } from 'sonner'

import { useAlgorithmOptions } from '@/application/hooks/use-algorithm-options'
import { useAlgorithmStore } from '@/infrastructure/stores/algorithm-store'

export interface AlgorithmOptionState {
  options: readonly { value: string }[]
  isLoading: boolean
  isError: boolean
  canRead: boolean
}

/**
 * 解析当前全局算法的有效值（任务列表页 globalAlgorithmValid 与守卫共用同一口径）：
 * - 无 algorithm:read 权限：选项不下发、恒为空，无法确认持久化值仍在线 → 无效；
 * - 加载中 / 请求失败：选项未就绪或失败，无法校验在线性 → 无效（避免音频列表/设备抽屉
 *   带着陈旧的无效 algorithm_type 筛空列表或预填无效算法）；
 * - 已就绪：必须命中 GET /algorithm/options 返回的在线算法。
 */
export function resolveValidAlgorithmId(
  rawAlgorithmId: string,
  state: AlgorithmOptionState
): string {
  if (!rawAlgorithmId) return ''
  if (!state.canRead || state.isLoading || state.isError) return ''
  return state.options.some((o) => o.value === rawAlgorithmId) ? rawAlgorithmId : ''
}

export function useAlgorithmGuard() {
  const rawAlgorithmId = useAlgorithmStore((s) => s.algorithmId)
  const { options, isLoading, isError, canRead } = useAlgorithmOptions()
  const algorithmId = resolveValidAlgorithmId(rawAlgorithmId, {
    options,
    isLoading,
    isError,
    canRead,
  })

  const requireAlgorithm = useCallback(
    (action = '继续操作'): string | null => {
      if (algorithmId) return algorithmId
      toast.warning(`请先在右上角选择算法后再${action}`)
      return null
    },
    [algorithmId]
  )

  return { algorithmId, requireAlgorithm }
}
