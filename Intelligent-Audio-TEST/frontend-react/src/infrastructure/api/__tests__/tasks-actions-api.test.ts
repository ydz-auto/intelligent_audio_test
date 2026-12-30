/**
 * 任务批量动作响应计数解包（评审 P3）：
 * updated_count / restored_count / purged_count → camelCase 计数；0 保留，缺失/非法为 null。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { API_BASE_URL, setSessionExpiredHandler } from '@/infrastructure/api/client'
import {
  batchPurgeTasks,
  batchRestoreTasks,
  batchTagTasks,
} from '@/infrastructure/api/tasks-actions-api'
import { authTokenStore } from '@/infrastructure/storage/auth-token'

const fetchMock = vi.fn()

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function queueResponses(...responses: Response[]): void {
  fetchMock.mockImplementation(() => {
    const next = responses.shift()
    if (!next) throw new Error('fetch 调用超出 mock 队列')
    return Promise.resolve(next)
  })
}

function lastCall(): [string, RequestInit] {
  return fetchMock.mock.calls[0] as [string, RequestInit]
}

describe('tasks-actions-api 批量动作计数解包', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock)
    fetchMock.mockReset()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    authTokenStore.clear()
    setSessionExpiredHandler(null)
  })

  it('batchTagTasks 解包 data.updated_count 为 updatedCount', async () => {
    queueResponses(
      jsonResponse({ success: true, data: { updated_count: 2 }, message: 'ok' })
    )
    const result = await batchTagTasks('add_tags', [11, 12], ['夜间'])
    expect(result).toEqual({ updatedCount: 2 })
    const [url, init] = lastCall()
    expect(url).toBe(`${API_BASE_URL}/tasks/batch-action`)
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body as string)).toEqual({
      action: 'add_tags',
      task_ids: [11, 12],
      tags: ['夜间'],
    })
  })

  it('batchTagTasks 的 updated_count=0 是有效值而非缺失', async () => {
    queueResponses(
      jsonResponse({ success: true, data: { updated_count: 0 }, message: 'ok' })
    )
    await expect(batchTagTasks('remove_tags', [11], ['夜间'])).resolves.toEqual({
      updatedCount: 0,
    })
  })

  it('batchTagTasks 响应缺计数或非法值 → updatedCount 为 null', async () => {
    queueResponses(
      jsonResponse({ success: true, data: null, message: 'ok' }),
      jsonResponse({ success: true, data: { updated_count: -1 }, message: 'ok' }),
      jsonResponse({ success: true, data: { updated_count: '3' }, message: 'ok' })
    )
    await expect(batchTagTasks('add_tags', [11], ['夜间'])).resolves.toEqual({
      updatedCount: null,
    })
    await expect(batchTagTasks('add_tags', [11], ['夜间'])).resolves.toEqual({
      updatedCount: null,
    })
    await expect(batchTagTasks('add_tags', [11], ['夜间'])).resolves.toEqual({
      updatedCount: null,
    })
  })

  it('batchRestoreTasks 解包 data.restored_count 并提交 ids', async () => {
    queueResponses(
      jsonResponse({ success: true, data: { restored_count: 1 }, message: 'ok' })
    )
    const result = await batchRestoreTasks([11, 12])
    expect(result).toEqual({ restoredCount: 1 })
    const [url, init] = lastCall()
    expect(url).toBe(`${API_BASE_URL}/tasks/restore`)
    expect(JSON.parse(init.body as string)).toEqual({ ids: [11, 12] })
  })

  it('batchPurgeTasks 解包 data.purged_count 并保留 0', async () => {
    queueResponses(
      jsonResponse({ success: true, data: { purged_count: 0 }, message: 'ok' })
    )
    await expect(batchPurgeTasks([11, 12])).resolves.toEqual({ purgedCount: 0 })
    const [url, init] = lastCall()
    expect(url).toBe(`${API_BASE_URL}/tasks/purge`)
    expect(JSON.parse(init.body as string)).toEqual({ ids: [11, 12] })
  })
})
