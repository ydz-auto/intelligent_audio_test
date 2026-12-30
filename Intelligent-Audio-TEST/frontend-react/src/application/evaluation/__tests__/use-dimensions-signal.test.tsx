/**
 * 评估维度查询取消：维度/音频标记请求收到 React Query signal，组件卸载时 abort；
 * 算法切换（options 查询键变化）时旧请求被 abort。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  useDimensionOptions,
  useEvaluationDimensions,
} from '@/application/evaluation/use-dimensions'

const apiMocks = vi.hoisted(() => ({
  fetchEvaluationDimensions: vi.fn(),
  fetchDimensionAudioFlags: vi.fn(),
  fetchDimensionOptions: vi.fn(),
}))

vi.mock('@/infrastructure/api/evaluation-api', async (importOriginal) => {
  const actual =
    await importOriginal<
      typeof import('@/infrastructure/api/evaluation-api')
    >()
  return {
    ...actual,
    fetchEvaluationDimensions: apiMocks.fetchEvaluationDimensions,
    fetchDimensionAudioFlags: apiMocks.fetchDimensionAudioFlags,
    fetchDimensionOptions: apiMocks.fetchDimensionOptions,
  }
})

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
}

describe('评估维度查询 signal 透传与取消', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('useEvaluationDimensions 卸载时 abort 两个在途请求', async () => {
    let dimensionsSignal: AbortSignal | undefined
    let flagsSignal: AbortSignal | undefined
    const pending = new Promise(() => undefined)
    apiMocks.fetchEvaluationDimensions.mockImplementation(
      (options: { signal?: AbortSignal }) => {
        dimensionsSignal = options.signal
        return pending
      }
    )
    apiMocks.fetchDimensionAudioFlags.mockImplementation(
      (options: { signal?: AbortSignal }) => {
        flagsSignal = options.signal
        return pending
      }
    )

    const { unmount } = renderHook(() => useEvaluationDimensions(), {
      wrapper: createWrapper(),
    })

    await waitFor(() => {
      expect(apiMocks.fetchEvaluationDimensions).toHaveBeenCalledTimes(1)
      expect(apiMocks.fetchDimensionAudioFlags).toHaveBeenCalledTimes(1)
    })
    expect(dimensionsSignal?.aborted).toBe(false)
    expect(flagsSignal?.aborted).toBe(false)

    unmount()

    expect(dimensionsSignal?.aborted).toBe(true)
    expect(flagsSignal?.aborted).toBe(true)
  })

  it('算法筛选快速切换：旧 options 请求被 abort', async () => {
    let firstSignal: AbortSignal | undefined
    let secondSignal: AbortSignal | undefined
    const pending = new Promise(() => undefined)
    apiMocks.fetchDimensionOptions.mockImplementation(
      (algorithmType: string, options: { signal?: AbortSignal }) => {
        if (algorithmType === 'algo-a') firstSignal = options.signal
        if (algorithmType === 'algo-b') secondSignal = options.signal
        return pending
      }
    )

    const { rerender } = renderHook(
      (props: { algorithm: string }) => useDimensionOptions(props.algorithm),
      { initialProps: { algorithm: 'algo-a' }, wrapper: createWrapper() }
    )

    await waitFor(() =>
      expect(apiMocks.fetchDimensionOptions).toHaveBeenCalledWith(
        'algo-a',
        expect.any(Object)
      )
    )
    expect(firstSignal?.aborted).toBe(false)

    rerender({ algorithm: 'algo-b' })
    await waitFor(() =>
      expect(apiMocks.fetchDimensionOptions).toHaveBeenCalledWith(
        'algo-b',
        expect.any(Object)
      )
    )

    expect(firstSignal?.aborted).toBe(true)
    expect(secondSignal?.aborted).toBe(false)
  })
})
