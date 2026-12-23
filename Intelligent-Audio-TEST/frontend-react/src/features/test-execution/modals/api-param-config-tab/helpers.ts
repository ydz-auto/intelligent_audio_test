/**
 * API 编辑弹窗「参数配置」页签的纯模型/辅助（从 api-param-config-tab.tsx 拆出，行为不变）：
 * 下拉选项、可编辑行类型、行归一/签名、提交草稿构造与错误文案。
 */
import type { AlgorithmApiMapping, AlgorithmApiParam } from '@/domain/models/apiConfig'
import {
  PARAM_DIRECTION_LABEL,
  PARAM_DIRECTIONS,
  PARAM_TRANSFORM_TYPE_LABEL,
  PARAM_TRANSFORM_TYPES,
  PARAM_TYPE_LABEL,
  PARAM_TYPES,
  isParamProfileMappingSource,
  type ParamDirection,
  type ParamProfileMappingDraft,
  type ParamProfileMappingSource,
  type ParamProfileParamDraft,
  type ParamTransformType,
} from '@/domain/models/paramProfile'
import { ApiError } from '@/infrastructure/api/api-error'

/** base-ui Select 不接受空串，未绑定用哨兵值 */
export const UNBOUND = '__unbound__'
/** 输入映射的目标字段未选时的哨兵值 */
export const UNSET = '__unset__'

export const PARAM_TYPE_OPTIONS = PARAM_TYPES.map((value) => ({
  value,
  label: PARAM_TYPE_LABEL[value],
}))

/**
 * 参数类型下拉选项：枚举值 + 存量里枚举外的当前值（如 number）。
 * 不补这一项，界面会在保存时把该值收敛成 text（INT-2281）。
 */
export function paramTypeOptionsOf(value: string) {
  if (!value || PARAM_TYPE_OPTIONS.some((item) => item.value === value)) {
    return PARAM_TYPE_OPTIONS
  }
  return [...PARAM_TYPE_OPTIONS, { value, label: `${value}（当前值）` }]
}

export const TRANSFORM_TYPE_OPTIONS = PARAM_TRANSFORM_TYPES.map((value) => ({
  value,
  label: PARAM_TRANSFORM_TYPE_LABEL[value],
}))

export const MAPPING_DIRECTION_OPTIONS = PARAM_DIRECTIONS.map((value) => ({
  value,
  label: PARAM_DIRECTION_LABEL[value],
}))

export interface EditableParamRow {
  key: number
  paramCode: string
  paramName: string
  /** 读侧原值；可能是枚举外的存量类型（如 number），保存时原样回写（INT-2281） */
  paramType: string
  required: boolean
  defaultValue: string
  helpText: string
  hidden: boolean
  /** 界面无编辑控件，保存时按读到的原值透传（INT-2281：整份同步会清空未提交列） */
  label: string | null
  validationRules: string | null
  uiOrder: string
  fieldPath: string
  /** 解析层来源（算法级 / 策略 / 本 API 覆盖），用于表格徽章 */
  resolvedFrom?: 'algorithm' | 'profile' | 'api'
  /** 已存在的本 API 覆盖行：整份同步必须原样回传，否则会被软删 */
  override: boolean
  /** 读侧签名：未改动的非覆盖行不回传，避免把算法级/策略行固化成覆盖 */
  originSignature: string
}

export interface EditableMappingRow {
  key: number
  source: ParamProfileMappingSource
  sourceDirection: ParamDirection
  sourceParam: string
  targetParam: string
  dimensionId: string
  transformType: ParamTransformType
  /** 已存在的本 API 覆盖行：整份同步必须原样回传 */
  override: boolean
  /** 读侧签名：未改动的非覆盖行不回传 */
  originSignature: string
}

export interface EditableInputMappingRow {
  key: number
  source: ParamProfileMappingSource
  sourceDirection: ParamDirection
  sourceParam: string
  targetParam: string
  transformType: ParamTransformType
  /** 已存在的本 API 覆盖行：整份同步必须原样回传 */
  override: boolean
  /** 读侧签名：未改动的非覆盖行不回传 */
  originSignature: string
}

/**
 * 提交口径：
 * - `snapshot`：整份快照（另存为策略 / 新建 API 草稿）；
 * - `overrides`：只回写本 API 覆盖行（算法级 / 策略层未改动的行不回传，
 *   否则整份同步会把它们固化成实例覆盖）。
 */
export type DraftMode = 'snapshot' | 'overrides'

/** API 参数三层来源徽章（与设备参数弹窗同口径） */
export const API_LAYER_BADGE: Record<
  'algorithm' | 'profile' | 'api',
  { label: string; variant: 'default' | 'secondary' | 'outline' }
> = {
  algorithm: { label: '算法级', variant: 'secondary' },
  profile: { label: '策略', variant: 'outline' },
  api: { label: '本 API', variant: 'default' },
}

export function layerOfParam(row: EditableParamRow): keyof typeof API_LAYER_BADGE {
  if (row.resolvedFrom === 'profile') return 'profile'
  if (row.resolvedFrom === 'api') return 'api'
  return 'algorithm'
}

/** Domain 的 resolvedFrom 还含 device（设备作用域），API 页签只保留三层来源 */
export function apiLayerOf(
  value: AlgorithmApiParam['resolvedFrom']
): EditableParamRow['resolvedFrom'] {
  if (value === 'api' || value === 'profile' || value === 'algorithm') return value
  return undefined
}

/** 读侧映射来源：未知 / 空值收敛为 api（写侧后端缺省值同口径） */
export function mappingSourceOf(mapping: AlgorithmApiMapping): ParamProfileMappingSource {
  return isParamProfileMappingSource(mapping.source) ? mapping.source : 'api'
}

/** 读侧源方向：空值按 output 处理（写侧后端缺省值同口径） */
export function mappingDirectionOf(mapping: AlgorithmApiMapping): ParamDirection {
  return mapping.sourceDirection === 'input' ? 'input' : 'output'
}

/**
 * 字段行归一：比较脏 / 透传共用一份口径，避免两处漂移。
 *
 * 可编辑列的归一必须与 `paramRowOf` 的展示值一致（文本列 `?? ''`、类型 `|| 'text'`）：
 * 服务端 `default_value / help_text` 为 null 时行内回显是空串，直接用 null 比空串会
 * 判成「打开即脏」，底部「保存」被永久拦下（INT-2281 返工二）。
 */
export function paramSignatureOf(param: {
  paramCode: string
  paramType: string
  required: boolean
  defaultValue: string | null
  helpText: string | null
  hidden: boolean
  label: string | null
  validationRules?: string | null
  uiOrder: number | string
}) {
  return [
    param.paramCode,
    param.paramType || 'text',
    Number(param.uiOrder) || 0,
    param.required,
    param.defaultValue ?? '',
    param.helpText ?? '',
    param.hidden,
    param.label,
    param.validationRules ?? null,
  ]
}

export function paramRowOf(param: AlgorithmApiParam, key: number): EditableParamRow {
  // 旧读侧未下发 resolvedFrom 时按覆盖行处理（整份回传，保持改造前行为）
  const override = param.resolvedFrom == null || param.resolvedFrom === 'api'
  return {
    key,
    paramCode: param.paramCode,
    paramName: param.paramName ?? '',
    paramType: param.paramType || 'text',
    required: param.required,
    defaultValue: param.defaultValue ?? '',
    helpText: param.helpText ?? '',
    hidden: param.hidden,
    label: param.label,
    validationRules: param.validationRules ?? null,
    uiOrder: String(param.uiOrder ?? 0),
    fieldPath: param.fieldPath ?? '',
    resolvedFrom: apiLayerOf(param.resolvedFrom),
    override,
    originSignature: JSON.stringify(paramSignatureOf(param)),
  }
}

/** 映射行签名（与保存载荷同口径，用于判断用户是否改过） */
export function mappingRowSignatureOf(row: {
  source: string
  sourceDirection: string
  sourceParam: string
  targetParam: string
  dimensionId?: string | null
  transformType: string
}): string {
  return JSON.stringify([
    row.source,
    row.sourceDirection,
    row.sourceParam,
    row.targetParam,
    row.dimensionId ?? null,
    row.transformType,
  ])
}

export function mappingRowOf(
  mapping: AlgorithmApiMapping,
  key: number,
  apiId: number | null
): EditableMappingRow {
  const row: EditableMappingRow = {
    key,
    source: mappingSourceOf(mapping),
    sourceDirection: mappingDirectionOf(mapping),
    sourceParam: mapping.sourceParam,
    targetParam: mapping.targetParam,
    dimensionId: mapping.dimensionId == null ? '' : String(mapping.dimensionId),
    transformType: PARAM_TRANSFORM_TYPES.includes(mapping.transformType as ParamTransformType)
      ? (mapping.transformType as ParamTransformType)
      : 'none',
    override: mapping.apiId != null && mapping.apiId === apiId,
    originSignature: '',
  }
  return { ...row, originSignature: mappingRowSignatureOf(row) }
}

export function inputMappingRowOf(
  mapping: AlgorithmApiMapping,
  key: number,
  apiId: number | null
): EditableInputMappingRow {
  const row: EditableInputMappingRow = {
    key,
    source: mappingSourceOf(mapping),
    sourceDirection: mappingDirectionOf(mapping),
    sourceParam: mapping.sourceParam,
    targetParam: mapping.targetParam,
    transformType: PARAM_TRANSFORM_TYPES.includes(mapping.transformType as ParamTransformType)
      ? (mapping.transformType as ParamTransformType)
      : 'none',
    override: mapping.apiId != null && mapping.apiId === apiId,
    originSignature: '',
  }
  return { ...row, originSignature: mappingRowSignatureOf(row) }
}

/** 页面不展示的映射行：原值透传（否则整份同步会把它们软删） */
export function passthroughMappingDraftOf(mapping: AlgorithmApiMapping): ParamProfileMappingDraft {
  return {
    source: mappingSourceOf(mapping),
    sourceDirection: mappingDirectionOf(mapping),
    sourceParam: mapping.sourceParam,
    targetParam: mapping.targetParam,
    dimensionId: mapping.dimensionId,
    transformType: PARAM_TRANSFORM_TYPES.includes(mapping.transformType as ParamTransformType)
      ? (mapping.transformType as ParamTransformType)
      : 'none',
  }
}

export function draftInputMappingsOf(
  rows: EditableInputMappingRow[],
  mode: DraftMode
): ParamProfileMappingDraft[] {
  return rows
    .filter(
      (row) =>
        mode === 'snapshot' ||
        row.override ||
        row.originSignature !== mappingRowSignatureOf(row)
    )
    .filter((row) => row.sourceParam.trim() && row.targetParam.trim())
    .map((row) => ({
      source: row.source,
      sourceDirection: row.sourceDirection,
      sourceParam: row.sourceParam.trim(),
      targetParam: row.targetParam.trim(),
      dimensionId: null,
      transformType: row.transformType,
    }))
}

/** 服务端字段行按参数代码索引（整份保存时取未展示字段的原值） */
export function originMapOf(params: AlgorithmApiParam[]): Map<string, AlgorithmApiParam> {
  return new Map(params.map((param) => [param.paramCode, param]))
}

/**
 * 文本列（默认值 / 帮助提示）：用户没改时按读侧原样回写（保留 null 与空串的差异），
 * 改过之后空串按 null 提交。不用常量兜底（INT-2281）。
 */
export function textFieldOf(value: string, origin: string | null | undefined): string | null {
  if (value === (origin ?? '')) return origin ?? null
  return value.trim() === '' ? null : value
}

/**
 * 输出字段行 → 提交草稿。
 *
 * `required / defaultValue / helpText / hidden` 表格可见可改，按行内值提交
 * （INT-2281 回显口径）；`label / validationRules` 没有编辑控件，按读侧原值透传——
 * `PUT /algorithm/api-scope/{id}/overrides` 是整份保存，缺省即被清空（INT-2270）。
 */
export function draftParamsOf(
  rows: EditableParamRow[],
  originals: Map<string, AlgorithmApiParam>,
  mode: DraftMode
): ParamProfileParamDraft[] {
  return rows
    .filter((row) => row.paramCode.trim())
    // 覆盖行必须整份回传；非覆盖行只在用户改过时回传
    .filter(
      (row) => mode === 'snapshot' || row.override || row.originSignature !== JSON.stringify(paramSignatureOf(row))
    )
    .map((row) => {
      const paramCode = row.paramCode.trim()
      const origin = originals.get(paramCode)
      return {
        paramCode,
        paramName: row.paramName.trim() || null,
        paramType: row.paramType || 'text',
        direction: 'output',
        required: row.required,
        defaultValue: textFieldOf(row.defaultValue, origin?.defaultValue),
        helpText: textFieldOf(row.helpText, origin?.helpText),
        uiOrder: Number(row.uiOrder) || 0,
        hidden: row.hidden,
        fieldPath: row.fieldPath.trim() || null,
        // 无编辑控件的列按读侧原值透传（INT-2281）
        label: origin?.label ?? null,
        validationRules: origin?.validationRules ?? null,
      }
    })
}

/**
 * 输入字段（本页签只作输入映射的目标候选，不展示编辑控件）→ 提交草稿。
 *
 * 覆盖行按 (param_code, direction) 整份同步：不提交 input 行 = 保存时把它们软删。
 */
export function draftInputParamsOf(
  params: AlgorithmApiParam[],
  mode: DraftMode
): ParamProfileParamDraft[] {
  return params
    .filter((param) => param.paramCode.trim())
    // 输入行在本页签不可编辑：覆盖口径只回传本 API 覆盖行（旧读侧无层标识按覆盖处理）
    .filter(
      (param) =>
        mode === 'snapshot' ||
        param.resolvedFrom == null ||
        param.resolvedFrom === 'api'
    )
    .map((param) => ({
      paramCode: param.paramCode.trim(),
      paramName: param.paramName,
      paramType: param.paramType || 'text',
      direction: 'input',
      required: param.required,
      defaultValue: param.defaultValue,
      helpText: param.helpText,
      uiOrder: Number(param.uiOrder) || 0,
      hidden: param.hidden,
      fieldPath: param.fieldPath,
      label: param.label ?? null,
      validationRules: param.validationRules ?? null,
    }))
}

export function draftMappingsOf(
  rows: EditableMappingRow[],
  mode: DraftMode
): ParamProfileMappingDraft[] {
  return rows
    // 覆盖行必须整份回传；非覆盖行只在用户改过时回传
    .filter(
      (row) =>
        mode === 'snapshot' ||
        row.override ||
        row.originSignature !== mappingRowSignatureOf(row)
    )
    .filter((row) => row.sourceParam.trim() && row.targetParam.trim())
    .map((row) => ({
      source: row.source,
      sourceDirection: row.sourceDirection,
      sourceParam: row.sourceParam.trim(),
      targetParam: row.targetParam.trim(),
      dimensionId: row.dimensionId.trim() === '' ? null : Number(row.dimensionId),
      transformType: row.transformType,
    }))
}

/** 后端 message 优先（ApiError.userMessage 已按服务端文案收敛） */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.userMessage
  return error instanceof Error && error.message ? error.message : '操作失败，请重试'
}

