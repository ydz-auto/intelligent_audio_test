/**
 * Sheet 关闭按钮中文可访问名称回归（E2E-KNOWN-003）。
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from '@/components/ui/sheet'

describe('Sheet 关闭按钮', () => {
  it('关闭按钮使用中文 sr-only 文案，无英文 Close', () => {
    render(
      <Sheet open>
        <SheetContent>
          <SheetTitle>标题</SheetTitle>
          <SheetDescription>说明</SheetDescription>
        </SheetContent>
      </Sheet>
    )
    expect(screen.getByRole('button', { name: '关闭' })).toBeInTheDocument()
    expect(screen.queryByText('Close')).toBeNull()
  })
})
