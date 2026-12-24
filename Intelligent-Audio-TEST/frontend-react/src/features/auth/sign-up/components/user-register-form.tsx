import { useState } from 'react'
import { zodResolver } from '@hookform/resolvers/zod'
import { useNavigate } from '@tanstack/react-router'
import { Loader2, UserPlus } from 'lucide-react'
import { useForm } from 'react-hook-form'
import { toast } from 'sonner'

import { PasswordInput } from '@/components/password-input'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useRegistrationPolicy } from '@/application/auth/use-registration-policy'
import { ApiError } from '@/infrastructure/api/api-error'
import { authApi } from '@/infrastructure/api/authApi'
import {
  REGISTER_ROLE_OPTIONS,
  registerFormSchema,
  type RegisterForm,
  type RegisterRole,
} from '@/features/auth/constants'
import { cn } from '@/lib/utils'

/**
 * 注册表单（对位 newAPI sign-up-form，12_登录与错误页.md §3.6）：
 * 四字段 RHF+zod；成功 toast + 切回 /login 预填用户名；
 * 403（注册开关关闭）切引导态；密码与登录同链（RSA 加密）。
 * 邀请码注册开启时追加邀请码必填字段（公开策略端点驱动）。
 * 认证接线 INT-606：提交走 authApi.register（真实接口）。
 */
export function UserRegisterForm({
  className,
  ...props
}: React.HTMLAttributes<HTMLDivElement>) {
  const navigate = useNavigate()
  const [closed, setClosed] = useState(false)
  // 邀请码注册策略（公开端点）：开启时表单展示邀请码输入并强制必填
  const policy = useRegistrationPolicy()
  const inviteCodeRequired = policy.data?.inviteCodeRequired ?? false
  const form = useForm<RegisterForm>({
    resolver: zodResolver(registerFormSchema),
    defaultValues: {
      displayName: '',
      username: '',
      email: '',
      password: '',
      confirmPassword: '',
      roleName: 'guest',
      inviteCode: '',
    },
  })

  async function onSubmit(values: RegisterForm) {
    const inviteCode = (values.inviteCode ?? '').trim()
    if (inviteCodeRequired && !inviteCode) {
      form.setError('inviteCode', { message: '请输入邀请码' })
      return
    }
    try {
      // 真实注册：密码 RSA 加密同登录链；POST /auth/register（JSON）
      await authApi.register({
        displayName: values.displayName,
        username: values.username,
        email: values.email,
        password: values.password,
        ...(values.roleName !== 'guest'
          ? { roleName: values.roleName }
          : {}),
        ...(inviteCode ? { inviteCode } : {}),
      })
      toast.success('注册成功，请登录')
      await navigate({ to: '/login', search: { username: values.username } })
    } catch (error) {
      if (error instanceof ApiError && error.httpStatus === 403) {
        // 403：注册开关关闭 → 引导态（§3.6）
        toast.error('当前站点未开放注册，请联系管理员开通账号')
        setClosed(true)
        return
      }
      // 400/409 等：服务端 message/detail 文案（§3.6「注册失败：{detail}」）
      toast.error(
        error instanceof ApiError
          ? `注册失败：${error.userMessage}`
          : '注册失败：用户名或邮箱已被使用'
      )
    }
  }

  if (closed) {
    return (
      <div className={cn('grid gap-4', className)} {...props}>
        <p className='text-sm font-medium'>当前站点未开放注册</p>
        <p className='text-muted-foreground text-sm'>
          请联系管理员开通账号后使用密码登录。
        </p>
        <Button
          type='button'
          variant='outline'
          className='w-full justify-center'
          onClick={() => navigate({ to: '/login' })}
        >
          返回登录
        </Button>
      </div>
    )
  }

  return (
    <div className={cn('grid gap-4', className)} {...props}>
      <form
        onSubmit={form.handleSubmit(onSubmit)}
        className='grid gap-6'
        noValidate
      >
        <div className='grid gap-2'>
          <Label htmlFor='register-display-name'>用户名</Label>
          <Input
            id='register-display-name'
            placeholder='请输入用户名'
            autoComplete='name'
            {...form.register('displayName')}
          />
          {form.formState.errors.displayName && (
            <p className='text-destructive text-sm'>
              {form.formState.errors.displayName.message}
            </p>
          )}
        </div>
        <div className='grid gap-2'>
          <Label htmlFor='register-username'>账号</Label>
          <Input
            id='register-username'
            placeholder='请输入账号（工号）'
            autoComplete='username'
            {...form.register('username')}
          />
          {form.formState.errors.username && (
            <p className='text-destructive text-sm'>
              {form.formState.errors.username.message}
            </p>
          )}
        </div>
        <div className='grid gap-2'>
          <Label htmlFor='register-email'>邮箱</Label>
          <Input
            id='register-email'
            type='email'
            placeholder='请输入邮箱'
            autoComplete='email'
            {...form.register('email')}
          />
          {form.formState.errors.email && (
            <p className='text-destructive text-sm'>
              {form.formState.errors.email.message}
            </p>
          )}
        </div>
        <div className='grid gap-2'>
          <Label htmlFor='register-password'>密码</Label>
          <PasswordInput
            id='register-password'
            placeholder='请输入密码（至少 6 位）'
            autoComplete='new-password'
            {...form.register('password')}
          />
          {form.formState.errors.password && (
            <p className='text-destructive text-sm'>
              {form.formState.errors.password.message}
            </p>
          )}
        </div>
        <div className='grid gap-2'>
          <Label htmlFor='register-confirm'>确认密码</Label>
          <PasswordInput
            id='register-confirm'
            placeholder='请再次输入密码'
            autoComplete='new-password'
            {...form.register('confirmPassword')}
          />
          {form.formState.errors.confirmPassword && (
            <p className='text-destructive text-sm'>
              {form.formState.errors.confirmPassword.message}
            </p>
          )}
        </div>
        <div className='grid gap-2'>
          <Label htmlFor='register-role'>角色（可选）</Label>
          <Select
            items={REGISTER_ROLE_OPTIONS.map((option) => ({
              value: option.value,
              label: option.label,
            }))}
            value={form.watch('roleName')}
            onValueChange={(value) => {
              if (value) {
                form.setValue('roleName', value as RegisterRole)
              }
            }}
          >
            <SelectTrigger id='register-role' className='w-full'>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {REGISTER_ROLE_OPTIONS.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <p className='text-muted-foreground text-xs'>不选择默认为游客</p>
        </div>
        {inviteCodeRequired && (
          <div className='grid gap-2'>
            <Label htmlFor='register-invite-code'>邀请码</Label>
            <Input
              id='register-invite-code'
              placeholder='请输入邀请码'
              autoComplete='off'
              {...form.register('inviteCode', {
                onChange: () => form.clearErrors('inviteCode'),
              })}
            />
            {form.formState.errors.inviteCode && (
              <p className='text-destructive text-sm'>
                {form.formState.errors.inviteCode.message}
              </p>
            )}
          </div>
        )}
        <Button
          type='submit'
          className='w-full justify-center gap-2'
          disabled={form.formState.isSubmitting}
        >
          {form.formState.isSubmitting ? (
            <>
              <Loader2 className='animate-spin' aria-hidden='true' />
              注册中…
            </>
          ) : (
            <>
              <UserPlus aria-hidden='true' />
              注 册
            </>
          )}
        </Button>
      </form>
    </div>
  )
}
