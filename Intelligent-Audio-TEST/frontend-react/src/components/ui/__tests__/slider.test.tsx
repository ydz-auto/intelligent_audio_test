/**
 * Slider 可访问名称：Base UI 的 aria-label 默认只落 Root 容器，真正 role=slider
 * 的 input[type=range] 在 Thumb 内；包装层必须把标签透传到每个拇指并覆盖多值滑块。
 */
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { Slider } from '@/components/ui/slider'

describe('Slider 可访问名称', () => {
  beforeEach(() => {
    // jsdom 默认 rect 为 0，Base UI Slider 会因无法测量位置而隐藏拇指并跳过无障碍树
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 100,
      height: 10,
      top: 0,
      left: 0,
      right: 100,
      bottom: 10,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect)
  })

  it('aria-label 透传到滑块 input（role=slider）', async () => {
    render(<Slider aria-label='播放进度' value={[30]} />)

    expect(await screen.findByRole('slider', { name: '播放进度' })).toBeInTheDocument()
  })

  it('多值滑块按索引生成可区分的可访问名称', async () => {
    render(<Slider aria-label='范围' value={[20, 80]} />)

    expect(await screen.findByRole('slider', { name: '范围 1' })).toBeInTheDocument()
    expect(await screen.findByRole('slider', { name: '范围 2' })).toBeInTheDocument()
  })

  it('未提供标签时回落中文默认名，不产生无名滑块', async () => {
    render(<Slider value={[30]} />)

    expect(await screen.findByRole('slider', { name: '滑块' })).toBeInTheDocument()
  })
})
