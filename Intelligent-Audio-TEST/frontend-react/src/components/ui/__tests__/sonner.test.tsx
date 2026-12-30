/**
 * Sonner Toaster 无障碍文案中文化回归（E2E-KNOWN-008）：
 * 关闭按钮与通知容器默认英文 aria-label（Close toast / Notifications）不得外露。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, describe, expect, it } from 'vitest'

import { Toaster } from '@/components/ui/sonner'

describe('Sonner Toaster 无障碍文案', () => {
  afterEach(() => {
    toast.dismiss()
  })

  it('toast 关闭按钮使用中文可访问名称「关闭提示」', async () => {
    render(<Toaster />)
    toast.success('保存成功')

    const closeButton = await screen.findByRole('button', { name: '关闭提示' })
    expect(closeButton).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /close toast/i })
    ).not.toBeInTheDocument()
  })

  it('toast 关闭按钮使用中文名称点击后移除该条提示', async () => {
    render(<Toaster />)
    toast.success('保存成功')

    const closeButton = await screen.findByRole('button', { name: '关闭提示' })
    fireEvent.click(closeButton)

    await waitFor(() => {
      expect(screen.queryByText('保存成功')).not.toBeInTheDocument()
    })
  })

  it('通知容器区域使用中文 aria-label，无英文 Notifications', async () => {
    render(<Toaster />)
    toast.success('保存成功')

    const region = await screen.findByRole('region', { name: /^通知/ })
    expect(region).toHaveAttribute('aria-label', expect.stringMatching(/^通知/))
    expect(region.getAttribute('aria-label')).not.toMatch(/notifications/i)
  })
})
