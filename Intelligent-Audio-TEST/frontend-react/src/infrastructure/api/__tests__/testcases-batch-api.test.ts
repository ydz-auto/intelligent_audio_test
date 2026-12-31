/**
 * 用例批量操作响应计数解包：
 * POST /testcases/batch 的 delete/restore/move_to_group 结构化计数（deleted_count /
 * restored_count / moved_count / skipped_count）与 POST /testcases/purge 的 purged_count；
 * 仅接受非负整数，0 保留，缺失/非法/旧响应 data=null 归一为 null。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { API_BASE_URL, setSessionExpiredHandler } from '@/infrastructure/api/client'
import {
  batchTestcaseAction,
  purgeTestcases,
} from '@/infrastructure/api/testcases-batch-api'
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

describe('testcases-batch-api 结构化计数解包', () => {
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

  it('delete 解包 data.deleted_count / skipped_count，其余计数为 null', async () => {
    queueResponses(
      jsonResponse({
        success: true,
        data: { deleted_count: 2, skipped_count: 1 },
        message: '已成功批量删除 3 个用例',
      })
    )
    const result = await batchTestcaseAction('delete', ['tc-1', 'tc-2', 'tc-3'])
    expect(result).toEqual({
      taskId: null,
      updatedCount: null,
      failedCount: null,
      deletedCount: 2,
      restoredCount: null,
      movedCount: null,
      skippedCount: 1,
      refreshedTestCaseIds: [],
    })
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe(`${API_BASE_URL}/testcases/batch`)
    expect(JSON.parse(init.body as string)).toEqual({
      action: 'delete',
      ids: ['tc-1', 'tc-2', 'tc-3'],
    })
  })

  it('restore 解包 data.restored_count / skipped_count 并保留 0', async () => {
    queueResponses(
      jsonResponse({
        success: true,
        data: { restored_count: 0, skipped_count: 2 },
        message: '已成功恢复 0 个用例',
      })
    )
    const result = await batchTestcaseAction('restore', ['tc-1', 'tc-2'])
    expect(result.restoredCount).toBe(0)
    expect(result.skippedCount).toBe(2)
    expect(result.deletedCount).toBeNull()
  })

  it('move_to_group 解包 data.moved_count / skipped_count', async () => {
    queueResponses(
      jsonResponse({
        success: true,
        data: { moved_count: 1, skipped_count: 1 },
        message: '已成功将 2 个用例移动至目标分组',
      })
    )
    const result = await batchTestcaseAction('move_to_group', ['tc-1', 'tc-2'], {
      targetGroupId: 'g-1',
    })
    expect(result.movedCount).toBe(1)
    expect(result.skippedCount).toBe(1)
  })

  it('旧响应 data=null（copy/update_*/tags）→ 所有计数为 null，不再默认 0', async () => {
    queueResponses(
      jsonResponse({ success: true, data: null, message: '已成功更新 3 个用例' })
    )
    const result = await batchTestcaseAction('update_spl', ['tc-1'])
    expect(result).toEqual({
      taskId: null,
      updatedCount: null,
      failedCount: null,
      deletedCount: null,
      restoredCount: null,
      movedCount: null,
      skippedCount: null,
      refreshedTestCaseIds: [],
    })
  })

  it('计数为负数/字符串/小数/布尔 → 归一为 null', async () => {
    queueResponses(
      jsonResponse({
        success: true,
        data: {
          deleted_count: -1,
          skipped_count: '2',
          restored_count: 1.5,
          moved_count: true,
        },
        message: 'ok',
      })
    )
    const result = await batchTestcaseAction('delete', ['tc-1'])
    expect(result.deletedCount).toBeNull()
    expect(result.skippedCount).toBeNull()
    expect(result.restoredCount).toBeNull()
    expect(result.movedCount).toBeNull()
  })

  it('purgeTestcases 解包 data.purged_count 并保留 0', async () => {
    queueResponses(
      jsonResponse({ success: true, data: { purged_count: 2 }, message: 'ok' }),
      jsonResponse({ success: true, data: { purged_count: 0 }, message: 'ok' }),
      jsonResponse({ success: true, data: null, message: 'ok' })
    )
    await expect(purgeTestcases(['tc-1', 'tc-2'])).resolves.toEqual({
      purgedCount: 2,
    })
    await expect(purgeTestcases(['tc-1'])).resolves.toEqual({ purgedCount: 0 })
    await expect(purgeTestcases(['tc-1'])).resolves.toEqual({ purgedCount: null })
  })
})
