/**
 * 任务冻结快照弹窗 · 用例执行路由徽章口径（INT-2640 残留）。
 * 修复前本地 DEVICE_TYPE_LABELS 的 `|| dt` 兜底会把历史 `phone` 等原始英文值直接渲染；
 * 修复后走 domain/models/device 三值白名单，三值外统一「未知」。
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { TaskSnapshot } from '@/domain/models/task'

import { TaskSnapshotDialog } from '../task-snapshot-dialog'

function buildSnapshot(deviceTypes: (string | null)[]): TaskSnapshot {
  return {
    task: { name: '口径测试任务' },
    cases: deviceTypes.map((deviceType, index) => ({
      caseId: `case-${index}`,
      name: `用例${index}`,
      deviceType,
    })),
  }
}

describe('TaskSnapshotDialog 用例执行路由徽章', () => {
  it('三值分别显示 E2E / API / API(WS)', () => {
    render(
      <TaskSnapshotDialog
        open
        onOpenChange={vi.fn()}
        snapshot={buildSnapshot(['physical', 'http_api', 'websocket_api'])}
      />
    )
    expect(screen.getByText('E2E')).toBeInTheDocument()
    expect(screen.getByText('API')).toBeInTheDocument()
    expect(screen.getByText('API(WS)')).toBeInTheDocument()
  })

  it('三值之外的原始值（历史 phone）统一显示「未知」，不回显英文原值', () => {
    render(
      <TaskSnapshotDialog
        open
        onOpenChange={vi.fn()}
        snapshot={buildSnapshot(['phone', 'tablet'])}
      />
    )
    expect(screen.getAllByText('未知')).toHaveLength(2)
    expect(screen.queryByText('phone')).not.toBeInTheDocument()
    expect(screen.queryByText('tablet')).not.toBeInTheDocument()
  })

  it('空值不渲染徽章', () => {
    render(
      <TaskSnapshotDialog
        open
        onOpenChange={vi.fn()}
        snapshot={buildSnapshot([null])}
      />
    )
    expect(screen.queryByText('未知')).not.toBeInTheDocument()
  })
})
