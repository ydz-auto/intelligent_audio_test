/**
 * 轮次算法参数步骤开关回归：algorithm_params 存量值是字符串 "true"/"false"，
 * 开关必须按字符串语义解析——否则 Boolean("false") 会把「是否为拒识内容」
 * 误显示为开启，与实际落库值（false，评估侧按非拒识轮跳过）不一致。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { AlgorithmParamsStep } from '@/features/testcases/modals/round-config/algo-params-step'
import {
  fetchAlgorithmFormSchema,
  type AlgorithmFormSchema,
} from '@/infrastructure/api/algorithm-form-api'
import type { RoundAlgorithmParamItem } from '@/domain/models/testCaseRound'

vi.mock('@/infrastructure/api/algorithm-form-api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/infrastructure/api/algorithm-form-api')>()
  return { ...actual, fetchAlgorithmFormSchema: vi.fn() }
})

const mockedSchema = vi.mocked(fetchAlgorithmFormSchema)

/** 照实测契约：is_reject 为 switch 语义字段，component=input、type=switch、defaultValue=true */
const SCHEMA: AlgorithmFormSchema = {
  algorithmType: 'voice_llm',
  algorithmName: '小艺语音大模型',
  description: null,
  groups: [],
  fields: [
    {
      code: 'is_reject',
      label: '是否为拒识内容',
      component: 'input',
      type: 'switch',
      required: false,
      defaultValue: true,
      helpText: null,
      hidden: false,
      scope: 'common',
    },
  ],
}

const setup = (value: RoundAlgorithmParamItem[]) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const onChange = vi.fn()
  render(
    <QueryClientProvider client={client}>
      <AlgorithmParamsStep algorithmType='voice_llm' value={value} onChange={onChange} />
    </QueryClientProvider>
  )
  return { onChange }
}

describe('AlgorithmParamsStep 开关取值', () => {
  beforeEach(() => {
    mockedSchema.mockReset()
    mockedSchema.mockResolvedValue(SCHEMA)
  })

  it('存量字符串 "false" 显示为关闭', async () => {
    setup([{ field_code: 'is_reject', field_value: 'false' }])
    expect(await screen.findByRole('switch', { name: '是否为拒识内容' })).toHaveAttribute(
      'aria-checked',
      'false'
    )
  })

  it('存量字符串 "true" 显示为开启', async () => {
    setup([{ field_code: 'is_reject', field_value: 'true' }])
    expect(await screen.findByRole('switch', { name: '是否为拒识内容' })).toHaveAttribute(
      'aria-checked',
      'true'
    )
  })

  it('未配置时回退 schema 默认值', async () => {
    setup([])
    expect(await screen.findByRole('switch', { name: '是否为拒识内容' })).toHaveAttribute(
      'aria-checked',
      'true'
    )
  })

  it('切换后写回布尔值', async () => {
    const user = userEvent.setup()
    const { onChange } = setup([{ field_code: 'is_reject', field_value: 'false' }])
    await user.click(await screen.findByRole('switch', { name: '是否为拒识内容' }))
    expect(onChange).toHaveBeenCalledWith([{ field_code: 'is_reject', field_value: true }])
  })
})
