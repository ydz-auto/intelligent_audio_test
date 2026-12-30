/**
 * Sidebar 基元无障碍回归（E2E-KNOWN-001/002）：
 * - 侧栏切换按钮的可见文本 / aria-label / title 全中文「切换侧边栏」；
 * - SidebarInset 不再渲染 <main>，避免与页面 Main 形成嵌套/重复主地标。
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  SidebarInset,
  SidebarProvider,
  SidebarRail,
  SidebarTrigger,
} from '@/components/ui/sidebar'

function renderSidebar() {
  return render(
    <SidebarProvider>
      <SidebarTrigger />
      <SidebarRail />
      <SidebarInset data-testid='sidebar-inset' />
    </SidebarProvider>
  )
}

describe('Sidebar 无障碍语义', () => {
  it('切换按钮使用中文可访问名称与提示，无英文 Toggle Sidebar', () => {
    renderSidebar()
    const buttons = screen.getAllByRole('button', { name: '切换侧边栏' })
    expect(buttons.length).toBeGreaterThanOrEqual(2)
    expect(screen.getByTitle('切换侧边栏')).toHaveAttribute(
      'aria-label',
      '切换侧边栏'
    )
    expect(screen.queryByText(/Toggle Sidebar/)).toBeNull()
  })

  it('SidebarInset 渲染为普通容器而非 main 地标', () => {
    const { container } = renderSidebar()
    const inset = container.querySelector('[data-slot="sidebar-inset"]')
    expect(inset).not.toBeNull()
    expect(inset?.tagName).toBe('DIV')
    expect(container.querySelector('main')).toBeNull()
  })
})
