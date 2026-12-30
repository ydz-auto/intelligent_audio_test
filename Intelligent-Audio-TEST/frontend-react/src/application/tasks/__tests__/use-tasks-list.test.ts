/**
 * 任务列表时间范围过滤：自定义日期与已发布任务墙钟边界。
 */
import { describe, expect, it } from 'vitest'

import {
  timeRangeToDateBounds,
  timeRangeToPublishedDateBounds,
} from '@/application/tasks/use-tasks-list'

describe('timeRangeToDateBounds 自定义时间', () => {
  it('按本地自然日首尾边界转换为 UTC ISO', () => {
    const bounds = timeRangeToDateBounds('custom', '2026-10-01', '2026-10-15')
    expect(bounds.startDate).toBeDefined()
    expect(bounds.endDate).toBeDefined()
    expect(new Date(bounds.startDate!).getTime()).toBe(
      new Date(2026, 9, 1, 0, 0, 0, 0).getTime()
    )
    expect(new Date(bounds.endDate!).getTime()).toBe(
      new Date(2026, 9, 15, 23, 59, 59, 999).getTime()
    )
  })

  it('仅选择开始或结束日期时只返回对应边界', () => {
    const onlyStart = timeRangeToDateBounds('custom', '2026-10-01', undefined)
    expect(onlyStart.startDate).toBeDefined()
    expect(onlyStart.endDate).toBeUndefined()
    const onlyEnd = timeRangeToDateBounds('custom', undefined, '2026-10-15')
    expect(onlyEnd.startDate).toBeUndefined()
    expect(onlyEnd.endDate).toBeDefined()
  })

  it('非法日期格式被忽略', () => {
    expect(timeRangeToDateBounds('custom', 'bad-date', '2026-10-15')).toEqual({
      startDate: undefined,
      endDate: new Date(2026, 9, 15, 23, 59, 59, 999).toISOString(),
    })
  })

  it('全部时间不产生边界', () => {
    expect(timeRangeToDateBounds('all', '2026-10-01', '2026-10-15')).toEqual({})
  })
})

describe('timeRangeToPublishedDateBounds 已发布任务', () => {
  it('自定义日期按本地墙钟 naive 串下发', () => {
    expect(
      timeRangeToPublishedDateBounds('custom', '2026-10-01', '2026-10-15')
    ).toEqual({
      startDate: '2026-10-01 00:00:00',
      endDate: '2026-10-15 23:59:59.999999',
    })
  })

  it('昨日按昨日自然日墙钟首尾边界', () => {
    const bounds = timeRangeToPublishedDateBounds('yesterday')
    expect(bounds.startDate).toMatch(/^\d{4}-\d{2}-\d{2} 00:00:00$/)
    // 结束边界覆盖当日最后一微秒，避免漏掉 23:59:59.xxx 发布的任务
    expect(bounds.endDate).toMatch(/^\d{4}-\d{2}-\d{2} 23:59:59\.999999$/)
  })

  it('全部时间不产生边界', () => {
    expect(timeRangeToPublishedDateBounds('all')).toEqual({})
  })
})
