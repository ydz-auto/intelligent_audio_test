/**
 * 输入区分区接入约束文案回归：黄区环境只允许配置黄区 AI，
 * 文案与供应商管理页同源（AGENT_PROVIDERS_COPY.zoneNotice）。
 */
import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { AGENT_PROVIDERS_COPY } from '@/features/agent-providers/constants'

import { AiChatInput } from '../ai-chat-input'

describe('AiChatInput 黄区接入约束提示', () => {
  it('渲染「只能配置黄区 AI、禁止蓝区绿区」提示，且与供应商管理页同一文案', () => {
    render(
      <AiChatInput
        config={{}}
        onSubmit={vi.fn()}
        onValueChange={vi.fn()}
        value=''
      />
    )

    const notice = screen.getByText(AGENT_PROVIDERS_COPY.zoneNotice)
    expect(notice).toBeInTheDocument()
    expect(notice.textContent).toContain('禁止配置蓝区、绿区')
    // 窄容器（浮窗紧凑形态）截断时仍可悬停看全文
    expect(screen.getByTitle(AGENT_PROVIDERS_COPY.zoneNotice)).toContainElement(
      notice
    )
  })
})
