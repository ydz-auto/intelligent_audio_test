/**
 * 报告域设备类型口径（唯一事实源 REPORT_DEVICE_TYPE_META）：
 * 高级搜索选项与统计表分组文案共用，未知值统一「未知」，不回显后端原始英文枚举。
 */
import { describe, expect, it } from 'vitest'

import {
  REPORT_DEVICE_TYPE_META,
  REPORT_DEVICE_TYPE_UNKNOWN_LABEL,
  reportDeviceTypeLabel,
} from '@/domain/models/report'

describe('reportDeviceTypeLabel', () => {
  it('报告域四值取中文文案（含 mixed）', () => {
    expect(reportDeviceTypeLabel('smart_speaker')).toBe('智能音箱')
    expect(reportDeviceTypeLabel('car_voice')).toBe('车载助手')
    expect(reportDeviceTypeLabel('headphone')).toBe('耳机')
    expect(reportDeviceTypeLabel('mixed')).toBe('混合')
  })

  it('空值返回空串；未知值统一「未知」，不回显原始枚举', () => {
    expect(reportDeviceTypeLabel(null)).toBe('')
    expect(reportDeviceTypeLabel(undefined)).toBe('')
    expect(reportDeviceTypeLabel('')).toBe('')
    expect(REPORT_DEVICE_TYPE_UNKNOWN_LABEL).toBe('未知')
    expect(reportDeviceTypeLabel('unknown_device')).toBe('未知')
    expect(reportDeviceTypeLabel('physical')).toBe('未知')
  })

  it('元数据覆盖报告域四值', () => {
    expect(Object.keys(REPORT_DEVICE_TYPE_META)).toEqual([
      'smart_speaker',
      'car_voice',
      'headphone',
      'mixed',
    ])
  })
})
