/**
 * 全局算法必选守卫（任务/用例/设备等创建与开始测试的入口统一使用）。
 * 右上角算法切换器选「全部算法」时 store.algorithmId 为空串；此类写操作必须先选定
 * 一个在线算法（新增对象要关联算法，开始测试要落任务 algorithm_type）。
 */
import { useCallback } from 'react'
import { toast } from 'sonner'

import { useAlgorithmOptions } from '@/application/hooks/use-algorithm-options'
import { useAlgorithmStore } from '@/infrastructure/stores/algorithm-store'

export function useAlgorithmGuard() {
  const rawAlgorithmId = useAlgorithmStore((s) => s.algorithmId)
  const { options } = useAlgorithmOptions()
  // 选项列表已加载时校验当前值仍在线；未加载/无读取权限时按 store 非空放行，
  // 避免首屏 options 尚未回来就误拦已持久化的有效算法。
  const valid =
    Boolean(rawAlgorithmId) &&
    (options.length === 0 || options.some((o) => o.value === rawAlgorithmId))
  const algorithmId = valid ? rawAlgorithmId : ''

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
