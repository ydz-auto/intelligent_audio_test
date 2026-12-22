/**
 * api-edit-dialog-parts 纯展示子组件单测（从 api-edit-dialog.tsx 拆出）。
 */
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { AudioFormatDraft, KeyValueRow } from '../api-edit-dialog-model'
import {
  AudioFormatFields,
  JsonTextarea,
  KeyValueEditor,
  ParsePreviewPanel,
  ProtoFieldList,
  SampleJsonImport,
} from '../api-edit-dialog/parts'

const parseApiResponsePreviewMock = vi.hoisted(() => vi.fn())

vi.mock('@/infrastructure/api/test-execution-api', () => ({
  parseApiResponsePreview: parseApiResponsePreviewMock,
}))

describe('AudioFormatFields', () => {
  it('渲染四项音频格式控件与方向前缀 aria-label', () => {
    const value: AudioFormatDraft = {
      sampleRate: '16000',
      bitDepth: 's16',
      channels: '1',
      container: 'pcm',
    }
    render(
      <AudioFormatFields
        label='输入音频'
        hint='提示文案'
        value={value}
        onChange={vi.fn()}
      />
    )
    expect(screen.getByText('输入音频')).toBeInTheDocument()
    expect(screen.getByText('提示文案')).toBeInTheDocument()
    expect(screen.getByLabelText('输入音频 采样率')).toBeInTheDocument()
    expect(screen.getByLabelText('输入音频 位深')).toBeInTheDocument()
    expect(screen.getByLabelText('输入音频 通道数')).toBeInTheDocument()
    expect(screen.getByLabelText('输入音频 容器')).toBeInTheDocument()
  })
})

describe('KeyValueEditor', () => {
  const rows: KeyValueRow[] = [{ id: 'r1', key: 'Authorization', value: 'secret' }]

  it('新增行、编辑值、删除行都回传新数组', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    const { rerender } = render(
      <KeyValueEditor
        label='请求头'
        addLabel='添加请求头'
        emptyHint='暂无'
        rows={rows}
        secretKeys={['authorization']}
        onChange={onChange}
      />
    )
    // secret key 值输入框为密码控件
    const valueInput = screen.getByLabelText('请求头值')
    expect(valueInput).toHaveAttribute('type', 'password')

    await user.click(screen.getByRole('button', { name: '添加请求头' }))
    expect(onChange).toHaveBeenCalledTimes(1)
    const added = onChange.mock.calls[0][0] as KeyValueRow[]
    expect(added).toHaveLength(2)

    await user.type(valueInput, '2')
    expect(onChange).toHaveBeenCalledTimes(2)
    expect((onChange.mock.calls[1][0] as KeyValueRow[])[0].value).toBe('secret2')

    rerender(
      <KeyValueEditor
        label='请求头'
        addLabel='添加请求头'
        emptyHint='暂无'
        rows={rows}
        onChange={onChange}
      />
    )
    await user.click(screen.getByRole('button', { name: '删除请求头' }))
    expect(onChange).toHaveBeenLastCalledWith([])
  })

  it('空行显示提示，错误显示红字', () => {
    render(
      <KeyValueEditor
        label='参数'
        addLabel='添加参数'
        emptyHint='暂无参数'
        rows={[]}
        error='键名必填'
        onChange={vi.fn()}
      />
    )
    expect(screen.getByText('暂无参数')).toBeInTheDocument()
    expect(screen.getByText('键名必填')).toBeInTheDocument()
  })
})

describe('JsonTextarea', () => {
  it('输入回传文本，错误态显示错误而非说明', async () => {
    const onChange = vi.fn()
    const { rerender } = render(
      <JsonTextarea id='pacing' label='Pacing' hint='{}' value='' onChange={onChange} />
    )
    fireEvent.change(screen.getByLabelText('Pacing'), { target: { value: '{"a":1}' } })
    expect(onChange).toHaveBeenLastCalledWith('{"a":1}')
    expect(screen.getByText(/JSON 对象/)).toBeInTheDocument()

    rerender(
      <JsonTextarea id='pacing' label='Pacing' hint='{}' value='{' error='不是合法 JSON' onChange={onChange} />
    )
    expect(screen.getByText('不是合法 JSON')).toBeInTheDocument()
  })
})

describe('SampleJsonImport', () => {
  it('点击一键解析回传样例文本并显示成功提示', async () => {
    const user = userEvent.setup()
    const onApply = vi.fn(() => '已生成模板')
    render(<SampleJsonImport kind='request' onApply={onApply} />)
    const textarea = screen.getByLabelText('样例请求 JSON')
    fireEvent.change(textarea, { target: { value: '{"type":"x"}' } })
    await user.click(screen.getByRole('button', { name: '一键解析' }))
    expect(onApply).toHaveBeenCalledWith('{"type":"x"}')
    expect(screen.getByText('已生成模板')).toBeInTheDocument()
  })

  it('解析抛错时显示错误信息', async () => {
    const user = userEvent.setup()
    render(
      <SampleJsonImport
        kind='response'
        onApply={() => {
          throw new Error('解析失败')
        }}
      />
    )
    await user.click(screen.getByRole('button', { name: '一键解析' }))
    expect(screen.getByText('解析失败')).toBeInTheDocument()
  })
})

describe('ProtoFieldList', () => {
  it('渲染字段表；空字段显示无字段', () => {
    const { rerender } = render(
      <ProtoFieldList
        title='请求字段'
        fields={[
          { path: 'audio.data', type: 'string', repeated: false },
          { path: 'items', type: 'Item', repeated: true },
        ]}
      />
    )
    expect(screen.getByText('audio.data')).toBeInTheDocument()
    expect(screen.getByText('Item（repeated）')).toBeInTheDocument()

    rerender(<ProtoFieldList title='响应字段' fields={[]} />)
    expect(screen.getByText('无字段')).toBeInTheDocument()
  })
})

describe('ParsePreviewPanel', () => {
  it('空样例不发请求；合法样例请求并渲染提取结果', async () => {
    const user = userEvent.setup()
    parseApiResponsePreviewMock.mockReset()
    parseApiResponsePreviewMock.mockResolvedValue({
      extracted: { asr_result: '你好', flag: true },
      unresolved: ['missing.path'],
    })
    render(
      <ParsePreviewPanel
        protocol='http'
        draft={{
          resultParser: '{"asr":"$.asr_result"}',
          appendMode: '',
        } as never}
      />
    )
    await user.click(screen.getByRole('button', { name: '测试解析' }))
    expect(screen.getByText('请先贴一段样例响应')).toBeInTheDocument()
    expect(parseApiResponsePreviewMock).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText('样例响应'), { target: { value: '{"asr_result":"你好"}' } })
    await user.click(screen.getByRole('button', { name: '测试解析' }))
    expect(parseApiResponsePreviewMock).toHaveBeenCalledWith({
      sampleResponse: { asr_result: '你好' },
      resultParser: { asr: '$.asr_result' },
    })
    expect(await screen.findByText('你好')).toBeInTheDocument()
    expect(screen.getByText(/路径未命中：missing.path/)).toBeInTheDocument()
  })

  it('resultParser 非法 JSON 直接报错不请求', async () => {
    const user = userEvent.setup()
    parseApiResponsePreviewMock.mockReset()
    render(
      <ParsePreviewPanel
        protocol='http'
        draft={{ resultParser: '{bad', appendMode: '' } as never}
      />
    )
    fireEvent.change(screen.getByLabelText('样例响应'), { target: { value: '{}' } })
    await user.click(screen.getByRole('button', { name: '测试解析' }))
    expect(screen.getByText(/不是合法 JSON 对象/)).toBeInTheDocument()
    expect(parseApiResponsePreviewMock).not.toHaveBeenCalled()
  })
})
