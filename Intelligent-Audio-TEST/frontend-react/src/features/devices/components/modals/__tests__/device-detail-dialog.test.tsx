  /**
 * 设备详情弹窗「系统 / ROM 版本」行归一（INT-2649）：
 * 原始小写 harmony 不得外露，与设备管理列表同源展示「HarmonyOS」；
 * ROM 版本独立成行，不再拼在系统名后面。
 */
import { render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { TestDevice } from '@/domain/models/testDevice'

import { DeviceDetailDialog } from '../device-detail-dialog'

function makeTestDevice(overrides: Partial<TestDevice> = {}): TestDevice {
  return {
    id: 9,
    name: 'pura90小艺',
    model: 'Pura 90',
    description: null,
    type: 'physical',
    system: 'harmony',
    systemVersion: '1.0.0',
    apiLevel: null,
    appName: 'Default App',
    appVersion: '1.0.0',
    connectionType: 'usb',
    serialNumber: 'SN-0009',
    ip: null,
    remark: null,
    tags: null,
    customAttributes: null,
    priority: null,
    status: 'offline',
    lastOnlineAt: null,
    driverName: null,
    supportedAlgorithms: null,
    needsPromptAudio: false,
    maxAudioDuration: null,
    location: null,
    keywords: null,
    labId: null,
    labName: null,
    occupied: false,
    createdAt: null,
    updatedAt: null,
    ...overrides,
  }
}

function renderDialog(device: TestDevice) {
  render(
    <DeviceDetailDialog
      state={{ open: true, kind: 'test', device }}
      onOpenChange={vi.fn()}
      onEdit={vi.fn()}
      canUpdate={false}
    />
  )
  return screen.getByRole('dialog')
}

describe('DeviceDetailDialog 系统 / ROM 版本行（INT-2649）', () => {
  it('小写 harmony 归一为「HarmonyOS」，ROM 版本独立展示', () => {
    const dialog = renderDialog(makeTestDevice({ system: 'harmony', systemVersion: '1.0.0' }))
    expect(within(dialog).getByText('HarmonyOS')).toBeInTheDocument()
    expect(within(dialog).getByText('ROM 版本')).toBeInTheDocument()
    expect(within(dialog).queryByText(/harmony /)).not.toBeInTheDocument()
  })

  it('无版本号时只展示系统名，ROM 版本为空占位', () => {
    const dialog = renderDialog(makeTestDevice({ system: 'harmony', systemVersion: null }))
    expect(within(dialog).getByText('HarmonyOS')).toBeInTheDocument()
    expect(within(dialog).getByText('ROM 版本')).toBeInTheDocument()
  })

  it('标准值 HarmonyOS 与大小写别名展示一致', () => {
    const dialog = renderDialog(makeTestDevice({ system: 'HarmonyOS', systemVersion: '1.0.0' }))
    expect(within(dialog).getByText('HarmonyOS')).toBeInTheDocument()
    expect(within(dialog).getByText('ROM 版本')).toBeInTheDocument()
  })
})

describe('DeviceDetailDialog 设备域时间（INT-2655）', () => {
  it('无时区后缀的 +08 墙钟串原样展示，不再 +8', () => {
    // device_service 用 utc8now 落库，接口裸串已是东八区墙钟（真实库 pura90gpt 同值）
    const dialog = renderDialog(
      makeTestDevice({
        lastOnlineAt: '2026-11-02T20:04:00.881715',
        updatedAt: '2026-11-19T09:58:26.466976',
      })
    )
    expect(within(dialog).getByText('2026-11-02 20:04')).toBeInTheDocument()
    expect(within(dialog).getByText('2026-11-19 09:58')).toBeInTheDocument()
  })

  it('将来后端改发带 Z 的绝对时间串时仍按本地换算（口径不分裂）', () => {
    const dialog = renderDialog(makeTestDevice({ updatedAt: '2026-11-19T01:58:26Z' }))
    const local = new Date('2026-11-19T01:58:26Z')
    const pad = (value: number) => String(value).padStart(2, '0')
    const expected = `${local.getFullYear()}-${pad(local.getMonth() + 1)}-${pad(
      local.getDate()
    )} ${pad(local.getHours())}:${pad(local.getMinutes())}`
    expect(within(dialog).getByText(expected)).toBeInTheDocument()
  })
})
