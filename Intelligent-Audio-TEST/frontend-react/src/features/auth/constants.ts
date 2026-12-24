import { z } from 'zod'

import {
  AUTH_ERROR_COPY,
  ENCRYPTION_INIT_FAILED_COPY,
  NETWORK_FAILED_COPY,
} from '@/domain/models/auth'

/**
 * 登录/注册表单校验与文案（文案对齐
 * doc/UX设计规范/12_登录与错误页.md §3.3/§3.6/§7）。
 */

export const loginFormSchema = z.object({
  username: z.string().min(1, '请输入账号或邮箱'),
  password: z.string().min(1, '请输入密码'),
})

export type LoginForm = z.infer<typeof loginFormSchema>

/** 注册可选角色（不选默认游客；禁止自助选择 admin 等高权限角色） */
export const REGISTER_ROLE_OPTIONS = [
  { value: 'guest', label: '游客（默认）' },
  { value: 'tester', label: '测试工程师' },
  { value: 'algo_engineer', label: '算法工程师' },
  { value: 'test_manager', label: '测试经理' },
  { value: 'project_manager', label: '项目经理' },
  { value: 'dev_manager', label: '开发经理' },
] as const

export type RegisterRole = (typeof REGISTER_ROLE_OPTIONS)[number]['value']

/** 注册表单（§3.6：用户名(display_name) + 账号(username) + 密码 + 确认密码 refine；密码下限
 * AUTH_PASSWORD_MIN_LENGTH=6 实测；邀请码选填，站点开启邀请码注册时由表单按策略强制必填；
 * 角色可选，默认游客） */
export const registerFormSchema = z
  .object({
    displayName: z.string().min(1, '请输入用户名'),
    username: z.string().min(1, '请输入账号'),
    email: z.string().min(1, '请输入邮箱').email('请输入有效的邮箱地址'),
    password: z.string().min(6, '请输入密码（至少 6 位）'),
    confirmPassword: z.string().min(1, '请再次输入密码'),
    roleName: z.enum([
      'guest',
      'tester',
      'algo_engineer',
      'test_manager',
      'project_manager',
      'dev_manager',
    ]),
    inviteCode: z.string().optional(),
  })
  .refine((data) => data.password === data.confirmPassword, {
    message: '两次输入的密码不一致',
    path: ['confirmPassword'],
  })

export type RegisterForm = z.infer<typeof registerFormSchema>

/** 登录页品牌文案 */
export const LOGIN_BRAND_NAME = '智能语音测试平台'
export const LOGIN_BRAND_SLOGAN = '一站式语音测试 · 多维评估'

/** 服务端错误呈现文案（§3.4 三层分离：字段校验内联 / 服务端 toast / 加密失败 Alert） */
export const LOGIN_ERROR_COPY = {
  ...AUTH_ERROR_COPY,
  encryptionInit: ENCRYPTION_INIT_FAILED_COPY,
  network: NETWORK_FAILED_COPY,
} as const

/** AUTH_MODE=off 开放模式 Alert 文案（§3.1：后端关闭认证时前端无登录流程） */
export const AUTH_MODE_OFF_ALERT_TEXT = '当前为开放模式：无需登录即可使用全部功能'
export const AUTH_MODE_OFF_ENTER_ACTION = '进入工作台'

/** OAuth 分隔线文案（newAPI「或继续使用」本地化） */
export const OAUTH_DIVIDER_TEXT = '或使用账号登录'
/** OAuth 处理中文案 */
export const OAUTH_PROCESSING_TEXT = '正在完成登录…'
