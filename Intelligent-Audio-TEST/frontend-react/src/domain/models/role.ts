/**
 * 角色领域模型（domain 层）。
 * 事实来源：scripts/seed_data.json（RBAC 实际权限，8 个系统内置角色；测试断言以 DB 实际值为准）。
 * 字段口径沿用 auth_service/domain/entities/role.py：is_system 内置角色不可删除、
 * admin 的 `*` 不可移除（role_bp.py:56 实测约束）。
 */

export type RoleCode =
  | 'admin'
  | 'tester'
  | 'algo_engineer'
  | 'device_admin'
  | 'guest'
  | 'test_manager'
  | 'project_manager'
  | 'dev_manager'

export type PlatformRole = {
  id: string
  code: RoleCode | string
  name: string
  description: string
  /** 系统内置角色不可删除（role.py is_system 实测） */
  isSystem: boolean
  /** 角色权限码集合（admin 持 `*` 通配） */
  permissions: string[]
  /** 引用用户数（列表列；mock 口径） */
  userCount: number
}

export const ROLE_META: Record<RoleCode, { name: string; description: string }> = {
  admin: { name: '超级管理员', description: '持有全部权限（通配 *），管理平台所有功能' },
  tester: {
    name: '测试工程师',
    description: '负责测试任务、用例、音频与报告的创建与执行',
  },
  algo_engineer: {
    name: '算法工程师',
    description: '负责算法配置、评估维度与报告发布',
  },
  device_admin: {
    name: '设备管理员',
    description: '负责被测设备、播放设备与 SPL 校准管理（算法选项只读，设备关联用）',
  },
  guest: { name: '游客', description: '只读访问报告与首页统计' },
  test_manager: {
    name: '测试经理',
    description: '负责测试团队管理与测试全流程（权限同测试工程师）',
  },
  project_manager: {
    name: '项目经理',
    description: '只读查看任务、报告与评估进展',
  },
  dev_manager: {
    name: '开发经理',
    description: '负责算法配置与报告管理（权限同算法工程师）',
  },
}

/**
 * 系统角色实际权限码（scripts/seed_data.json `role_permissions` 当前库实际口径逐角色同步）。
 * 变更 seed 时须同步此表与 RBAC 文档矩阵；admin 除 `*` 外另含 `agent:skill:admin`。
 */
const SYSTEM_ROLE_PERMISSIONS: Record<RoleCode, string[]> = {
  admin: [
    '*', 'agent:skill:admin',
  ],
  tester: [
    'task:read', 'task:create', 'task:update', 'task:delete', 'task:execute', 'task:merge', 'task:batch', 'task:reextract',
    'task:publish', 'task:export', 'task:import', 'task:cherry_pick', 'task.result.review', 'task.result.ai_review', 'task:share', 'published_task:read',
    'published_task:execute', 'published_task:version', 'published_task:archive', 'testcase:read', 'testcase:create', 'testcase:update', 'testcase:delete', 'testcase:copy',
    'testcase:preview', 'testcase:import_export', 'testcase:share', 'audio:read', 'audio:upload', 'audio:update', 'audio:delete', 'audio:convert',
    'audio:folder', 'audio:share', 'device:read', 'device:create', 'device:update', 'device:delete', 'device:control', 'playback:read',
    'playback:create', 'playback:update', 'playback:delete', 'playback:control', 'spl:read', 'spl:create', 'spl:update', 'spl:delete',
    'spl:test_tone', 'digital_spl:read', 'digital_spl:create', 'digital_spl:update', 'digital_spl:delete', 'api_config:read', 'api_config:create', 'api_config:update',
    'api_config:delete', 'api_config:test', 'report:read', 'report:create', 'report:update', 'report:delete', 'report:publish', 'report:compare',
    'report:download_log', 'report:studio:create', 'report:studio:edit', 'report:studio:undo', 'report:studio:export', 'report:share', 'benchmark:ranking:read', 'benchmark:ranking:compute',
    'benchmark:baseline:read', 'benchmark:baseline:write', 'benchmark:baseline:publish', 'benchmark:mapping:manage', 'benchmark:report:read', 'benchmark:report:publish', 'evaluation:read', 'evaluation:execute',
    'evaluation:dim_manage', 'evaluation:category_manage', 'evaluation:import_export', 'evaluation:share', 'algorithm:read', 'algorithm:definition_manage', 'algorithm:group_manage', 'algorithm:param_manage',
    'algorithm:case_param_manage', 'group:read', 'group:create', 'group:update', 'group:delete', 'group:share', 'tag:read', 'tag:create',
    'tag:update', 'tag:delete', 'tag:share', 'log:read', 'log:manage', 'log:websocket', 'home:read', 'home:refresh',
    'lab:create', 'lab:update', 'lab:delete', 'status:read', 'option:read', 'option:write', 'sse:read', 'auth:login',
    'auth:callback', 'auth:refresh', 'auth:logout', 'auth:me', 'agent:provider:manage', 'agent:skill:read', 'agent:skill:manage',
  ],
  algo_engineer: [
    'task:read', 'task:create', 'task:update', 'task:delete', 'task:execute', 'task:merge', 'task:batch', 'task:reextract',
    'task:publish', 'task:export', 'task:import', 'task:cherry_pick', 'task.result.review', 'task.result.ai_review', 'task:share', 'task:read_execute_view',
    'published_task:read', 'published_task:execute', 'testcase:read', 'testcase:create', 'testcase:update', 'testcase:delete', 'testcase:copy', 'testcase:preview',
    'testcase:import_export', 'testcase:share', 'audio:read', 'audio:upload', 'audio:update', 'audio:delete', 'audio:convert', 'audio:folder',
    'audio:share', 'device:read', 'device:create', 'device:update', 'device:delete', 'device:control', 'playback:read', 'spl:read',
    'spl:create', 'spl:update', 'spl:delete', 'spl:test_tone', 'digital_spl:read', 'digital_spl:create', 'digital_spl:update', 'digital_spl:delete',
    'api_config:read', 'api_config:create', 'api_config:update', 'api_config:delete', 'api_config:test', 'report:read', 'report:create', 'report:update',
    'report:delete', 'report:publish', 'report:compare', 'report:download_log', 'report:studio:create', 'report:studio:edit', 'report:studio:undo', 'report:studio:export',
    'report:share', 'benchmark:ranking:read', 'benchmark:ranking:compute', 'benchmark:baseline:read', 'benchmark:baseline:write', 'benchmark:baseline:publish', 'benchmark:mapping:manage', 'benchmark:report:read',
    'benchmark:report:publish', 'evaluation:read', 'evaluation:execute', 'evaluation:dim_manage', 'evaluation:category_manage', 'evaluation:import_export', 'evaluation:share', 'algorithm:read',
    'algorithm:definition_manage', 'algorithm:group_manage', 'algorithm:param_manage', 'algorithm:case_param_manage', 'group:read', 'group:create', 'group:update', 'group:delete',
    'group:share', 'tag:read', 'tag:create', 'tag:update', 'tag:delete', 'tag:share', 'log:read', 'log:websocket',
    'home:read', 'status:read', 'option:read', 'sse:read', 'auth:login', 'auth:callback', 'auth:refresh', 'auth:logout',
    'auth:me', 'agent:provider:manage', 'agent:skill:read', 'agent:skill:manage',
  ],
  device_admin: [
    'device:read', 'device:create', 'device:update', 'device:delete', 'device:control', 'playback:read', 'playback:create', 'playback:update',
    'playback:delete', 'playback:control', 'spl:read', 'spl:create', 'spl:update', 'spl:delete', 'spl:test_tone', 'digital_spl:read',
    'digital_spl:create', 'digital_spl:update', 'digital_spl:delete', 'algorithm:read', 'home:read', 'lab:create', 'lab:update', 'lab:delete',
    'status:read', 'option:read', 'sse:read', 'auth:login', 'auth:callback', 'auth:refresh', 'auth:logout', 'auth:me',
  ],
  guest: [
    'report:read', 'report:compare', 'home:read', 'status:read', 'sse:read', 'auth:login', 'auth:callback', 'auth:refresh',
    'auth:logout', 'auth:me',
  ],
  test_manager: [
    'task:read', 'task:create', 'task:update', 'task:delete', 'task:execute', 'task:merge', 'task:batch', 'task:reextract',
    'task:publish', 'task:export', 'task:import', 'task:cherry_pick', 'task.result.review', 'task.result.ai_review', 'task:share', 'published_task:read',
    'published_task:execute', 'published_task:version', 'published_task:archive', 'testcase:read', 'testcase:create', 'testcase:update', 'testcase:delete', 'testcase:copy',
    'testcase:preview', 'testcase:import_export', 'testcase:share', 'audio:read', 'audio:upload', 'audio:update', 'audio:delete', 'audio:convert',
    'audio:folder', 'audio:share', 'device:read', 'device:create', 'device:update', 'device:delete', 'device:control', 'playback:read',
    'playback:create', 'playback:update', 'playback:delete', 'playback:control', 'spl:read', 'spl:create', 'spl:update', 'spl:delete',
    'spl:test_tone', 'digital_spl:read', 'digital_spl:create', 'digital_spl:update', 'digital_spl:delete', 'api_config:read', 'api_config:create', 'api_config:update',
    'api_config:delete', 'api_config:test', 'report:read', 'report:create', 'report:update', 'report:delete', 'report:publish', 'report:compare',
    'report:download_log', 'report:studio:create', 'report:studio:edit', 'report:studio:undo', 'report:studio:export', 'report:share', 'benchmark:ranking:read', 'benchmark:ranking:compute',
    'benchmark:baseline:read', 'benchmark:baseline:write', 'benchmark:baseline:publish', 'benchmark:mapping:manage', 'benchmark:report:read', 'benchmark:report:publish', 'evaluation:read', 'evaluation:execute',
    'evaluation:dim_manage', 'evaluation:category_manage', 'evaluation:import_export', 'evaluation:share', 'algorithm:read', 'algorithm:definition_manage', 'algorithm:group_manage', 'algorithm:param_manage',
    'algorithm:case_param_manage', 'group:read', 'group:create', 'group:update', 'group:delete', 'group:share', 'tag:read', 'tag:create',
    'tag:update', 'tag:delete', 'tag:share', 'log:read', 'log:manage', 'log:websocket', 'home:read', 'home:refresh',
    'lab:create', 'lab:update', 'lab:delete', 'status:read', 'option:read', 'option:write', 'sse:read', 'auth:login',
    'auth:callback', 'auth:refresh', 'auth:logout', 'auth:me', 'agent:provider:manage', 'agent:skill:read', 'agent:skill:manage',
  ],
  project_manager: [
    'task:read', 'published_task:read', 'testcase:read', 'audio:read', 'device:read', 'playback:read', 'spl:read', 'digital_spl:read',
    'api_config:read', 'report:read', 'report:compare', 'report:download_log', 'benchmark:ranking:read', 'benchmark:baseline:read', 'benchmark:report:read', 'evaluation:read',
    'algorithm:read', 'group:read', 'tag:read', 'log:read', 'log:websocket', 'home:read', 'status:read', 'option:read',
    'sse:read', 'auth:login', 'auth:callback', 'auth:refresh', 'auth:logout', 'auth:me',
  ],
  dev_manager: [
    'task:read', 'task:create', 'task:update', 'task:delete', 'task:execute', 'task:merge', 'task:batch', 'task:reextract',
    'task:publish', 'task:export', 'task:import', 'task:cherry_pick', 'task.result.review', 'task.result.ai_review', 'task:share', 'task:read_execute_view',
    'published_task:read', 'published_task:execute', 'testcase:read', 'testcase:create', 'testcase:update', 'testcase:delete', 'testcase:copy', 'testcase:preview',
    'testcase:import_export', 'testcase:share', 'audio:read', 'audio:upload', 'audio:update', 'audio:delete', 'audio:convert', 'audio:folder',
    'audio:share', 'device:read', 'device:create', 'device:update', 'device:delete', 'device:control', 'playback:read', 'spl:read',
    'spl:create', 'spl:update', 'spl:delete', 'spl:test_tone', 'digital_spl:read', 'digital_spl:create', 'digital_spl:update', 'digital_spl:delete',
    'api_config:read', 'api_config:create', 'api_config:update', 'api_config:delete', 'api_config:test', 'report:read', 'report:create', 'report:update',
    'report:delete', 'report:publish', 'report:compare', 'report:download_log', 'report:studio:create', 'report:studio:edit', 'report:studio:undo', 'report:studio:export',
    'report:share', 'benchmark:ranking:read', 'benchmark:ranking:compute', 'benchmark:baseline:read', 'benchmark:baseline:write', 'benchmark:baseline:publish', 'benchmark:mapping:manage', 'benchmark:report:read',
    'benchmark:report:publish', 'evaluation:read', 'evaluation:execute', 'evaluation:dim_manage', 'evaluation:category_manage', 'evaluation:import_export', 'evaluation:share', 'algorithm:read',
    'algorithm:definition_manage', 'algorithm:group_manage', 'algorithm:param_manage', 'algorithm:case_param_manage', 'group:read', 'group:create', 'group:update', 'group:delete',
    'group:share', 'tag:read', 'tag:create', 'tag:update', 'tag:delete', 'tag:share', 'log:read', 'log:websocket',
    'home:read', 'status:read', 'option:read', 'sse:read', 'auth:login', 'auth:callback', 'auth:refresh', 'auth:logout',
    'auth:me', 'agent:provider:manage', 'agent:skill:read', 'agent:skill:manage',
  ],
}

/** 系统内置角色（scripts/seed_data.json `roles` 全量 8 个，按种子 id 顺序） */
export const SYSTEM_ROLES: PlatformRole[] = [
  {
    id: 'role-admin',
    code: 'admin',
    name: ROLE_META.admin.name,
    description: ROLE_META.admin.description,
    isSystem: true,
    permissions: SYSTEM_ROLE_PERMISSIONS.admin,
    userCount: 1,
  },
  {
    id: 'role-tester',
    code: 'tester',
    name: ROLE_META.tester.name,
    description: ROLE_META.tester.description,
    isSystem: true,
    permissions: SYSTEM_ROLE_PERMISSIONS.tester,
    userCount: 8,
  },
  {
    id: 'role-algo',
    code: 'algo_engineer',
    name: ROLE_META.algo_engineer.name,
    description: ROLE_META.algo_engineer.description,
    isSystem: true,
    permissions: SYSTEM_ROLE_PERMISSIONS.algo_engineer,
    userCount: 3,
  },
  {
    id: 'role-device',
    code: 'device_admin',
    name: ROLE_META.device_admin.name,
    description: ROLE_META.device_admin.description,
    isSystem: true,
    permissions: SYSTEM_ROLE_PERMISSIONS.device_admin,
    userCount: 2,
  },
  {
    id: 'role-guest',
    code: 'guest',
    name: ROLE_META.guest.name,
    description: ROLE_META.guest.description,
    isSystem: true,
    permissions: SYSTEM_ROLE_PERMISSIONS.guest,
    userCount: 2,
  },
  {
    id: 'role-test-manager',
    code: 'test_manager',
    name: ROLE_META.test_manager.name,
    description: ROLE_META.test_manager.description,
    isSystem: true,
    permissions: SYSTEM_ROLE_PERMISSIONS.test_manager,
    userCount: 0,
  },
  {
    id: 'role-project-manager',
    code: 'project_manager',
    name: ROLE_META.project_manager.name,
    description: ROLE_META.project_manager.description,
    isSystem: true,
    permissions: SYSTEM_ROLE_PERMISSIONS.project_manager,
    userCount: 0,
  },
  {
    id: 'role-dev-manager',
    code: 'dev_manager',
    name: ROLE_META.dev_manager.name,
    description: ROLE_META.dev_manager.description,
    isSystem: true,
    permissions: SYSTEM_ROLE_PERMISSIONS.dev_manager,
    userCount: 0,
  },
]

/**
 * 系统角色 id → code（/auth/me 仅回 role_id 时兜底角色判定）。
 * 设计文档未定义数值编号；此处按 seed_data.json / DB `roles.id` 1..8 对齐，
 * 未知 id（如自定义角色）返回空串，不猜测角色。
 */
export const SYSTEM_ROLE_ID_CODES: Record<number, RoleCode> = {
  1: 'admin',
  2: 'tester',
  3: 'algo_engineer',
  4: 'device_admin',
  5: 'guest',
  6: 'test_manager',
  7: 'project_manager',
  8: 'dev_manager',
}

/** 角色 id → 系统角色码（未知 id 返回空串，不猜测自定义角色） */
export function roleCodeFromId(roleId: number | null | undefined): string {
  if (roleId == null) return ''
  return SYSTEM_ROLE_ID_CODES[roleId] ?? ''
}

/**
 * 角色中文名 / 角色码 → 角色码：
 * - 已是角色码（admin/tester/...）原样返回；
 * - 中文名按 ROLE_META 反查（历史持久化会话可能只缓存了中文名）；
 * - 自定义角色返回原值（非系统角色，不命中任何角色白名单）。
 */
export function roleCodeFromName(roleName: string): string {
  const raw = (roleName ?? '').trim()
  if (!raw) return ''
  const matched = (Object.keys(ROLE_META) as RoleCode[]).find(
    (code) => code === raw || ROLE_META[code].name === raw
  )
  return matched ?? raw
}

/**
 * 算法功能（算法配置页 / 全局算法切换器 / 算法卡片网格）禁用角色：
 * device_admin 因设备算法关联获授只读 `algorithm:read`，但不开放算法配置页与算法切换/卡片；
 * 其余持 `algorithm:read` 的角色（含自定义角色）按「权限码 + 未被禁用」放开。
 */
export const ALGORITHM_ACCESS_DENIED_ROLES: readonly RoleCode[] = [
  'device_admin',
]

/** 角色名 → 权限串解析（用户归属角色渲染；admin 通配由 hasPermission 处理） */
export function getSystemRole(code: string): PlatformRole | undefined {
  return SYSTEM_ROLES.find((role) => role.code === code)
}
