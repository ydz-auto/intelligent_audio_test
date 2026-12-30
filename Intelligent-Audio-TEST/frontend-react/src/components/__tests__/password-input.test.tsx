/**
 * PasswordInput 中文无障碍文案回归：
 * 密码显隐按钮的 aria-label 随状态切换为「显示密码」/「隐藏密码」，不再使用英文。
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { PasswordInput } from '../password-input'

describe('PasswordInput 显隐按钮', () => {
  it('使用中文可访问名称并随显隐状态切换', () => {
    render(<PasswordInput aria-label='密码' />)
    const toggle = screen.getByRole('button', { name: '显示密码' })
    fireEvent.click(toggle)
    expect(screen.getByRole('button', { name: '隐藏密码' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Toggle password/i })).toBeNull()
  })
})
