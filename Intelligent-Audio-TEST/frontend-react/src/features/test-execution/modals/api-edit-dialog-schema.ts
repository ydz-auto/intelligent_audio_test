/**
 * 新增/编辑 API 弹窗的表单 Schema、选项常量与纯函数初值计算（从主文件拆出，行为不变）。
 */
import { z } from 'zod'

import type { ApiConfig } from '@/domain/models/apiConfig'
import {
  API_PROTOCOLS,
  DEFAULT_API_PROTOCOL,
  DEFAULT_API_STREAMING,
  apiProtocolOptions,
  isApiProtocol,
} from '@/domain/models/apiProtocol'

import { GRPC_METHOD_KINDS, HTTP_METHOD_OPTIONS } from './api-edit-dialog-model'
import { UNSET } from './api-edit-dialog-parts'

export { UNSET }

export const MAX_PROCESS_MESSAGE = '请输入 1~128 的整数'

export const apiFormSchema = z.object({
  name: z.string().min(1, '请输入必填项'),
  vendor: z.string().optional(),
  version: z.string().optional(),
  algorithmType: z.string().min(1, '请输入必填项'),
  // INT-1939：留空（valueAsNumber → NaN）/ 越界都要落到中文内联提示，不靠浏览器原生气泡
  maxProcess: z
    .number({ message: MAX_PROCESS_MESSAGE })
    .int(MAX_PROCESS_MESSAGE)
    .min(1, MAX_PROCESS_MESSAGE)
    .max(128, MAX_PROCESS_MESSAGE),
  description: z.string().optional(),
  // INT-1800：协议 + 流式开关两个独立维度（不再有 device_type 三选）
  protocol: z.enum(API_PROTOCOLS, { message: '请选择协议' }),
  streaming: z.boolean(),
})

export type ApiForm = z.infer<typeof apiFormSchema>

export type ApiTab = 'basic' | 'request' | 'response' | 'param'

export const API_TABS: ReadonlyArray<{ value: ApiTab; label: string }> = [
  { value: 'basic', label: '基础' },
  { value: 'request', label: '请求模板' },
  { value: 'response', label: '响应解析' },
  { value: 'param', label: '参数配置' },
]

// base-ui Select 关闭态用 items 显示 label（否则直接回显 value；INT-1633 同口径）
export const UNSET_OPTION = { value: UNSET, label: '未设置' }
/** 协议下拉（INT-1800）：4 值全列，sse / grpc 置灰并提示「协议实现未上线」 */
export const PROTOCOL_OPTIONS = apiProtocolOptions()
export const METHOD_OPTIONS = [
  UNSET_OPTION,
  ...HTTP_METHOD_OPTIONS.map((method) => ({ value: method, label: method })),
]
/** gRPC method_kind（`grpc_client.find_method` 只认这三值；与 descriptor 不一致执行期报错） */
export const GRPC_METHOD_KIND_OPTIONS = [
  UNSET_OPTION,
  ...GRPC_METHOD_KINDS.map((kind) => ({
    value: kind,
    label:
      kind === 'unary'
        ? 'unary（一元）'
        : kind === 'server_stream'
          ? 'server_stream（服务端流）'
          : 'bidi（双向流）',
  })),
]
export const BODY_TEMPLATE_MODE_OPTIONS = [
  { value: 'json', label: '结构化 JSON' },
  { value: 'raw', label: '原始字符串模板' },
] as const
// INT-1778 append_mode 三态（'' = 不写该键，沿用后端缺省）
export const APPEND_MODE_OPTIONS = [
  { value: UNSET, label: '未设置（按缺省：流式取最后一条）' },
  { value: 'true', label: '是（逐句结束追加拼接）' },
  { value: 'false', label: '否（保留最后一条分片）' },
] as const

/** 端点编辑行（INT-1223：复用 device-mutate-drawer 端点编辑器形态；端点四整数校验项齐全——INT-1362 补优先级/音频时长） */
export interface EndpointFormRow {
  key: string
  endpoint: string
  name: string
  priority: string
  maxProcess: string
  maxTimeout: string
  maxAudioDuration: string
  /** INT-1437 密钥池：textarea 草稿（瞬态，保存时 adapter 拆行转 api_keys） */
  apiKeysText: string
  /** 密钥池摘要（编辑回显「已配置 N 个密钥 / 尾号…」，完整密钥不回显） */
  apiKeysSummary: { count: number; tails: string[] } | null
}

export const ENDPOINT_EMPTY: EndpointFormRow = {
  key: '',
  endpoint: '',
  name: '',
  priority: '1',
  maxProcess: '1',
  maxTimeout: '30',
  maxAudioDuration: '60',
  apiKeysText: '',
  apiKeysSummary: null,
}

export function endpointKey(): string {
  return Math.random().toString(36).slice(2, 9)
}

/**
 * 表单初值 = 每次打开的重置值（INT-1777 复测 P2-1）。
 * `useForm({ values })` 只在深比较变化时重置，而编辑对象跨开合是同一个引用：
 * 取消（或关闭）后重开必须复位，否则上次取消的输入会残留、并在重开直接保存时被写库。
 */
export function computeFormValues(
  api: ApiConfig | undefined,
  algorithmList: ReadonlyArray<{ id: string; name: string }>,
  globalAlgorithmId: string
): ApiForm {
  return {
    name: api?.name ?? '',
    vendor: api?.vendor ?? '',
    version: typeof api?.meta?.version === 'string' ? api.meta.version : '',
    // 关联算法的存储值是**算法类型码**（apis.algorithm_type，缺省取全局算法；INT-1778 修：
    // 原实现回填/提交的是显示名，导致 api 的 algorithm_type 落成「小艺语音大模型」，
    // 按类型码取参数的输出字段 / 映射页签恒空）
    algorithmType:
      api?.algorithmType ??
      algorithmList.find((a) => a.id === globalAlgorithmId)?.id ??
      '',
    maxProcess: api?.defaultMaxProcess ?? 5,
    description: api?.description ?? '',
    // INT-1800：协议 / 流式性按读侧两列回填；缺失（旧后端未升级）时按新建缺省 http / 非流式，
    // 并保持两维自洽（协议缺省必与其可用组合一致）
    protocol: isApiProtocol(api?.protocol) ? api.protocol : DEFAULT_API_PROTOCOL,
    streaming: api?.streaming ?? DEFAULT_API_STREAMING,
  }
}

