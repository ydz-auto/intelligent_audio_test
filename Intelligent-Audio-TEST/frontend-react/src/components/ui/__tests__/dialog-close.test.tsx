/**
 * Dialog 关闭按钮中文可访问名称回归（E2E-KNOWN-003）。
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogTitle,
} from '@/components/ui/dialog'

describe('Dialog 关闭按钮', () => {
  it('关闭按钮与页脚关闭钮使用中文文案，无英文 Close', () => {
    render(
      <Dialog open>
        <DialogContent>
          <DialogTitle>标题</DialogTitle>
          <DialogDescription>说明</DialogDescription>
          <DialogFooter showCloseButton />
        </DialogContent>
      </Dialog>
    )
    expect(screen.getAllByRole('button', { name: '关闭' })).toHaveLength(2)
    expect(screen.queryByText('Close')).toBeNull()
  })
})
