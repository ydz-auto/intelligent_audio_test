/**
 * 新增/编辑 API 弹窗的纯展示子组件（从 api-edit-dialog.tsx 拆出，行为不变）：
 * 音频格式四项、键值表编辑器、JSON 文本域、样例 JSON 导入、gRPC 字段预览、
 * 响应解析预览面板。仅依赖 props 与模型层纯函数，不接触弹窗主表单状态。
 */
import { Plus, X } from 'lucide-react'
import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Textarea } from '@/components/ui/textarea'
import type { ApiParsePreviewResult, ApiProtoField } from '@/domain/models/apiConfig'
import type { ApiProtocol } from '@/domain/models/apiProtocol'
import { parseApiResponsePreview } from '@/infrastructure/api/test-execution-api'

import {
  AUDIO_BIT_DEPTH_OPTIONS,
  AUDIO_CHANNEL_OPTIONS,
  AUDIO_CONTAINER_OPTIONS,
  AUDIO_SAMPLE_RATE_OPTIONS,
  newKeyValueRow,
  type AudioFormatDraft,
  type KeyValueRow,
  type ResponseParserDraft,
} from '../api-edit-dialog-model'

/** base-ui Select 不接受空串为「未设置」，统一用哨兵值映射草稿里的 '' */
export const UNSET = '__unset__'

export const SAMPLE_RATE_OPTIONS = [
  { value: UNSET, label: '未设置' },
  ...AUDIO_SAMPLE_RATE_OPTIONS.map((rate) => ({ value: String(rate), label: `${rate} Hz` })),
]
export const BIT_DEPTH_OPTIONS = [
  { value: UNSET, label: '未设置' },
  ...AUDIO_BIT_DEPTH_OPTIONS.map((depth) => ({ value: depth, label: depth })),
]
export const CHANNEL_OPTIONS = [
  { value: UNSET, label: '未设置' },
  ...AUDIO_CHANNEL_OPTIONS.map((channel) => ({
    value: String(channel),
    label: channel === 1 ? '1（单声道）' : '2（立体声）',
  })),
]
export const CONTAINER_OPTIONS = [
  { value: UNSET, label: '未设置' },
  ...AUDIO_CONTAINER_OPTIONS.map((container) => ({ value: container, label: container })),
]

/**
 * 一套音频格式四项（采样率 / 位深 / 通道数 / 容器）。
 * 输入侧与输出侧共用本组件，避免两份重复控件；aria-label 带上方向前缀便于定位。
 */
export function AudioFormatFields({
  label,
  hint,
  value,
  onChange,
}: {
  label: string
  hint: string
  value: AudioFormatDraft
  onChange: (patch: Partial<AudioFormatDraft>) => void
}) {
  const pick = (raw: string | null) => (raw && raw !== UNSET ? raw : '')
  return (
    <div className='space-y-2'>
      <div>
        <Label className='text-xs font-medium'>{label}</Label>
        <p className='text-muted-foreground text-xs'>{hint}</p>
      </div>
      <div className='grid grid-cols-2 gap-2'>
        <div className='space-y-1'>
          <Label className='text-xs'>采样率</Label>
          <Select
            value={value.sampleRate || UNSET}
            items={SAMPLE_RATE_OPTIONS}
            onValueChange={(raw) => onChange({ sampleRate: pick(raw) })}
          >
            <SelectTrigger className='w-full justify-between' aria-label={`${label} 采样率`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={UNSET}>未设置</SelectItem>
              {AUDIO_SAMPLE_RATE_OPTIONS.map((rate) => (
                <SelectItem key={rate} value={String(rate)}>
                  {rate} Hz
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className='space-y-1'>
          <Label className='text-xs'>位深</Label>
          <Select
            value={value.bitDepth || UNSET}
            items={BIT_DEPTH_OPTIONS}
            onValueChange={(raw) => onChange({ bitDepth: pick(raw) })}
          >
            <SelectTrigger className='w-full justify-between' aria-label={`${label} 位深`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={UNSET}>未设置</SelectItem>
              {AUDIO_BIT_DEPTH_OPTIONS.map((depth) => (
                <SelectItem key={depth} value={depth}>
                  {depth}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className='space-y-1'>
          <Label className='text-xs'>通道数</Label>
          <Select
            value={value.channels || UNSET}
            items={CHANNEL_OPTIONS}
            onValueChange={(raw) => onChange({ channels: pick(raw) })}
          >
            <SelectTrigger className='w-full justify-between' aria-label={`${label} 通道数`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={UNSET}>未设置</SelectItem>
              {AUDIO_CHANNEL_OPTIONS.map((channel) => (
                <SelectItem key={channel} value={String(channel)}>
                  {channel === 1 ? '1（单声道）' : '2（立体声）'}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className='space-y-1'>
          <Label className='text-xs'>容器</Label>
          <Select
            value={value.container || UNSET}
            items={CONTAINER_OPTIONS}
            onValueChange={(raw) => onChange({ container: pick(raw) })}
          >
            <SelectTrigger className='w-full justify-between' aria-label={`${label} 容器`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={UNSET}>未设置</SelectItem>
              {AUDIO_CONTAINER_OPTIONS.map((container) => (
                <SelectItem key={container} value={container}>
                  {container}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
    </div>
  )
}

/** 键值表编辑器（headers / ws_headers / metadata / params；空行忽略，键名必填且不重复） */
export function KeyValueEditor({
  label,
  addLabel,
  emptyHint,
  rows,
  error,
  secretKeys,
  onChange,
}: {
  label: string
  addLabel: string
  emptyHint: string
  rows: KeyValueRow[]
  error?: string
  /** 这些键名的值用密码控件输入（gRPC metadata 鉴权键；值本身仍明文存储，脱敏待 INT-1953） */
  secretKeys?: readonly string[]
  onChange: (rows: KeyValueRow[]) => void
}) {
  const patchRow = (id: string, patch: Partial<KeyValueRow>) =>
    onChange(rows.map((row) => (row.id === id ? { ...row, ...patch } : row)))
  const isSecret = (key: string) =>
    Boolean(secretKeys?.length) &&
    (secretKeys as readonly string[]).includes(key.trim().toLowerCase())
  return (
    <div className='space-y-1.5'>
      <div className='flex items-center justify-between'>
        <Label>{label}</Label>
        <Button
          type='button'
          variant='outline'
          size='sm'
          className='h-7 gap-1 text-xs'
          onClick={() => onChange([...rows, newKeyValueRow()])}
        >
          <Plus aria-hidden='true' className='size-3.5' />
          {addLabel}
        </Button>
      </div>
      {rows.length === 0 ? (
        <p className='text-muted-foreground border-border/60 rounded-lg border border-dashed p-3 text-center text-xs'>
          {emptyHint}
        </p>
      ) : (
        <div className='flex flex-col gap-1.5'>
          {rows.map((row) => (
            <div key={row.id} className='flex items-center gap-1.5'>
              <Input
                value={row.key}
                onChange={(e) => patchRow(row.id, { key: e.target.value })}
                placeholder='名称'
                aria-label={`${label}名称`}
                className='h-7 flex-1 text-xs'
                aria-invalid={Boolean(error) && !row.key.trim()}
              />
              <Input
                value={row.value}
                onChange={(e) => patchRow(row.id, { value: e.target.value })}
                placeholder='值'
                aria-label={`${label}值`}
                type={isSecret(row.key) ? 'password' : 'text'}
                autoComplete='off'
                className='h-7 flex-1 text-xs'
              />
              <Button
                type='button'
                variant='ghost'
                size='icon-sm'
                className='size-6 text-destructive'
                aria-label={`删除${label}`}
                onClick={() => onChange(rows.filter((item) => item.id !== row.id))}
              >
                <X aria-hidden='true' className='size-3.5' />
              </Button>
            </div>
          ))}
        </div>
      )}
      {error && <p className='text-destructive text-xs'>{error}</p>}
    </div>
  )
}

/** meta JSON 对象输入（session_config / pacing；保存前 JSON.parse + 必须对象） */
export function JsonTextarea({
  id,
  label,
  hint,
  value,
  error,
  onChange,
}: {
  id: string
  label: string
  hint: string
  value: string
  error?: string
  onChange: (text: string) => void
}) {
  return (
    <div className='space-y-1.5'>
      <Label htmlFor={id}>{label}</Label>
      <Textarea
        id={id}
        rows={4}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={hint}
        className='font-mono text-xs'
        aria-invalid={Boolean(error)}
      />
      {error ? (
        <p className='text-destructive text-xs'>{error}</p>
      ) : (
        <p className='text-muted-foreground text-xs'>JSON 对象，保存前校验格式；留空则不写入该键。</p>
      )}
    </div>
  )
}

/** 贴样例 JSON → 一键生成模板（纯前端推断，结果回填到输入框由用户复核） */
export function SampleJsonImport({
  kind,
  onApply,
}: {
  kind: 'request' | 'response'
  onApply: (text: string) => string
}) {
  const [text, setText] = useState('')
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const run = () => {
    setError(null)
    setMessage(null)
    try {
      setMessage(onApply(text) || '已生成，请核对后再保存')
    } catch (err) {
      setError(err instanceof Error ? err.message : '解析失败')
    }
  }

  return (
    <div className='border-border/60 space-y-1.5 rounded-lg border border-dashed p-2.5'>
      <p className='text-xs font-medium'>
        {kind === 'request'
          ? '粘贴样例请求 JSON → 一键生成请求模板'
          : '粘贴样例响应 JSON → 一键生成响应解析'}
      </p>
      <Textarea
        rows={4}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder={
          kind === 'request'
            ? '{\n  "type": "input_audio_buffer.append",\n  "audio": "<base64...>"\n}'
            : '{\n  "type": "response.audio_transcript.delta",\n  "transcript": "..."\n}'
        }
        className='font-mono text-xs'
        aria-label={kind === 'request' ? '样例请求 JSON' : '样例响应 JSON'}
      />
      <div className='flex flex-wrap items-center gap-2'>
        <Button type='button' size='sm' variant='outline' className='h-7 text-xs' onClick={run}>
          一键解析
        </Button>
        {message && <span className='text-muted-foreground text-xs'>{message}</span>}
        {error && <span className='text-destructive text-xs'>{error}</span>}
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ */
/* A3（INT-1791）：gRPC 消息字段预览 + 响应解析预览面板               */
/* ------------------------------------------------------------------ */

/** gRPC 请求 / 响应消息字段预览（符号表来自上传端点；无符号表时整块不渲染） */
export function ProtoFieldList({ title, fields }: { title: string; fields: ApiProtoField[] }) {
  return (
    <div className='space-y-1'>
      <Label className='text-xs'>{title}</Label>
      {fields.length === 0 ? (
        <p className='text-muted-foreground border-border/60 rounded-md border border-dashed p-2 text-center text-xs'>
          无字段
        </p>
      ) : (
        <div className='border-border/60 max-h-32 overflow-y-auto rounded-md border'>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className='h-7 text-xs'>字段</TableHead>
                <TableHead className='h-7 text-xs'>类型</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {fields.map((field) => (
                <TableRow key={field.path}>
                  <TableCell className='font-mono text-xs'>{field.path}</TableCell>
                  <TableCell className='text-xs'>
                    {field.type}
                    {field.repeated ? '（repeated）' : ''}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </div>
  )
}

/**
 * 各协议的样例文案（§二.4）：HTTP 贴整个响应体（含标准信封）、WS 贴单事件 payload、
 * SSE 贴单个事件的 data、gRPC 贴 `MessageToDict` 结果。后端 `parse-preview` 是协议无关的
 * 纯函数，「归一后的 dict」这一口径由各协议的执行适配器保证。
 */
export const PARSE_SAMPLE_HINTS: Record<
  ApiProtocol,
  { placeholder: string; hint: string }
> = {
  http: {
    placeholder:
      '{\n  "code": 0,\n  "data": { "asr_result": "你好", "is_sentence_end": true }\n}',
    hint: 'HTTP：贴完整响应体；标准信封 {"code":0,"data":{…}} 会先解包再按路径取值。',
  },
  websocket: {
    placeholder: '{\n  "asr_result": "你好",\n  "is_sentence_end": true\n}',
    hint: 'WebSocket：贴单个事件的 payload（归一后的事件体）。',
  },
  sse: {
    placeholder: '{\n  "asr_result": "你好",\n  "is_sentence_end": true\n}',
    hint: 'SSE：贴单个事件的 data（逐帧 JSON，非整段流）。',
  },
  grpc: {
    placeholder: '{\n  "asrResult": "你好",\n  "isSentenceEnd": true\n}',
    hint: 'gRPC：贴 MessageToDict 结果（字段名为 proto 原始名，repeated 为数组）。',
  },
}

/**
 * 响应解析预览面板（A3 §二.4；`POST /apis/parse-preview`，INT-1772 纯函数端点）。
 * 用**当前草稿**里的解析器 / 映射直接试算，不发保存；样例按协议给不同文案与错误提示。
 */
export function ParsePreviewPanel({
  protocol,
  draft,
}: {
  protocol: ApiProtocol
  draft: ResponseParserDraft
}) {
  const [sample, setSample] = useState('')
  const [result, setResult] = useState<ApiParsePreviewResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [running, setRunning] = useState(false)
  const sampleHint = PARSE_SAMPLE_HINTS[protocol]

  const handleRun = async () => {
    setError(null)
    setResult(null)
    if (!sample.trim()) {
      setError('请先贴一段样例响应')
      return
    }
    // result_parser 先按保存同口径校验（非法 JSON / 非对象 → 不请求）
    let parser: Record<string, unknown> | undefined
    if (draft.resultParser.trim()) {
      let parsed: unknown
      try {
        parsed = JSON.parse(draft.resultParser)
      } catch {
        setError('响应解析器（result_parser）不是合法 JSON 对象，先修正再测试')
        return
      }
      if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
        setError('响应解析器（result_parser）必须是 JSON 对象')
        return
      }
      parser = parsed as Record<string, unknown>
    }
    // 能解析成 JSON 就发结构化对象；厂商原始文本按字符串原样交给后端（不报错）
    let sampleResponse: unknown = sample
    try {
      sampleResponse = JSON.parse(sample)
    } catch {
      sampleResponse = sample
    }
    setRunning(true)
    try {
      setResult(
        await parseApiResponsePreview({
          sampleResponse,
          resultParser: parser,
        })
      )
    } catch (err) {
      setError(err instanceof Error && err.message ? err.message : '解析预览失败')
    } finally {
      setRunning(false)
    }
  }

  const extractedEntries = Object.entries(result?.extracted ?? {})

  return (
    <div className='border-border/60 space-y-2 rounded-lg border p-3'>
      <div className='flex flex-wrap items-start justify-between gap-2'>
        <div>
          <Label htmlFor='parse-preview-sample'>测试解析（样例响应预览）</Label>
          <p className='text-muted-foreground text-xs'>
            用当前填写的解析器 / 映射试算，不保存、不请求厂商接口。{sampleHint.hint}
          </p>
        </div>
        <Button
          type='button'
          variant='outline'
          size='sm'
          className='h-7 flex-none text-xs'
          disabled={running}
          onClick={handleRun}
        >
          {running ? '解析中…' : '测试解析'}
        </Button>
      </div>
      <Textarea
        id='parse-preview-sample'
        rows={5}
        value={sample}
        onChange={(e) => setSample(e.target.value)}
        placeholder={sampleHint.placeholder}
        className='font-mono text-xs'
        aria-label='样例响应'
      />
      {error && <p className='text-destructive text-xs'>{error}</p>}
      {result && (
        <div className='space-y-1.5'>
          {extractedEntries.length === 0 ? (
            <p className='text-muted-foreground text-xs'>
              没有字段被提取到（检查路径或样例结构）。
            </p>
          ) : (
            <div className='border-border/60 overflow-x-auto rounded-md border'>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className='h-7 text-xs'>解析字段</TableHead>
                    <TableHead className='h-7 text-xs'>提取值</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {extractedEntries.map(([key, value]) => (
                    <TableRow key={key}>
                      <TableCell className='font-mono text-xs'>{key}</TableCell>
                      <TableCell className='font-mono text-xs'>
                        {typeof value === 'string' ? value : JSON.stringify(value)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
          {result.unresolved.length > 0 && (
            <p className='text-xs text-amber-600 dark:text-amber-400'>
              路径未命中：{result.unresolved.join('、')}
            </p>
          )}
        </div>
      )}
    </div>
  )
}
