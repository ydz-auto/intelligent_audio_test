/**
 * 收藏归属判定（任务域，收藏全局可见）。
 * 后端 is_favorite 语义为「任一用户收藏」，不能用来判定「本人已收藏」；
 * 本人是否已收藏必须以 favorite_user_ids 与当前用户 ID 比对为准。
 */
export function isFavoritedByUser(
  favoriteUserIds: readonly number[] | null | undefined,
  currentUserId: string | number | null | undefined
): boolean {
  if (currentUserId == null || currentUserId === '') return false
  if (!favoriteUserIds || favoriteUserIds.length === 0) return false
  const target = String(currentUserId)
  return favoriteUserIds.some((id) => String(id) === target)
}
