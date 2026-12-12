/**
 * 试听弹窗总时长口径：有真实流时只认媒体元数据，元数据未到 / 流不可用显示「—」（INT-1860）；
 * 无可用播放地址时整块换「音频暂不可播放」失败态，不再派生假时长、不做模拟播放（INT-1905 P3-3）。
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { stream } from '@/infrastructure/api/audios-api'

import { AudioPlayerModal, type AudioItemMeta } from '../audio-player-modal'

vi.mock('@/infrastructure/api/audios-api', () => ({
  stream: vi.fn(async () => 'https://rustfs.local/iat/case_pcm/402/user_wav.wav?sign=x'),
  streamByPath: vi.fn(async (path: string) => `blob:${path}`),
}))

vi.mock('@/infrastructure/api/audio-playable-url', () => ({
  resolvePlayableUrl: vi.fn(async (url: string) => `blob:${url}`),
}))

const PRESIGNED_URL = 'https://rustfs.local/iat/case_pcm/402/user_wav.wav?sign=x'

const realStreamAudio: AudioItemMeta = {
  audio_id: 'user_wav',
  audio_name: 'user_wav',
  audio_type: 'result',
  url: PRESIGNED_URL,
}

function durationText(): string {
  return screen.getByTestId('audio-duration').textContent ?? ''
}

/** Dialog 内容经 base-ui Portal 挂到 document.body，不在 render 的 container 里 */
function audioElement(): HTMLAudioElement {
  const el = document.querySelector('audio')
  if (!el) throw new Error('未渲染 <audio> 元素')
  return el
}

/**
 * 按真实使用路径打开（先挂载关闭态再切 open）：Dialog 首次挂载即 open 时内容要到
 * mount effect 之后才出现，`<audio>` 的 ref/事件监听会错过该 commit；用户点开弹窗时
 * 组件早已挂载，走的正是「关闭 → 打开」这条路径。
 */
function renderOpened(audio: AudioItemMeta) {
  const view = render(<AudioPlayerModal open={false} onOpenChange={() => {}} audio={audio} />)
  view.rerender(<AudioPlayerModal open onOpenChange={() => {}} audio={audio} />)
  return view
}

describe('AudioPlayerModal 总时长（INT-1860）', () => {
  it('真实流不可用（未拿到元数据 / error）时总时长显示「—」，不显示派生时长', async () => {
    renderOpened(realStreamAudio)

    // 派生时长对 user_wav 是 0:36，修复前这里会显示该假值
    expect(durationText()).toBe('—')
    expect(screen.queryByText('0:36')).toBeNull()

    fireEvent.error(audioElement())

    expect(await screen.findByText('音频播放失败，请检查音频文件是否有效')).toBeTruthy()
    expect(durationText()).toBe('—')
    expect(screen.queryByText('0:36')).toBeNull()
  })

  it('真实流 loadedmetadata 到达后显示媒体真实时长', async () => {
    renderOpened(realStreamAudio)
    const el = audioElement()
    // jsdom 的 HTMLMediaElement 不加载媒体，直接注入元数据时长再触发事件
    Object.defineProperty(el, 'duration', { configurable: true, value: 87.6 })
    fireEvent(el, new Event('loadedmetadata'))

    await waitFor(() => expect(durationText()).toBe('1:27'))
  })

  it('无播放地址（无 url 且无数字 audio_id）时换失败态，不派生演示时长、不出现 mock 文案', () => {
    renderOpened({ audio_id: 'user_wav', audio_name: 'user_wav', audio_type: 'result' })

    // INT-1905 P3-3：不再按 audio_id 派生 0:36，也不展示假进度
    expect(screen.getByText('音频暂不可播放')).toBeTruthy()
    expect(screen.queryByTestId('audio-duration')).toBeNull()
    expect(screen.queryByText('0:36')).toBeNull()
    expect(screen.queryByText(/mock/)).toBeNull()
    expect(screen.queryByRole('slider', { name: '播放进度' })).toBeNull()
  })

  it('GET /audios/{id}/stream 取不到地址时换失败态，不派生演示时长', async () => {
    vi.mocked(stream).mockRejectedValueOnce(new Error('no stream'))
    renderOpened({ audio_id: 402, audio_name: 'user_wav', audio_type: 'result' })

    expect(await screen.findByText('音频播放地址获取失败，请稍后重试')).toBeTruthy()
    expect(screen.getByText('音频暂不可播放')).toBeTruthy()
    expect(screen.queryByTestId('audio-duration')).toBeNull()
    expect(screen.queryByText('0:36')).toBeNull()
  })

  it('网关相对地址（取流走服务器）经服务器取流转 blob 后渲染播放器，不落入失败态', async () => {
    const gatewayUrl = '/api/v1/audios/download?path=oss://case_result/473/6YF0126211000225/user_wav.wav'
    renderOpened({
      audio_id: 'oss://case_result/473/6YF0126211000225/user_wav.wav',
      audio_name: 'user_wav',
      audio_type: 'result',
      url: gatewayUrl,
    })

    await waitFor(() =>
      expect(audioElement().getAttribute('src')).toBe(`blob:${gatewayUrl}`)
    )
    expect(screen.queryByText('音频暂不可播放')).toBeNull()
    expect(screen.getByRole('button', { name: '播放' })).toBeTruthy()
  })

  it('静态路径（结果音频 audio_file）经 stream-by-path 取流后渲染播放器，不落入失败态', async () => {
    const p = 'oss://case_result/473/37683790-2a01-41e7-a4a7-30f473ddc6d6/6YF0126211000225/r0_in_raw1.wav'
    renderOpened({
      audio_id: p,
      audio_name: 'r0_in_raw1',
      audio_type: 'result',
      path: p,
    })

    await waitFor(() => expect(audioElement().getAttribute('src')).toBe(`blob:${p}`))
    expect(screen.queryByText('音频暂不可播放')).toBeNull()
    expect(screen.getByRole('button', { name: '播放' })).toBeTruthy()
  })
})

describe('AudioPlayerModal 下载当前音频', () => {
  it('下载按钮取播放地址字节并以下载名落盘（文件名取音频路径末段）', async () => {
    const blob = new Blob(['audio-bytes'], { type: 'audio/wav' })
    const fetchMock = vi.fn(async () => ({ ok: true, blob: async () => blob }) as unknown as Response)
    vi.stubGlobal('fetch', fetchMock)
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const createObjectURL = vi.fn(() => 'blob:mock-audio')
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL })
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() })

    renderOpened({
      audio_id: 'A 0.00s - 3.44s',
      audio_name: 'A 0.00s - 3.44s',
      audio_type: 'result',
      path: 'oss://case_result/539/abc/api/timeline_ai.wav',
    })

    await waitFor(() =>
      expect(audioElement().getAttribute('src')).toBe(
        'blob:oss://case_result/539/abc/api/timeline_ai.wav'
      )
    )

    fireEvent.click(screen.getByRole('button', { name: '下载' }))

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('blob:oss://case_result/539/abc/api/timeline_ai.wav')
    )
    await waitFor(() => expect(clickSpy).toHaveBeenCalled())
    const anchor = clickSpy.mock.instances[0] as unknown as HTMLAnchorElement
    expect(anchor.download).toBe('timeline_ai.wav')
  })
})

describe('AudioPlayerModal 类型展示口径（INT-2685）', () => {
  const cases: Array<[string, string]> = [
    ['reference', '参考音频'],
    ['result', '结果音频'],
    ['dry', '干声 (信号音频)'],
    ['noise', '噪声'],
    ['prompt', '提示词音频'],
    ['api', 'API测试音频'],
  ]

  it.each(cases)('%s：弹窗只展示中文类型，不外露原始枚举', (audioType, label) => {
    renderOpened({
      audio_id: 402,
      audio_name: 'user_wav',
      audio_type: audioType,
      url: PRESIGNED_URL,
    })

    const dialog = document.querySelector('[data-slot="dialog-content"]') as HTMLElement
    expect(within(dialog).getByText(label)).toBeTruthy()
    // 修复前徽标直接渲染 audio.audio_type，弹窗里会出现英文原值
    expect(within(dialog).queryByText(audioType)).toBeNull()
  })
})

describe('AudioPlayerModal 超长音频名渲染（INT-2090）', () => {
  it('超长音频名：标题单行截断（truncate）+ title 提示完整名，控制组不丢、内容容器可收缩', () => {
    const longName = `超长音频名_${'这是一段非常长的音频名称用于验证超长音频名渲染问题'.repeat(10)}`
    renderOpened({
      audio_id: 402,
      audio_name: longName,
      audio_type: 'result',
      device_name: `设备_${'非常长的设备名称'.repeat(8)}`,
      url: PRESIGNED_URL,
    })

    const titleEl = screen.getByText(longName)
    // 单行截断由 truncate（overflow hidden + nowrap + ellipsis）承担；title 悬停展示完整名
    expect(titleEl.className).toContain('truncate')
    expect(titleEl.getAttribute('title')).toBe(longName)

    // 弹窗内容容器 grid item 可收缩（min-w-0），超长名不把弹窗撑到完整宽度
    const contentBox = titleEl.closest('[data-slot="dialog-content"]')?.querySelector('.space-y-4')
    expect(contentBox?.className).toContain('min-w-0')

    // 控制组（播放/停止）仍完整渲染
    expect(screen.getByRole('button', { name: '播放' })).toBeTruthy()
    expect(screen.getByRole('button', { name: '停止' })).toBeTruthy()
    expect(screen.getByRole('slider', { name: '播放进度' })).toBeTruthy()
  })
})
