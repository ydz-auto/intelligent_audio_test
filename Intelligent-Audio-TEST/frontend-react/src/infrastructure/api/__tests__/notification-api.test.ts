/**
 * 通知名称解析防 404 SEVERE 单测（INT-1227 缺陷回归）：
 * - 名称解析以「最近列表快照」判存在性：快照命中用真实名；未命中（环境串扰引用
 *   不存在的任务/报告）降级「任务 #id / 报告 #id」且不发 GET /{resource}/{id}——
 *   杜绝浏览器网络 404 SEVERE 控制台报错。
 * - 列表拉取失败同样降级、不发详情请求；同名重复解析走缓存不再重复拉列表。
 * - 降级文案不写缓存（INT-1227 返修）：快照 TTL 过后新建任务/报告补进快照，
 *   再次解析能返回真实名，而非被永久缓存为「任务 #id / 报告 #id」。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { AppNotification } from '@/domain/models/notification'

const fetchTaskListMock = vi.hoisted(() => vi.fn())
const fetchReportListMock = vi.hoisted(() => vi.fn())

vi.mock('@/infrastructure/api/tasks-list-api', () => ({
  fetchTaskList: fetchTaskListMock,
}))
vi.mock('@/infrastructure/api/reports-api', () => ({
  fetchReportList: fetchReportListMock,
}))

async function importApi() {
  return await import('@/infrastructure/api/notificationApi')
}

beforeEach(() => {
  // 重置模块级快照/缓存状态（vi.resetModules + 动态导入，每次全新模块实例）
  vi.resetModules()
  fetchTaskListMock.mockReset()
  fetchReportListMock.mockReset()
})

afterEach(() => {
  vi.useRealTimers()
})

function makeTaskItem(overrides: Partial<AppNotification> = {}): AppNotification {
  return {
    id: 'task:419:x',
    tab: 'notice',
    kind: 'task',
    title: '任务 #419',
    content: '进度 50%',
    createdAt: '2026-10-22T00:00:00Z',
    read: false,
    taskId: '419',
    ...overrides,
  }
}

describe('resolveTaskName（INT-1227 防 404）', () => {
  it('快照命中的真实任务解析为列表 name，不发 GET /tasks/{id}', async () => {
    fetchTaskListMock.mockResolvedValue({
      items: [{ id: 419, name: '真实任务A' }],
      total: 1,
    })
    const { resolveTaskName } = await importApi()
    await expect(resolveTaskName('419')).resolves.toBe('真实任务A')
    expect(fetchTaskListMock).toHaveBeenCalledTimes(1)
  })

  it('快照未命中（环境串扰的 1/2/4/5/6）降级「任务 #id」，不发详情请求', async () => {
    fetchTaskListMock.mockResolvedValue({
      items: [{ id: 419, name: '真实任务A' }],
      total: 1,
    })
    const { resolveTaskName } = await importApi()
    await expect(resolveTaskName('1')).resolves.toBe('任务 #1')
    await expect(resolveTaskName('2')).resolves.toBe('任务 #2')
    // 列表快照只拉一次，详情请求零次（无 /tasks/1、/tasks/2 404）
    expect(fetchTaskListMock).toHaveBeenCalledTimes(1)
  })

  it('列表拉取失败时降级「任务 #id」且不发详情请求', async () => {
    fetchTaskListMock.mockRejectedValue(new Error('网络错误'))
    const { resolveTaskName } = await importApi()
    await expect(resolveTaskName('419')).resolves.toBe('任务 #419')
  })

  it('同名重复解析走缓存，不再重复拉列表', async () => {
    fetchTaskListMock.mockResolvedValue({
      items: [{ id: 419, name: '真实任务A' }],
      total: 1,
    })
    const { resolveTaskName } = await importApi()
    await resolveTaskName('419')
    await resolveTaskName('419')
    expect(fetchTaskListMock).toHaveBeenCalledTimes(1)
  })

  it('快照 miss 降级不写缓存：TTL 过后新建任务补进快照，再次解析返回真实名', async () => {
    vi.useFakeTimers()
    try {
      fetchTaskListMock
        .mockResolvedValueOnce({
          items: [{ id: 419, name: '真实任务A' }],
          total: 1,
        })
        .mockResolvedValueOnce({
          items: [
            { id: 419, name: '真实任务A' },
            { id: 500, name: '新建任务N' },
          ],
          total: 2,
        })
      const { resolveTaskName } = await importApi()
      // 首轮快照无 500：降级「任务 #500」，且不写入缓存
      await expect(resolveTaskName('500')).resolves.toBe('任务 #500')
      // 快照 TTL 过后重拉列表，此时已含 500 → 解析出真实名（未被降级文案永久缓存）
      await vi.advanceTimersByTimeAsync(60_001)
      await expect(resolveTaskName('500')).resolves.toBe('新建任务N')
      expect(fetchTaskListMock).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('isTaskOwnedByUser（任务日志通知归属）', () => {
  it('创建人/更新人命中时返回 true，其他用户返回 false', async () => {
    fetchTaskListMock.mockResolvedValue({
      items: [
        { id: 419, name: '真实任务A', createdByUserId: 7, updatedByUserId: 8 },
      ],
      total: 1,
    })
    const { isTaskOwnedByUser } = await importApi()
    await expect(isTaskOwnedByUser('419', '7')).resolves.toBe(true)
    await expect(isTaskOwnedByUser('419', '8')).resolves.toBe(true)
    await expect(isTaskOwnedByUser('419', '9')).resolves.toBe(false)
  })

  it('快照未命中时强制刷新一次（覆盖会话内新建任务）', async () => {
    fetchTaskListMock
      .mockResolvedValueOnce({ items: [{ id: 1, name: '旧任务' }], total: 1 })
      .mockResolvedValueOnce({
        items: [{ id: 500, name: '新建任务N', createdByUserId: 7, updatedByUserId: null }],
        total: 1,
      })
    const { isTaskOwnedByUser } = await importApi()
    await expect(isTaskOwnedByUser('500', '7')).resolves.toBe(true)
    expect(fetchTaskListMock).toHaveBeenCalledTimes(2)
  })

  it('用户 id 缺失/非法时直接返回 false，不发列表请求', async () => {
    const { isTaskOwnedByUser } = await importApi()
    await expect(isTaskOwnedByUser('419', '')).resolves.toBe(false)
    await expect(isTaskOwnedByUser('419', undefined)).resolves.toBe(false)
    expect(fetchTaskListMock).not.toHaveBeenCalled()
  })
})

describe('resolveNotificationNames（任务日志写明任务/用例）', () => {
  it('ERROR/WARNING 通知正文前缀任务名与用例 id，重复解析不叠加', async () => {
    fetchTaskListMock.mockResolvedValue({
      items: [{ id: 419, name: '某任务A', createdByUserId: 7, updatedByUserId: null }],
      total: 1,
    })
    const { resolveNotificationNames } = await importApi()
    const item = makeTaskItem({
      id: 'log:1',
      kind: 'error',
      title: '[WARNING] Evaluation',
      content: 'body_template 占位符无值未注入',
      testCaseId: 'case-1',
    })
    const resolved = await resolveNotificationNames(item, { task: true })
    expect(resolved.content).toBe(
      '任务：某任务A · 用例：case-1 — body_template 占位符无值未注入'
    )
    expect(resolved.taskName).toBe('某任务A')
    expect(resolved.rawContent).toBe('body_template 占位符无值未注入')
    const again = await resolveNotificationNames(resolved, { task: true })
    expect(again.content).toBe(resolved.content)
    expect(again.rawContent).toBe('body_template 占位符无值未注入')
  })
})

describe('resolveReportName（INT-1227 同款防 404）', () => {
  it('快照命中的真实报告解析为列表 name，不发 GET /reports/{id}', async () => {
    fetchReportListMock.mockResolvedValue({
      items: [{ id: 57, name: '真实报告R', task_name: 'T' }],
      total: 1,
      page: 1,
      per_page: 100,
      pages: 1,
    })
    const { resolveReportName } = await importApi()
    await expect(resolveReportName('57')).resolves.toBe('真实报告R')
    expect(fetchReportListMock).toHaveBeenCalledTimes(1)
  })

  it('快照未命中降级「报告 #id」，不发详情请求', async () => {
    fetchReportListMock.mockResolvedValue({
      items: [{ id: 57, name: '真实报告R', task_name: 'T' }],
      total: 1,
      page: 1,
      per_page: 100,
      pages: 1,
    })
    const { resolveReportName } = await importApi()
    await expect(resolveReportName('3')).resolves.toBe('报告 #3')
  })

  it('报告快照 miss 降级不写缓存：TTL 过后新建报告补进快照，再次解析返回真实名', async () => {
    vi.useFakeTimers()
    try {
      fetchReportListMock
        .mockResolvedValueOnce({
          items: [{ id: 57, name: '真实报告R', task_name: 'T' }],
          total: 1,
          page: 1,
          per_page: 100,
          pages: 1,
        })
        .mockResolvedValueOnce({
          items: [
            { id: 57, name: '真实报告R', task_name: 'T' },
            { id: 58, name: '新建报告S', task_name: 'T2' },
          ],
          total: 2,
          page: 1,
          per_page: 100,
          pages: 1,
        })
      const { resolveReportName } = await importApi()
      await expect(resolveReportName('58')).resolves.toBe('报告 #58')
      await vi.advanceTimersByTimeAsync(60_001)
      await expect(resolveReportName('58')).resolves.toBe('新建报告S')
      expect(fetchReportListMock).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('resolveNotificationNames 集成', () => {
  it('真实任务事件 → 标题更新为任务名', async () => {
    fetchTaskListMock.mockResolvedValue({
      items: [{ id: 419, name: '真实任务A' }],
      total: 1,
    })
    const { resolveNotificationNames } = await importApi()
    const resolved = await resolveNotificationNames(makeTaskItem())
    expect(resolved.title).toBe('真实任务A')
  })

  it('串扰事件引用不存在任务 → 保持降级标题「任务 #id」', async () => {
    fetchTaskListMock.mockResolvedValue({
      items: [{ id: 419, name: '真实任务A' }],
      total: 1,
    })
    const { resolveNotificationNames } = await importApi()
    const resolved = await resolveNotificationNames(
      makeTaskItem({ id: 'task:1:x', taskId: '1', title: '任务 #1' })
    )
    expect(resolved.title).toBe('任务 #1')
  })

  it('INT-1289：无 task:read（options.task=false）不发 /tasks 快照，保留降级标题', async () => {
    const { resolveNotificationNames } = await importApi()
    const resolved = await resolveNotificationNames(makeTaskItem(), { task: false })
    expect(resolved.title).toBe('任务 #419')
    expect(fetchTaskListMock).not.toHaveBeenCalled()
  })

  it('INT-1289：无 report:read（options.report=false）不发 /reports 快照，保留降级标题', async () => {
    const { resolveNotificationNames } = await importApi()
    const item: AppNotification = {
      id: 'report:57:x',
      tab: 'notice',
      kind: 'report',
      title: '报告 #57',
      content: '报告已生成',
      createdAt: '2026-10-22T00:00:00Z',
      read: false,
      reportId: '57',
    }
    const resolved = await resolveNotificationNames(item, { report: false })
    expect(resolved.title).toBe('报告 #57')
    expect(fetchReportListMock).not.toHaveBeenCalled()
  })

  it('INT-1289：task/report 门控互不影响——task=false 仍可解析报告名', async () => {
    fetchReportListMock.mockResolvedValue({
      items: [{ id: 57, name: '真实报告R', task_name: 'T' }],
      total: 1,
      page: 1,
      per_page: 100,
      pages: 1,
    })
    const { resolveNotificationNames } = await importApi()
    const item: AppNotification = {
      id: 'report:57:x',
      tab: 'notice',
      kind: 'report',
      title: '报告 #57',
      content: '报告已生成',
      createdAt: '2026-10-22T00:00:00Z',
      read: false,
      reportId: '57',
    }
    const resolved = await resolveNotificationNames(item, { task: false })
    expect(resolved.title).toBe('真实报告R')
    expect(fetchReportListMock).toHaveBeenCalledTimes(1)
  })
})
