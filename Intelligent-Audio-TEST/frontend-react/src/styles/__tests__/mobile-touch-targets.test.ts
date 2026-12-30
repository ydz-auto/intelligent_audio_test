/**
 * 移动端触控热区契约（WCAG 2.5.5 / ≥44×44）：
 * 全局样式只在 <768px 视口抬升可点击控件最小热区（桌面端不变），
 * 且覆盖按钮/链接/Tab/复选框/开关/滑块拇指等主要交互角色。
 */
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

const cssPath = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../index.css'
)
const css = readFileSync(cssPath, 'utf8')

const mobileBlockMatch = css.match(
  /@media screen and \(max-width: 767px\) \{([\s\S]*?)\n\}\n/
)
const mobileBlock = mobileBlockMatch?.[1] ?? ''

describe('移动端触控热区 ≥44×44', () => {
  it('仅在移动端媒体查询内抬升最小尺寸为 44px', () => {
    expect(mobileBlock).toContain('min-height: 44px;')
    expect(mobileBlock).toContain('min-width: 44px;')
  })

  it('覆盖按钮、链接、Tab、复选框、开关与滑块拇指', () => {
    for (const selector of [
      'button',
      'a[href]',
      "[role='tab']",
      "[role='checkbox']",
      "[role='switch']",
      "[role='slider']",
      "[data-slot='slider-thumb']",
      "[data-slot='checkbox']",
      "[data-slot='switch']",
    ]) {
      expect(mobileBlock).toContain(selector)
    }
  })

  it('复选框/开关/滑块拇指保留原视觉尺寸（伪元素绘制）', () => {
    expect(mobileBlock).toContain("[data-slot='checkbox']::before")
    expect(mobileBlock).toContain("[data-slot='switch']::before")
    expect(mobileBlock).toContain("[data-slot='slider-thumb']::after")
  })
})
