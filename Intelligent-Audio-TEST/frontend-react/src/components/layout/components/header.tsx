/*
Copyright (C) 2023-2026 QuantumNous

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as
published by the Free Software Foundation, either version 3 of the
License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

For commercial licensing, please contact support@quantumnous.com
*/
import { SidebarTrigger } from '@/components/ui/sidebar'
import { cn } from '@/lib/utils'

type HeaderProps = React.HTMLAttributes<HTMLElement> & {
  contentClassName?: string
}

export function Header({
  className,
  contentClassName,
  children,
  ...props
}: HeaderProps) {
  return (
    <header
      className={cn(
        // flex + items-center：调用方把高度改成 h-auto（换行场景）时，
        // 内容仍在顶栏内垂直居中，不会贴到窗口最上沿被裁掉上下边界
        'sticky top-0 z-40 flex h-[var(--app-header-height,3rem)] w-full shrink-0 items-center bg-transparent',
        className
      )}
      {...props}
    >
      <div
        className={cn(
          'flex w-full items-center gap-1.5 px-2 sm:gap-2 sm:px-3',
          contentClassName
        )}
      >
        <SidebarTrigger variant='ghost' className='size-8' />
        {children}
      </div>
    </header>
  )
}
