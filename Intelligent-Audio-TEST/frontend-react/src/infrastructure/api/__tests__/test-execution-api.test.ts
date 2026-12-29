/**
 * INT-1437 密钥池写侧契约：saveApi（POST/PUT /apis）endpoint 行内 textarea 草稿
 * 经 adapter 拆行转 api_keys 落库；留空不显式传 api_keys（保留既有池）；
 * apiKeysText 瞬态字段不回传请求体。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { API_BASE_URL, setSessionExpiredHandler } from '@/infrastructure/api/client'
import { saveApi, createTask } from '@/infrastructure/api/test-execution-api'
import { DEFAULT_EXECUTION_PARAMS } from '@/domain/models/testExecution'
import { authTokenStore } from '@/infrastructure/storage/auth-token'

const fetchMock = vi.fn()

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function queueResponses(...responses: Response[]): void {
  fetchMock.mockImplementation(() => {
    const next = responses.shift()
    if (!next) throw new Error('fetch 调用超出 mock 队列')
    return Promise.resolve(next)
  })
}

function lastCall(index = 0): [string, RequestInit] {
  return fetchMock.mock.calls[index] as [string, RequestInit]
}

describe('saveApi meta / audio_config 写侧（INT-1777）', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockReset()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  it('dirty meta → 请求体带整块 meta；audioConfig → 顶层 audio_config（不是 meta.audio_config）', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, data: null }))
    await saveApi({
      id: 7,
      name: '接线测试_API',
      meta: { protocol: 'https', appendix_test: 1, method: 'POST' },
      audioConfig: { sample_rate: 16000, bit_depth: 's16', channels: 1, container: 'pcm' },
    })
    const [, init] = lastCall()
    const body = JSON.parse(String(init.body))
    expect(body.meta).toEqual({ protocol: 'https', appendix_test: 1, method: 'POST' })
    expect(body.audio_config).toEqual({
      sample_rate: 16000,
      bit_depth: 's16',
      channels: 1,
      container: 'pcm',
    })
    expect(body.meta.audio_config).toBeUndefined()
  })

  it('未触碰 meta / audio_config → 请求体不带这两个键（避免 {} 清空全表）', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, data: null }))
    await saveApi({ id: 8, name: '仅改名' })
    const body = JSON.parse(String(lastCall()[1].body))
    expect('meta' in body).toBe(false)
    expect('audio_config' in body).toBe(false)
  })

  it('显式清除 audio_config → 顶层 audio_config 传 {}', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, data: null }))
    await saveApi({ id: 9, name: '清除音频格式', audioConfig: {} })
    const body = JSON.parse(String(lastCall()[1].body))
    expect(body.audio_config).toEqual({})
  })
})

describe('saveApi 密钥池写侧（INT-1437）', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockReset()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  it('POST：apiKeysText 草稿拆行 → endpoints[].api_keys（每行一个 key）', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, message: 'ok', data: { id: 5 } }))
    await saveApi({
      name: '密钥池API',
      endpoints: [
        {
          id: null,
          endpoint: 'https://ep.example.com/v1/asr',
          name: '主端点',
          maxProcess: 5,
          maxTimeout: 30,
          maxAudioDuration: 60,
          priority: 1,
          status: 'online',
          healthScore: null,
          description: null,
          apiKeysSummary: null,
          apiKeysText: 'sk-a1\n  sk-b2\n\nsk-c3',
        },
      ],
    })
    const [url, init] = lastCall()
    expect(url).toBe(`${API_BASE_URL}/apis`)
    expect(init.method).toBe('POST')
    const body = JSON.parse(String(init.body))
    expect(body.endpoints[0].api_keys).toEqual(['sk-a1', 'sk-b2', 'sk-c3'])
    expect('apiKeysText' in body.endpoints[0]).toBe(false)
  })

  it('PUT：textarea 留空不显式传 api_keys（后端保留既有池）', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, data: null }))
    await saveApi({
      id: 5,
      name: '密钥池API',
      endpoints: [
        {
          id: null,
          endpoint: 'https://ep.example.com/v1/asr',
          name: '主端点',
          maxProcess: 5,
          maxTimeout: 30,
          maxAudioDuration: 60,
          priority: 1,
          status: 'online',
          healthScore: null,
          description: null,
          apiKeysSummary: { count: 2, tails: ['a1b2', 'c3d4'] },
          apiKeysText: '   \n',
        },
      ],
    })
    const [url, init] = lastCall()
    expect(url).toBe(`${API_BASE_URL}/apis/5`)
    expect(init.method).toBe('PUT')
    const body = JSON.parse(String(init.body))
    expect('api_keys' in body.endpoints[0]).toBe(false)
  })

  it('POST：显式 apiKeys 数组兜底 → endpoints[].api_keys', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, data: { id: 6 } }))
    await saveApi({
      name: '密钥池API',
      endpoints: [
        {
          id: null,
          endpoint: 'https://ep.example.com/v2/asr',
          name: '副端点',
          maxProcess: 3,
          maxTimeout: 60,
          maxAudioDuration: 90,
          priority: 2,
          status: 'online',
          healthScore: null,
          description: null,
          apiKeysSummary: null,
          apiKeys: ['sk-x1', ' sk-x2 '],
        },
      ],
    })
    const body = JSON.parse(String(lastCall()[1].body))
    expect(body.endpoints[0].api_keys).toEqual(['sk-x1', 'sk-x2'])
  })
})

describe('saveApi 协议 × 流式性写侧（INT-1800：两维新字段，device_type 永久退场）', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockReset()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  it('POST：请求体带 protocol / streaming，且不含 device_type', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, data: { id: 11 } }))
    await saveApi({ name: '接线测试_协议流式', protocol: 'http', streaming: false })
    const [url, init] = lastCall()
    expect(url).toBe(`${API_BASE_URL}/apis`)
    expect(init.method).toBe('POST')
    const body = JSON.parse(String(init.body))
    expect(body.protocol).toBe('http')
    expect(body.streaming).toBe(false)
    expect('device_type' in body).toBe(false)
  })

  it('PUT：websocket + 流式 原样下发，streaming 是布尔而不是字符串', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, data: null }))
    await saveApi({ id: 12, name: '接线测试_WS', protocol: 'websocket', streaming: true })
    const [url, init] = lastCall()
    expect(url).toBe(`${API_BASE_URL}/apis/12`)
    expect(init.method).toBe('PUT')
    const body = JSON.parse(String(init.body))
    expect(body.protocol).toBe('websocket')
    expect(body.streaming).toBe(true)
    expect('device_type' in body).toBe(false)
  })

  it('未传两维 → 请求体不带这两个键（后端写侧缺省 http / 非流式）', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, data: null }))
    await saveApi({ id: 13, name: '仅改名' })
    const body = JSON.parse(String(lastCall()[1].body))
    expect('protocol' in body).toBe(false)
    expect('streaming' in body).toBe(false)
    expect('device_type' in body).toBe(false)
  })
})

describe('createTask 任务级音频投递方式', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockReset()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  it('config.audio_delivery 默认 speaker，选择 device_feed 时随任务落库', async () => {
    queueResponses(jsonResponse({ success: true, code: 0, data: { id: 21 } }))
    await createTask({
      name: '任务-音箱',
      algorithmType: null,
      testCaseIds: ['c1'],
      filterAllMode: false,
      deviceIds: [1],
      apiIds: [],
      targetModes: [],
      targetDeviceAssignments: [{ deviceType: 'physical', deviceId: '1' }],
      params: { ...DEFAULT_EXECUTION_PARAMS },
    })
    let body = JSON.parse(String(lastCall()[1].body))
    expect(body.config.audio_delivery).toBe('speaker')
    expect(body.config.mix_mode).toBe('realtime')

    fetchMock.mockReset()
    queueResponses(jsonResponse({ success: true, code: 0, data: { id: 22 } }))
    await createTask({
      name: '任务-灌音',
      algorithmType: null,
      testCaseIds: ['c1'],
      filterAllMode: false,
      deviceIds: [1],
      apiIds: [],
      targetModes: [],
      targetDeviceAssignments: [{ deviceType: 'physical', deviceId: '1' }],
      deviceAudioModes: {
        '1': { audioDelivery: 'device_feed', mixMode: 'offline' },
      },
      params: {
        ...DEFAULT_EXECUTION_PARAMS,
        audioDelivery: 'device_feed',
        mixMode: 'offline',
      },
    })
    body = JSON.parse(String(lastCall()[1].body))
    expect(body.config.audio_delivery).toBe('device_feed')
    expect(body.config.mix_mode).toBe('offline')
    expect(body.config.device_audio_modes).toEqual({
      '1': { audio_delivery: 'device_feed', mix_mode: 'offline' },
    })
  })
})
