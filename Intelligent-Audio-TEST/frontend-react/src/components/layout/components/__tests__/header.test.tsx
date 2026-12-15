/**
 * 顶栏基座布局契约：header 自身承载垂直居中。
 *
 * 背景：AppHeader 把高度改成 `h-auto min-h-[...]`（窄屏右区换行用），旧实现把
 * 居中写在内容行的 `h-full` 上——高度为 auto 时 `h-full` 退化成内容高度，内容行
 * 贴到顶栏最上沿，36px 的「灵犀Agent」胶囊上下边界被窗口/顶栏边缘吃掉。
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { Header } from '@/components/layout/components/header'
import { SidebarProvider } from '@/components/ui/sidebar'

/** Header 内含 SidebarTrigger，需 SidebarProvider 上下文 */
function renderHeader(className: string) {
  return render(
    <SidebarProvider>
      <Header className={className}>
        <span>内容行</span>
      </Header>
    </SidebarProvider>
  )
}

describe('Header 垂直居中契约', () => {
  it('header 自身 flex + items-center，高度为 auto 时内容仍居中', () => {
    renderHeader('h-auto min-h-12')

    const header = screen.getByRole('banner')
    expect(header.className).toContain('flex')
    expect(header.className).toContain('items-center')
  })

  it('内容行不再依赖 h-full 撑高（auto 高度下会退化为贴顶）', () => {
    renderHeader('h-auto min-h-12')

    const contentRow = screen.getByText('内容行').parentElement
    expect(contentRow?.className).toContain('w-full')
    expect(contentRow?.className).not.toContain('h-full')
  })
})
