/**
 * api-param-config-tab/helpers 纯函数单测。
 */
import { describe, expect, it } from 'vitest'

import { ApiError } from '@/infrastructure/api/api-error'

import {
  apiLayerOf,
  draftInputMappingsOf,
  draftInputParamsOf,
  draftMappingsOf,
  draftParamsOf,
  errorMessage,
  layerOfParam,
  mappingDirectionOf,
  mappingRowOf,
  mappingRowSignatureOf,
  mappingSourceOf,
  originMapOf,
  paramRowOf,
  paramTypeOptionsOf,
  passthroughMappingDraftOf,
  textFieldOf,
} from '../api-param-config-tab/helpers'

describe('api-param-config-tab helpers', () => {
  it('paramTypeOptionsOf 为存量枚举外类型补当前值选项', () => {
    expect(paramTypeOptionsOf('text').some((o) => o.value === 'number')).toBe(false)
    const withNumber = paramTypeOptionsOf('number')
    expect(withNumber.find((o) => o.value === 'number')?.label).toBe('number（当前值）')
  })

  it('textFieldOf 保留未改动的 null 语义', () => {
    expect(textFieldOf('', null)).toBeNull()
    expect(textFieldOf('', '')).toBe('')
    expect(textFieldOf(' x ', null)).toBe(' x ')
    expect(textFieldOf('  ', 'old')).toBeNull()
  })

  it('来源与层归一', () => {
    expect(mappingSourceOf({ source: 'weird' } as never)).toBe('api')
    expect(mappingSourceOf({ source: 'case' } as never)).toBe('case')
    expect(mappingDirectionOf({ sourceDirection: 'input' } as never)).toBe('input')
    expect(mappingDirectionOf({ sourceDirection: undefined } as never)).toBe('output')
    expect(apiLayerOf('device')).toBeUndefined()
    expect(layerOfParam({ resolvedFrom: 'profile' } as never)).toBe('profile')
    expect(layerOfParam({ resolvedFrom: 'api' } as never)).toBe('api')
    expect(layerOfParam({} as never)).toBe('algorithm')
  })

  it('paramRowOf / draftParamsOf 只回传覆盖行或改动行', () => {
    const apiParam = {
      paramCode: 'p1', paramName: 'P1', paramType: 'text', required: false,
      defaultValue: null, helpText: null, hidden: false, label: 'L',
      validationRules: null, uiOrder: 1, fieldPath: '', resolvedFrom: 'algorithm',
    }
    const row = paramRowOf(apiParam as never, 1)
    expect(row.override).toBe(false)
    expect(row.defaultValue).toBe('')

    const originals = originMapOf([apiParam as never])
    expect(draftParamsOf([row], originals, 'overrides')).toEqual([])
    const changed = draftParamsOf([{ ...row, defaultValue: 'x' }], originals, 'overrides')
    expect(changed).toHaveLength(1)
    expect(changed[0]).toMatchObject({ paramCode: 'p1', defaultValue: 'x', direction: 'output' })
    expect(draftParamsOf([row], originals, 'snapshot')).toHaveLength(1)
  })

  it('mappingRowOf / draftMappingsOf / draftInputMappingsOf 过滤空行与未改动行', () => {
    const mapping = {
      source: 'case', sourceParam: 's', targetParam: 't', dimensionId: 3,
      transformType: 'none', apiId: 7,
    }
    const row = mappingRowOf(mapping as never, 1, 7)
    expect(row.override).toBe(true)
    expect(row.originSignature).toBe(mappingRowSignatureOf(row))
    expect(draftInputMappingsOf([{ ...row, sourceParam: 's2' }], 'overrides')).toHaveLength(1)
    expect(draftMappingsOf([row], 'overrides')[0]).toMatchObject({
      source: 'case', sourceParam: 's', targetParam: 't', dimensionId: 3,
    })
    const inputRow = { ...row, sourceParam: '  ', targetParam: 't' }
    expect(draftInputMappingsOf([inputRow as never], 'snapshot')).toEqual([])
    expect(passthroughMappingDraftOf(mapping as never).dimensionId).toBe(3)
  })

  it('draftInputParamsOf 只回传快照或 api 覆盖行', () => {
    const params = [
      { paramCode: 'i1', paramName: null, paramType: 'text', required: false,
        defaultValue: null, helpText: null, hidden: false, uiOrder: 0,
        fieldPath: null, label: null, validationRules: null, resolvedFrom: 'profile' },
      { paramCode: 'i2', paramName: null, paramType: 'text', required: false,
        defaultValue: null, helpText: null, hidden: false, uiOrder: 0,
        fieldPath: null, label: null, validationRules: null, resolvedFrom: 'api' },
    ]
    expect(draftInputParamsOf(params as never, 'overrides').map((p) => p.paramCode)).toEqual(['i2'])
    expect(draftInputParamsOf(params as never, 'snapshot').map((p) => p.paramCode)).toEqual(['i1', 'i2'])
  })

  it('errorMessage 优先 ApiError.userMessage', () => {
    expect(errorMessage(new ApiError({ message: '业务错误', httpStatus: 400 }))).toBe('业务错误')
    expect(errorMessage(new Error('oops'))).toBe('oops')
    expect(errorMessage('x')).toBe('操作失败，请重试')
  })
})
