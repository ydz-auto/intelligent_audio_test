/**
 * 用例试听进度条定位（seek）回归：播放器只渲染 1 个进度 Thumb。
 * base-ui Slider 按 value 数组长度渲染 Thumb；播放器若传标量，wrapper 兜底 [min, max]
 * 会多渲染一个幽灵 Thumb，轨道点击按“最近 Thumb”取到越界索引，点击进度条无法定位。
 */
import { render } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { TestCaseListItem, TestCasePreview } from '@/domain/models/testCase'
import { AudioPlayerPanel } from '@/features/testcases/modals/audio-player-dialog'

vi.mock('@/application/devices/use-devices', () => ({
  usePlaybackDevices: () => ({ data: [], isLoading: false }),
}))

const preview: TestCasePreview = {
  testCaseId: 'tc-1',
  previewTaskId: null,
  status: 'success',
  message: null,
  duration: 4.116,
  playbackMode: 'frontend',
  audioId: null,
  audioStreamUrl: 'blob:round-1',
  audioStreamUrls: ['blob:round-1', 'blob:round-2'],
}

describe('用例试听进度条（seek）', () => {
  beforeEach(() => {
    vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockImplementation(
      () => Promise.resolve()
    )
    vi.spyOn(window.HTMLMediaElement.prototype, 'pause').mockImplementation(
      () => undefined
    )
  })

  it('多轮用例播放器只渲染一个进度 Thumb', () => {
    const { container } = render(
      <AudioPlayerPanel
        mode='frontend'
        onBack={vi.fn()}
        preview={preview}
        caseItem={
          { id: 'tc-1', name: 'case', config: {} } as unknown as TestCaseListItem
        }
      />
    )
    expect(
      container.querySelectorAll('[data-slot="slider-thumb"]')
    ).toHaveLength(1)
  })
})
