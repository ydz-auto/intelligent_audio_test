/**
 * 权限矩阵组件测试（INT-489，INT-347 §4.4.1）：模块分组/权限行 Toggle/
 * 通配禁用/全选清空。
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { PermissionMatrix } from '../components/permission-matrix'

function StatefulMatrix(props: { initial?: string[] }) {
  const [value, setValue] = useState(props.initial ?? [])
  return (
    <PermissionMatrix value={value} onChange={setValue} permissionModules={TEST_MODULES} />
  )
}

const TEST_MODULES = [
  {
    id: 'log',
    name: '日志',
    permissions: [
      { code: 'log:read', name: '查看日志/统计/归档', module: '日志' },
      { code: 'log:manage', name: '标记/刷新/清空/归档日志', module: '日志' },
    ],
  },
  {
    id: 'wildcard',
    name: '超级通配',
    permissions: [
      { code: '*', name: '超级权限（通配所有操作）', module: '超级通配' },
    ],
  },
]

describe('PermissionMatrix', () => {
  it('模块默认收起：仅显示模块头与计数，点击模块头后展开权限行', async () => {
    const user = userEvent.setup()
    render(
      <PermissionMatrix
        value={['log:read']}
        onChange={() => {}}
        permissionModules={TEST_MODULES}
      />
    )
    expect(screen.getByText('日志')).toBeInTheDocument()
    expect(screen.getByText('已选 1/2')).toBeInTheDocument()
    expect(screen.queryByText('查看日志/统计/归档')).not.toBeInTheDocument()

    const trigger = screen.getByRole('button', { name: /日志/ })
    expect(trigger).not.toHaveAttribute('data-panel-open')
    await user.click(trigger)

    expect(screen.getByText('查看日志/统计/归档')).toBeInTheDocument()
    expect(trigger).toHaveAttribute('data-panel-open', '')
    expect(trigger).toHaveClass('group/module')
  })

  it('点击权限行 Toggle 触发 onChange 增删权限码', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(
      <PermissionMatrix
        value={['log:read']}
        onChange={onChange}
        permissionModules={TEST_MODULES}
      />
    )
    await user.click(screen.getByRole('button', { name: /日志/ }))
    await user.click(
      screen.getByRole('checkbox', { name: '标记/刷新/清空/归档日志' })
    )
    expect(onChange).toHaveBeenCalledWith(['log:read', 'log:manage'])
  })

  it('通配 * 行禁用且不可切换（WILDCARD_FORBIDDEN）', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(
      <PermissionMatrix
        value={[]}
        onChange={onChange}
        permissionModules={TEST_MODULES}
      />
    )
    await user.click(screen.getByRole('button', { name: /超级通配/ }))
    const wildcardInput = document.getElementById('perm-*')
    expect(wildcardInput).toBeDisabled()
  })

  it('disabled 态仍可展开查看，但 Toggle 不触发', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(
      <PermissionMatrix
        value={['log:read']}
        onChange={onChange}
        disabled
        permissionModules={TEST_MODULES}
      />
    )
    await user.click(screen.getByRole('button', { name: /日志/ }))
    await user.click(
      screen.getByRole('checkbox', { name: '查看日志/统计/归档' })
    )
    expect(onChange).not.toHaveBeenCalled()
    expect(screen.getByText('日志')).toBeInTheDocument()
  })

  it('全选按钮整模块选中', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(
      <PermissionMatrix
        value={[]}
        onChange={onChange}
        permissionModules={TEST_MODULES}
      />
    )
    await user.click(screen.getAllByRole('button', { name: /全选/ })[0])
    expect(onChange).toHaveBeenCalledWith(['log:read', 'log:manage'])
  })

  it('目录缺省时使用 PERMISSION_CATALOG 全量（22 模块）', () => {
    render(<PermissionMatrix value={[]} onChange={() => {}} />)
    expect(screen.getByText('任务')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /全选/ }).length).toBeGreaterThan(20)
  })

  it('点击全选后展开模块内复选框全部勾选且计数同步更新', async () => {
    const user = userEvent.setup()
    render(<StatefulMatrix />)

    expect(screen.getByText('已选 0/2')).toBeInTheDocument()
    await user.click(screen.getAllByRole('button', { name: /全选/ })[0])
    await user.click(screen.getByRole('button', { name: /日志/ }))

    expect(screen.getByText('已选 2/2')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '查看日志/统计/归档' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '标记/刷新/清空/归档日志' })).toBeChecked()
  })

  it('点击清空后模块内复选框全部取消且计数归零', async () => {
    const user = userEvent.setup()
    render(<StatefulMatrix initial={['log:read', 'log:manage']} />)

    expect(screen.getByText('已选 2/2')).toBeInTheDocument()
    await user.click(screen.getAllByRole('button', { name: /清空/ })[0])
    await user.click(screen.getByRole('button', { name: /日志/ }))

    expect(screen.getByText('已选 0/2')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: '查看日志/统计/归档' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: '标记/刷新/清空/归档日志' })).not.toBeChecked()
  })
})
