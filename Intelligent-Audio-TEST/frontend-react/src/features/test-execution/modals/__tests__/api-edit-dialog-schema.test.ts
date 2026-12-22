/**
 * API 编辑弹窗表单 Schema / 初值计算（从 api-edit-dialog.tsx 拆出）回归锁。
 */
import { describe, expect, it } from 'vitest'

import type { ApiConfig } from '@/domain/models/apiConfig'
import { DEFAULT_API_PROTOCOL, DEFAULT_API_STREAMING } from '@/domain/models/apiProtocol'

import {
  apiFormSchema,
  computeFormValues,
  endpointKey,
} from '../api-edit-dialog/schema'

describe('computeFormValues', () => {
  it('新建态返回缺省值并选中全局算法', () => {
    const values = computeFormValues(
      undefined,
      [{ id: 'algo-a', name: '算法A' }, { id: 'algo-b', name: '算法B' }],
      'algo-b'
    )
    expect(values).toMatchObject({
      name: '',
      vendor: '',
      version: '',
      algorithmType: 'algo-b',
      maxProcess: 5,
      description: '',
      protocol: DEFAULT_API_PROTOCOL,
      streaming: DEFAULT_API_STREAMING,
    })
  })

  it('编辑态回填 API 字段并保留 meta.version', () => {
    const api = {
      name: 'API-1',
      vendor: 'v',
      algorithmType: 'algo-a',
      defaultMaxProcess: 9,
      description: 'desc',
      protocol: 'websocket',
      streaming: true,
      meta: { version: '2.1' },
    } as unknown as ApiConfig
    const values = computeFormValues(api, [], 'algo-b')
    expect(values).toMatchObject({
      name: 'API-1',
      vendor: 'v',
      version: '2.1',
      algorithmType: 'algo-a',
      maxProcess: 9,
      description: 'desc',
      protocol: 'websocket',
      streaming: true,
    })
  })

  it('非法协议回退缺省协议', () => {
    const api = {
      name: 'API-2',
      protocol: 'not-a-protocol',
      streaming: false,
    } as unknown as ApiConfig
    const values = computeFormValues(api, [], '')
    expect(values.protocol).toBe(DEFAULT_API_PROTOCOL)
  })
})

describe('apiFormSchema', () => {
  const valid = {
    name: 'API',
    algorithmType: 'algo',
    maxProcess: 5,
    protocol: 'http',
    streaming: false,
  }

  it('合法输入通过', () => {
    expect(apiFormSchema.safeParse(valid).success).toBe(true)
  })

  it('maxProcess 越界或留空落中文提示', () => {
    const zero = apiFormSchema.safeParse({ ...valid, maxProcess: 0 })
    expect(zero.success).toBe(false)
    if (!zero.success) {
      expect(zero.error.issues[0].message).toBe('请输入 1~128 的整数')
    }
    const empty = apiFormSchema.safeParse({ ...valid, maxProcess: Number.NaN })
    expect(empty.success).toBe(false)
  })

  it('必填项缺失拒绝', () => {
    expect(apiFormSchema.safeParse({ ...valid, name: '' }).success).toBe(false)
    expect(apiFormSchema.safeParse({ ...valid, algorithmType: '' }).success).toBe(false)
  })
})

describe('endpointKey', () => {
  it('生成非空短随机串且互不相同', () => {
    const a = endpointKey()
    const b = endpointKey()
    expect(a).toMatch(/^[a-z0-9]{4,}$/)
    expect(a).not.toBe(b)
  })
})
