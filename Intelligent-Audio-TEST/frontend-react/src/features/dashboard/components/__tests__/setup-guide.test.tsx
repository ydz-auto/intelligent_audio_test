/**
 * 开始使用引导卡：统计未就绪（加载中/限流/失败）时信号值显示占位 `--`，
 * 不得显示「0 台在线 / 0 条 / 0 份」等误导数字；详情就绪后展示真实值。
 */
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { SetupGuide } from '@/features/dashboard/components/setup-guide'

vi.mock('@tanstack/react-router', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>()
  return {
    ...actual,
    Link: (props: { children?: ReactNode }) => <a href='#'>{props.children}</a>,
  }
})
vi.mock('@/application/hooks/use-permissions', () => ({
  usePermissions: () => ({
    user: null,
    roleCode: 'admin',
    hasPermission: () => true,
    hasAnyPermission: () => true,
    hasRole: () => true,
  }),
}))

const DETAILS = {
  testCases: { total: 4, groups: 2 },
  tasks: { total: 3, completed: 3, running: 0, failed: 0 },
  devices: { online: 2, offline: 0, total: 2 },
  audioFiles: { total: 5, dry: 5, noise: 0, prompt: 0 },
  playbackDevices: 0,
  apis: { online: 1, offline: 0, total: 1 },
  reports: 6,
  dimensions: { total: 1, withEndpoints: 0, endpoints: 0 },
  updatedAt: null,
}

describe('SetupGuide 统计占位', () => {
  it('统计未就绪时不显示 0 值，三个信号以 -- 占位', () => {
    render(
      <SetupGuide
        steps={[]}
        completedCount={0}
        expanded
        onToggle={() => undefined}
      />
    )

    expect(screen.queryByText('0 台在线')).not.toBeInTheDocument()
    expect(screen.queryByText('0 条')).not.toBeInTheDocument()
    expect(screen.queryByText('0 份')).not.toBeInTheDocument()
    expect(screen.getAllByText('--')).toHaveLength(3)
  })

  it('统计就绪后展示真实信号值', () => {
    render(
      <SetupGuide
        steps={[]}
        completedCount={0}
        expanded
        details={DETAILS}
        onToggle={() => undefined}
      />
    )

    expect(screen.getByText('2 台在线')).toBeInTheDocument()
    expect(screen.getByText('4 条')).toBeInTheDocument()
    expect(screen.getByText('6 份')).toBeInTheDocument()
  })
})
