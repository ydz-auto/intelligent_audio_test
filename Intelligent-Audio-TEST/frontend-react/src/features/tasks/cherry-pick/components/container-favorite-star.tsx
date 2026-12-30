/**
 * 挑选合并容器列表「本人已收藏」星标。
 * 收藏全局可见后 isFavorite 语义为「任一用户收藏」，这里按 favoriteUserIds 命中当前用户判定。
 */
import { isFavoritedByUser } from '@/domain/lib/favorite'
import { useAuthStore } from '@/infrastructure/stores/auth-store'

export function ContainerFavoriteStar({
  favoriteUserIds,
}: {
  favoriteUserIds: readonly number[] | null | undefined
}) {
  const currentUserId = useAuthStore((s) => s.user?.id)
  if (!isFavoritedByUser(favoriteUserIds, currentUserId)) return null
  return (
    <span
      className='text-warning size-3 shrink-0 fill-current'
      title='我已收藏该容器'
      aria-label='已收藏'
    >
      ★
    </span>
  )
}
