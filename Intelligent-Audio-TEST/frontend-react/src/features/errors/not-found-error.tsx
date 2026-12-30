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
import { useNavigate, useRouter } from '@tanstack/react-router'

import { Button } from '@/components/ui/button'

/** 404 页面（newAPI 版式照搬：巨号数字 + 一句话 + 灰字两行 + 双按钮，文案 §7） */
export function NotFoundError() {
  const navigate = useNavigate()
  const { history } = useRouter()
  return (
    <main id='content' className='h-svh'>
      <div className='m-auto flex h-full w-full flex-col items-center justify-center gap-2'>
        <h1 className='text-[7rem] leading-tight font-bold'>404</h1>
        <span className='font-medium'>糟糕！页面未找到！</span>
        <p className='text-muted-foreground text-center'>
          您要查找的页面似乎
          <br />
          不存在或可能已被移除。
        </p>
        <div className='mt-6 flex gap-4'>
          <Button variant='outline' onClick={() => history.go(-1)}>
            返回
          </Button>
          <Button onClick={() => navigate({ to: '/' })}>返回主页</Button>
        </div>
      </div>
    </main>
  )
}
