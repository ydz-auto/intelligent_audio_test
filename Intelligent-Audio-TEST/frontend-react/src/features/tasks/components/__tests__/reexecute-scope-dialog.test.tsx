/**
 * 重新执行/重新评估范围弹窗回归测试。
 * 缺陷：提交成功后只 toast + 关弹窗，未失效 ['tasks'] 前缀 query，
 * 而日常列表 query 无轮询、全局 refetchOnWindowFocus=false，
 * 导致列表状态徽章停留在旧值，必须手动刷新页面才会变。
 * 本用例锁定「提交成功后失效任务列表 query」这一行为契约。
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ReexecuteScopeDialog } from '../reexecute-scope-dialog'

const retryTaskMock = vi.hoisted(() => vi.fn())
const reevaluateTaskMock = vi.hoisted(() => vi.fn())
const updateTaskMock = vi.hoisted(() => vi.fn())
const useTaskDetailMock = vi.hoisted(() => vi.fn())

vi.mock('@/application/tasks/use-task-detail', () => ({
  useTaskDetail: useTaskDetailMock,
}))

vi.mock('@/infrastructure/api/tasks-control-api', () => ({
  retryTask: retryTaskMock,
  reevaluateTask: reevaluateTaskMock,
}))

vi.mock('@/infrastructure/api/tasks-actions-api', () => ({
  updateTask: updateTaskMock,
}))

function renderDialog(actionType: 'retry' | 'reevaluate') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  const invalidateSpy = vi.spyOn(client, 'invalidateQueries')
  const onOpenChange = vi.fn()
  render(
    <QueryClientProvider client={client}>
      <ReexecuteScopeDialog
        open
        onOpenChange={onOpenChange}
        taskId={417}
        taskName='任务A'
        actionType={actionType}
      />
    </QueryClientProvider>
  )
  return { invalidateSpy, onOpenChange }
}

describe('ReexecuteScopeDialog', () => {
  beforeEach(() => {
    retryTaskMock.mockReset()
    reevaluateTaskMock.mockReset()
    updateTaskMock.mockReset()
    useTaskDetailMock.mockReset()
    updateTaskMock.mockResolvedValue(undefined)
    useTaskDetailMock.mockReturnValue({
      data: { cases: [], reviewCount: 0 },
      isLoading: false,
      isError: false,
    })
    retryTaskMock.mockResolvedValue({})
    reevaluateTaskMock.mockResolvedValue({ message: '已发起重新评估' })
  })

  it('重新执行成功后失效任务列表 query 并关闭弹窗', async () => {
    const { invalidateSpy, onOpenChange } = renderDialog('retry')

    await userEvent.click(screen.getByRole('button', { name: '确认' }))

    await waitFor(() => {
      expect(retryTaskMock).toHaveBeenCalledTimes(1)
    })
    // 默认范围应为「仅失败用例」，而不是全部用例
    expect(retryTaskMock.mock.calls[0][1].mode).toBe('failed_only')
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['tasks'] })
    await waitFor(() => {
      expect(onOpenChange).toHaveBeenCalledWith(false)
    })
  })

  it('重新执行前先保存逐目标执行方式，再发起重试', async () => {
    useTaskDetailMock.mockReturnValue({
      data: {
        cases: [
          {
            caseId: 'case-1',
            targets: [
              { targetType: 'device', deviceId: '13', apiId: null, targetName: '小艺' },
              { targetType: 'device', deviceId: '9', apiId: null, targetName: '拒识' },
            ],
          },
        ],
        targetModes: [],
        reviewCount: 0,
      },
      isLoading: false,
      isError: false,
    })
    renderDialog('retry')

    // 目标在「每行模式选择」与「执行示意」各出现一次
    expect(screen.getAllByText('小艺')).toHaveLength(2)
    expect(screen.getByText('执行示意')).toBeInTheDocument()

    await userEvent.click(screen.getAllByRole('radio', { name: '串行' })[0])
    // 切换后示意图实时重绘：串行链出现
    expect(screen.getByText('串行 · 依次执行')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '确认' }))

    await waitFor(() => {
      expect(updateTaskMock).toHaveBeenCalledWith(417, {
        targetModes: [
          { targetType: 'device', targetId: 13, mode: 'serial' },
          { targetType: 'device', targetId: 9, mode: 'parallel' },
        ],
      })
    })
    expect(retryTaskMock).toHaveBeenCalledTimes(1)
    // 必须先落执行方式再发起重试（引擎按 task.config.target_modes 派发）
    expect(updateTaskMock.mock.invocationCallOrder[0]).toBeLessThan(
      retryTaskMock.mock.invocationCallOrder[0]
    )
  })

  it('未修改执行方式时不发额外更新请求', async () => {
    renderDialog('retry')

    await userEvent.click(screen.getByRole('button', { name: '确认' }))

    await waitFor(() => {
      expect(retryTaskMock).toHaveBeenCalledTimes(1)
    })
    expect(updateTaskMock).not.toHaveBeenCalled()
  })

  it('重新评估成功后失效任务列表 query', async () => {
    const { invalidateSpy } = renderDialog('reevaluate')

    await userEvent.click(screen.getByRole('button', { name: '确认' }))

    await waitFor(() => {
      expect(reevaluateTaskMock).toHaveBeenCalledTimes(1)
    })
    // 默认范围应为「仅失败用例」，而不是全部用例
    expect(reevaluateTaskMock.mock.calls[0][1].mode).toBe('failed_only')
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['tasks'] })
  })

  it('重新评估展示任务结果类型（实时/非实时）并默认全选下发空数组', async () => {
    useTaskDetailMock.mockReturnValue({
      data: {
        cases: [
          {
            caseId: 'case-1',
            name: '用例1',
            status: 'completed',
            executionStatus: 'completed',
            evaluationStatus: 'completed',
            groupName: null,
            tags: [],
            evaluationDimensions: [],
            resultTypes: ['real-time', 'non-real-time'],
          },
        ],
        reviewCount: 0,
      },
      isLoading: false,
      isError: false,
    })
    renderDialog('reevaluate')

    expect(await screen.findByText('结果类型（默认全选）')).toBeInTheDocument()
    const realtime = screen.getByRole('checkbox', { name: '实时' })
    const nonRealtime = screen.getByRole('checkbox', { name: '非实时' })
    expect(realtime).toBeChecked()
    expect(nonRealtime).toBeChecked()

    await userEvent.click(screen.getByRole('button', { name: '确认' }))
    await waitFor(() => {
      expect(reevaluateTaskMock).toHaveBeenCalledTimes(1)
    })
    // 全选 = 不过滤，空数组下发
    expect(reevaluateTaskMock.mock.calls[0][1].resultTypes).toEqual([])
  })

  it('取消勾选结果类型后仅下发勾选子集，全部取消时禁用确认', async () => {
    useTaskDetailMock.mockReturnValue({
      data: {
        cases: [
          {
            caseId: 'case-1',
            name: '用例1',
            status: 'completed',
            executionStatus: 'completed',
            evaluationStatus: 'completed',
            groupName: null,
            tags: [],
            evaluationDimensions: [],
            resultTypes: ['real-time', 'non-real-time'],
          },
        ],
        reviewCount: 0,
      },
      isLoading: false,
      isError: false,
    })
    renderDialog('reevaluate')

    const realtime = await screen.findByRole('checkbox', { name: '实时' })
    const nonRealtime = screen.getByRole('checkbox', { name: '非实时' })

    await userEvent.click(realtime)
    expect(realtime).not.toBeChecked()
    expect(nonRealtime).toBeChecked()

    await userEvent.click(screen.getByRole('button', { name: '确认' }))
    await waitFor(() => {
      expect(reevaluateTaskMock).toHaveBeenCalledTimes(1)
    })
    expect(reevaluateTaskMock.mock.calls[0][1].resultTypes).toEqual(['non-real-time'])

    // 全部取消勾选：空数组语义为「不过滤」与界面意图相反，禁止提交
    reevaluateTaskMock.mockClear()
    await userEvent.click(nonRealtime)
    expect(screen.getByRole('button', { name: '确认' })).toBeDisabled()
    expect(reevaluateTaskMock).not.toHaveBeenCalled()
  })
})
