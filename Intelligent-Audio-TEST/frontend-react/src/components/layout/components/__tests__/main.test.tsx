/**
 * Main 布局容器回归（E2E-KNOWN-001 + SkipToMain）：
 * 认证页整页唯一主地标 Main 渲染 <main id="content">，供跳过链接 #content 定位。
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { Main } from '../main'

describe('Main 主地标', () => {
  it('渲染唯一 main 地标并带 #content 跳转目标', () => {
    render(<Main>页面内容</Main>)
    const main = screen.getByRole('main')
    expect(main).toHaveAttribute('id', 'content')
    expect(main).toHaveTextContent('页面内容')
  })
})
