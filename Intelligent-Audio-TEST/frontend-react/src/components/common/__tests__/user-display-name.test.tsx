/**
 * UserDisplayName 统一用户展示入口回归：
 * - 空 id 显示「—」；
 * - 解析到姓名显示姓名；
 * - 解析失败（不存在/无权限）统一显示「未知用户」，不暴露内部「用户#N」。
 */
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useUserDisplayName } from '@/application/users/use-user-display-name'

import { UNKNOWN_USER_LABEL, UserDisplayName } from '../user-display-name'

vi.mock('@/application/users/use-user-display-name', () => ({
  useUserDisplayName: vi.fn(),
}))

const mockedHook = vi.mocked(useUserDisplayName)

describe('UserDisplayName', () => {
  beforeEach(() => {
    mockedHook.mockReset()
  })

  it('无 userId 时显示「—」', () => {
    mockedHook.mockReturnValue(null)
    render(<UserDisplayName userId={null} />)
    expect(screen.getByText('—')).toBeInTheDocument()
  })

  it('解析到姓名时显示姓名', () => {
    mockedHook.mockReturnValue('张三')
    render(<UserDisplayName userId={7} />)
    expect(screen.getByText('张三')).toBeInTheDocument()
  })

  it('解析失败时显示「未知用户」，不拼接内部用户编号', () => {
    mockedHook.mockReturnValue(null)
    render(<UserDisplayName userId={14} />)
    expect(screen.getByText(UNKNOWN_USER_LABEL)).toBeInTheDocument()
    expect(screen.queryByText(/用户 ?#14/)).toBeNull()
  })
})
