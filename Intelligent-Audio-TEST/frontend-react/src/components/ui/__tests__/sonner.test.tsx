/**
 * Sonner Toaster 无障碍文案中文化回归（E2E-KNOWN-008）：
 * 关闭按钮与通知容器默认英文 aria-label（Close toast / Notifications）不得外露。
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, describe, expect, it } from 'vitest'

import { NotificationToastToolbar } from '@/components/notification-toast-toolbar'
import { Toaster } from '@/components/ui/sonner'
import { ThemeProvider } from '@/context/theme-provider'

describe('Sonner Toaster 无障碍文案', () => {
  afterEach(() => {
    toast.dismiss()
    document.documentElement.classList.remove('dark', 'light')
    localStorage.clear()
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
    expect(region).toHaveAttribute('aria-live', 'polite')
  })

  it('深色主题下 Toaster 同步 dark 主题与语义色', async () => {
    render(
      <ThemeProvider defaultTheme='dark'>
        <Toaster />
      </ThemeProvider>
    )
    toast.error('保存失败')

    const toaster = await waitFor(() => {
      const el = document.querySelector('[data-sonner-toaster]')
      if (!el) throw new Error('toaster 未渲染')
      return el
    })
    expect(toaster).toHaveAttribute('data-sonner-theme', 'dark')
    const toastEl = document.querySelector('[data-sonner-toast]')
    expect(toastEl).toHaveAttribute('data-type', 'error')
    expect(toastEl).toHaveAttribute('data-rich-colors', 'true')
    expect(toastEl).toHaveClass('notification-toast')
  })

  it('超长文案通知卡片受限宽类约束，关闭按钮可见可点且可关闭', async () => {
    render(<Toaster />)
    toast.error('超长标题'.repeat(80), {
      description: '超长描述'.repeat(800),
    })

    const toastEl = await waitFor(() => {
      const el = document.querySelector('[data-sonner-toast]')
      if (!el) throw new Error('toast 未渲染')
      return el
    })
    expect(toastEl).toHaveClass('notification-toast')
    const description = toastEl.querySelector('[data-description]')
    expect(description).toHaveClass('notification-toast-description')

    const closeButton = screen.getByRole('button', { name: '关闭提示' })
    expect(closeButton).toBeVisible()
    expect(closeButton).toBeEnabled()
    expect(closeButton.tagName).toBe('BUTTON')
    fireEvent.click(closeButton)

    await waitFor(() => {
      expect(screen.queryByText(/超长标题/)).not.toBeInTheDocument()
    })
  })

  it('通知工具条显示总数/折叠数与「全部清除」，全部清除后通知 toast 与工具条消失', async () => {
    render(
      <>
        <Toaster />
        <NotificationToastToolbar />
      </>
    )
    toast.info('提示 1', { id: 'notify:test:1' })
    toast.info('提示 2', { id: 'notify:test:2' })
    toast.info('提示 3', { id: 'notify:test:3' })
    toast.info('提示 4', { id: 'notify:test:4' })

    const toolbar = await screen.findByRole('group', { name: '通知操作' })
    await waitFor(() => {
      expect(toolbar).toHaveTextContent('共 4 条通知（已折叠 1 条）')
    })
    expect(toolbar.className).toContain('z-50')
    expect(toolbar.className).not.toContain('z-[1000000000]')
    const clearButton = screen.getByRole('button', { name: '全部清除' })
    expect(clearButton.tagName).toBe('BUTTON')
    expect(clearButton).toBeEnabled()
    fireEvent.click(clearButton)

    await waitFor(() => {
      expect(document.querySelectorAll('[data-sonner-toast]')).toHaveLength(0)
    })
    expect(
      screen.queryByRole('group', { name: '通知操作' })
    ).not.toBeInTheDocument()
  })

  it('工具条不统计非通知 toast（登录失败/保存成功）', async () => {
    render(
      <>
        <Toaster />
        <NotificationToastToolbar />
      </>
    )
    toast.success('保存成功')
    toast.error('登录失败：账号或密码错误')

    await screen.findByText('保存成功')
    await screen.findByText('登录失败：账号或密码错误')
    expect(
      screen.queryByRole('group', { name: '通知操作' })
    ).not.toBeInTheDocument()
  })
})
