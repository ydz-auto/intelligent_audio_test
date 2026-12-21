/**
 * API 卡展示字段：名称用模型名后，需在卡片上能看到供应商 / 版本 / 描述，
 * 避免同名 API（不同供应商）和同名设备在开始测试页无法区分。
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { ApiConfig } from '@/domain/models/apiConfig'

import { ApiCard } from '../api-card'

vi.mock('@/application/hooks/use-algorithm-options', () => ({
  useAlgorithmLabels: () => ({ voice_llm: '小艺语音大模型' }),
}))

function makeApi(overrides: Partial<ApiConfig> = {}): ApiConfig {
  return {
    id: 1,
    name: 'Doubao-Seed-Realtime-1.0',
    vendor: 'yibu',
    description: 'yibuapi 透传的实时语音网关',
    status: 'online',
    algorithmType: 'voice_llm',
    defaultMaxProcess: 5,
    defaultMaxTimeout: 30,
    defaultMaxAudioDuration: 60,
    healthScore: 100,
    endpoints: [
      {
        id: '1_0',
        endpoint: 'wss://api.example.com/realtime',
        name: null,
        maxProcess: 1,
        maxTimeout: 30,
        maxAudioDuration: 60,
        priority: 1,
        status: 'online',
        healthScore: 100,
        description: null,
        apiKeysSummary: null,
      },
    ],
    maxConcurrent: 5,
    protocol: 'websocket',
    streaming: true,
    meta: { version: '1.3.0.0' },
    audioConfig: null,
    ...overrides,
  }
}

function renderCard(api: ApiConfig) {
  render(
    <ApiCard
      api={api}
      selected={false}
      canTest={false}
      canEdit={false}
      canDelete={false}
      testing={false}
      onToggle={vi.fn()}
      onTestConnection={vi.fn()}
      onEdit={vi.fn()}
      onDelete={vi.fn()}
    />
  )
}

describe('ApiCard 供应商 / 版本 / 描述展示', () => {
  it('展示供应商、meta.version 版本与描述', () => {
    renderCard(makeApi())
    expect(screen.getByText('供应商')).toBeInTheDocument()
    expect(screen.getByText('yibu')).toBeInTheDocument()
    expect(screen.getByText('版本')).toBeInTheDocument()
    expect(screen.getByText('1.3.0.0')).toBeInTheDocument()
    expect(screen.getByText('描述')).toBeInTheDocument()
    expect(screen.getByText('yibuapi 透传的实时语音网关')).toBeInTheDocument()
  })

  it('缺供应商 / 版本 / 描述时展示「—」', () => {
    renderCard(makeApi({ vendor: null, meta: {}, description: null }))
    expect(screen.getAllByText('—').length).toBeGreaterThanOrEqual(3)
  })
})
