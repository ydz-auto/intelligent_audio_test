/**
 * 收藏归属判定：收藏全局可见后 is_favorite 是「任一用户收藏」，
 * 本人是否已收藏只能由 favorite_user_ids 命中当前用户 ID 判定。
 */
import { describe, expect, it } from 'vitest'

import { isFavoritedByUser } from '@/domain/lib/favorite'

describe('isFavoritedByUser', () => {
  it('当前用户 ID 在 favorite_user_ids 中 → 已收藏', () => {
    expect(isFavoritedByUser([7, 8], '7')).toBe(true)
    expect(isFavoritedByUser([7, 8], 8)).toBe(true)
  })

  it('仅其他用户收藏 → 未收藏（不按列表非空判定）', () => {
    expect(isFavoritedByUser([7, 8], '9')).toBe(false)
  })

  it('缺字段 / 空数组 / 未登录 → 未收藏', () => {
    expect(isFavoritedByUser(undefined, '7')).toBe(false)
    expect(isFavoritedByUser(null, '7')).toBe(false)
    expect(isFavoritedByUser([], '7')).toBe(false)
    expect(isFavoritedByUser([7], null)).toBe(false)
    expect(isFavoritedByUser([7], '')).toBe(false)
  })
})
