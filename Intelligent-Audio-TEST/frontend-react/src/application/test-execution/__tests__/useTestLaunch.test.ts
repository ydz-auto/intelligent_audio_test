/**
 * 开始测试校验：未选择全局算法时不允许开始（必须先关联算法）。
 */
import { renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { useTestLaunch } from '@/application/test-execution/useTestLaunch'

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
}))
vi.mock('@/infrastructure/api/test-execution-api', () => ({
  createTask: vi.fn(),
  startTask: vi.fn(),
}))

const baseOpts = {
  hasCases: true,
  devices: [{ id: 1, name: '设备A', status: 'online' } as never],
  apis: [],
  deviceIds: [1],
  apiIds: [],
}

describe('useTestLaunch.validate 算法必选', () => {
  it('未选择算法时返回提示并阻断开始', () => {
    const { result } = renderHook(() => useTestLaunch())
    const errors = result.current.validate({ ...baseOpts, algorithmType: undefined })
    expect(errors).toContain('请先在右上角选择算法后再开始测试')
  })

  it('已选择算法且资源在线时校验通过', () => {
    const { result } = renderHook(() => useTestLaunch())
    const errors = result.current.validate({ ...baseOpts, algorithmType: 'voice_llm' })
    expect(errors).toEqual([])
  })
})
