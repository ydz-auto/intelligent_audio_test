import { describe, expect, it } from 'vitest'

import { taskResultTypeLabel } from '@/domain/lib/task-result-type'

describe('taskResultTypeLabel', () => {
  it('只映射产品口径的三类结果类型', () => {
    expect(taskResultTypeLabel('real-time')).toBe('实时')
    expect(taskResultTypeLabel('realtime')).toBe('实时')
    expect(taskResultTypeLabel('real_time')).toBe('实时')
    expect(taskResultTypeLabel('non-real-time')).toBe('非实时')
    expect(taskResultTypeLabel('default')).toBe('默认')
    expect(taskResultTypeLabel('')).toBe('默认')
  })

  it('非结果类型取值归入默认', () => {
    expect(taskResultTypeLabel('api')).toBe('默认')
    expect(taskResultTypeLabel('e2e')).toBe('默认')
    expect(taskResultTypeLabel('final')).toBe('默认')
    expect(taskResultTypeLabel('custom-type')).toBe('默认')
  })
})
