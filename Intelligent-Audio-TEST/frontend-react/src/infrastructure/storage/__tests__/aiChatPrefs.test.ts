/**
 * 会话存档：产物索引 + 消息字节预算（回归「关闭页面再打开产物卡消失」）。
 *
 * 根因：messages 只按条数裁剪，长报告一轮就能超过 1MB，localStorage 写入
 * 静默失败后刷新只剩服务端纯文本历史；产物是前端投影，toolCalls 不在服务端，
 * 因而必须单独落一份小索引。
 */
import { beforeEach, describe, expect, it } from 'vitest'

import type { ChatMessage } from '@/domain/models/aiChat'
import { AI_CHAT_STORAGE_KEYS } from '@/domain/models/aiChat'
import type { StudioExportArtifact } from '@/domain/models/report-studio'

import { MAX_STORED_MESSAGES_BYTES, aiChatPrefs } from '../aiChatPrefs'

function makeMessage(key: string, content: string): ChatMessage {
  return {
    key,
    from: 'assistant',
    versions: [{ id: `${key}-v1`, content }],
    status: 'complete',
  }
}

function makeArtifact(exportId: string): StudioExportArtifact {
  return {
    exportId,
    docId: 'doc-1',
    reportId: 420,
    version: 1,
    format: 'pptx',
    theme: 'default',
    status: 'done',
    progress: 100,
    error: null,
    downloadRef: `/api/v1/report-studio/exports/${exportId}/download`,
  }
}

beforeEach(() => {
  window.localStorage.clear()
})

describe('aiChatPrefs 产物索引', () => {
  it('按 session id 存取，其他会话读不到', () => {
    aiChatPrefs.saveArtifacts('s-1', [makeArtifact('e-1')])

    expect(aiChatPrefs.loadArtifacts('s-1')).toEqual([makeArtifact('e-1')])
    expect(aiChatPrefs.loadArtifacts('s-2')).toEqual([])
    expect(aiChatPrefs.loadArtifacts(null)).toEqual([])
  })

  it('同一会话重复保存按传入顺序保留（去重由 store 负责）', () => {
    aiChatPrefs.saveArtifacts('s-1', [makeArtifact('e-1')])
    aiChatPrefs.saveArtifacts('s-1', [
      makeArtifact('e-1'),
      makeArtifact('e-2'),
    ])

    expect(aiChatPrefs.loadArtifacts('s-1').map((item) => item.exportId)).toEqual([
      'e-1',
      'e-2',
    ])
  })
})

describe('aiChatPrefs 消息字节预算', () => {
  it('总量超预算时保留最新消息，不因整份写失败丢失产物卡', async () => {
    // 'x' 在 UTF-8 下 1 字节：两条各约 0.5MB，合计超过 1MB 预算
    const content = 'x'.repeat(MAX_STORED_MESSAGES_BYTES / 2)
    await aiChatPrefs.saveMessages([
      makeMessage('old', content),
      makeMessage('new', content),
    ])

    const loaded = await aiChatPrefs.loadMessages()
    expect(loaded).toHaveLength(1)
    expect(loaded?.[0]?.key).toBe('new')
  })

  it('未超预算时全部保留（消息与产物卡一起恢复）', async () => {
    const artifact = makeArtifact('e-1')
    await aiChatPrefs.saveMessages([
      {
        ...makeMessage('new', '短报告'),
        toolCalls: [
          {
            id: 'tc-1',
            tool: 'report_export',
            label: '导出报告',
            status: 'completed',
            exportArtifact: artifact,
          },
        ],
      },
    ])

    const loaded = await aiChatPrefs.loadMessages()
    expect(loaded?.[0]?.toolCalls?.[0]?.exportArtifact?.exportId).toBe('e-1')
  })
})

describe('aiChatPrefs 会话快照（多窗口互不覆盖）', () => {
  it('按会话 id 各存各的：两个窗口打开不同会话互不影响', async () => {
    await aiChatPrefs.saveConversation('s-1', [makeMessage('a1', '会话一')])
    await aiChatPrefs.saveConversation('s-2', [makeMessage('b1', '会话二')])

    expect(
      (await aiChatPrefs.loadConversation('s-1'))?.messages.map((m) => m.key)
    ).toEqual(['a1'])
    expect(
      (await aiChatPrefs.loadConversation('s-2'))?.messages.map((m) => m.key)
    ).toEqual(['b1'])
  })

  it('落盘即把在办状态收敛为 complete：刷新 / 另一窗口不会把在跑的回复判成失败', async () => {
    await aiChatPrefs.saveConversation('s-1', [
      { ...makeMessage('a1', '正在输出'), status: 'streaming', isReasoningStreaming: true },
      { ...makeMessage('a2', '等待中'), status: 'loading' },
    ])

    const loaded = (await aiChatPrefs.loadConversation('s-1'))?.messages ?? []
    expect(loaded.map((m) => m.status)).toEqual(['complete', 'complete'])
    expect(loaded[0]?.isReasoningStreaming).toBe(false)
  })

  it('同一会话连写按顺序落盘：最后一份快照胜出（写队列不乱序）', async () => {
    const first = aiChatPrefs.saveConversation('s-1', [makeMessage('a1', '一')])
    const second = aiChatPrefs.saveConversation('s-1', [makeMessage('a2', '二')])
    const [firstSavedAt, secondSavedAt] = await Promise.all([first, second])

    expect(firstSavedAt).toBeGreaterThan(0)
    expect(secondSavedAt).toBeGreaterThanOrEqual(firstSavedAt)
    const loaded = (await aiChatPrefs.loadConversation('s-1'))?.messages ?? []
    expect(loaded.map((m) => m.key)).toEqual(['a2'])
  })

  it('旧版全局消息键只回落到它所属的存档会话，不串到别的会话上', async () => {
    window.localStorage.setItem(
      AI_CHAT_STORAGE_KEYS.agentSession,
      JSON.stringify({ version: 1, data: { sessionId: 'legacy-session' } })
    )
    window.localStorage.setItem(
      AI_CHAT_STORAGE_KEYS.messages,
      JSON.stringify({ version: 1, data: [makeMessage('legacy', '旧版消息')] })
    )

    expect(
      (await aiChatPrefs.loadConversation('legacy-session'))?.messages.map(
        (m) => m.key
      )
    ).toEqual(['legacy'])
    expect(await aiChatPrefs.loadConversation('other-session')).toBeNull()
  })
})
