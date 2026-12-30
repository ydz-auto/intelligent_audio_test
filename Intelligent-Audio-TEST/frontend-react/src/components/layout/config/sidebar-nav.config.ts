import {
  Activity,
  AudioWaveform,
  BookOpen,
  Box,
  ClipboardList,
  FileBarChart,
  FileText,
  Gauge,
  Headphones,
  KeyRound,
  ListChecks,
  MessagesSquare,
  Music,
  Play,
  Settings,
  Tags,
} from 'lucide-react'

import { ALGORITHM_READ_ACCESS } from '@/domain/models/user'
import type { NavGroup } from '../types'

/**
 * 工作台侧栏树（04_控制台.md §3.2 定稿 + INT-486 负责人口径 2026-10-16 对齐）：
 * 终态六组十四项——总览（概览）/AI 工具（灵犀Agent）/测试执行（开始测试+任务管理）/
 * 测试资产（用例+音频+设备+报告中心）/测试配置（算法配置+评估维度+SPL 映射+标签管理，
 * INT-417 自设置工作区提升；组名取中文业务名「测试配置」，非内部名「测试域」）/
 * 管理（日志+系统设置）。
 * INT-1153 二轮返工（2026-10-21 负责人）：「连接你的 agent」入口不再放导航栏
 * （改落 /ai-chat 页右上角 + Agent 工作台浮窗头行），侧栏不保留该条目。
 * 权限码与图标均为规范定稿值；系统设置入口点击进入 drill-in 视图。
 * 开始测试=端到端+API 合并入口（INT-486：一个入口内部两模式）；入口按实际权限判定：
 * 持 task:execute 走完整交互态，持 task:read_execute_view 走只读观察态（INT-449），
 * 不再以 algorithm:read 推导角色身份（device_admin 无上述权限码不显示该入口）。
 */
export const ROOT_SIDEBAR_NAV: NavGroup[] = [
  {
    id: 'overview',
    title: '总览',
    items: [
      {
        title: '概览',
        url: '/dashboard',
        icon: Activity,
        requiredPermission: 'home:read',
      },
    ],
  },
  {
    id: 'ai-tools',
    title: 'AI 工具',
    items: [
      {
        title: '灵犀Agent',
        url: '/ai-chat',
        icon: MessagesSquare,
        requiredPermission: 'report:read',
      },
      {
        // INT-2493 模型供应商管理（§6.4 / §11）：供应商按用户隔离，
        // 登录即可配置自己的 Key（auth:me 是所有登录账号的基线权限）
        title: '模型供应商',
        url: '/agent-providers',
        icon: KeyRound,
        requiredPermission: 'auth:me',
      },
      {
        // INT-2550 Skill 管理（§4.4 / §11）：与模型供应商同组同规范，
        // 权限码 agent:skill:manage 与网关 / 路由守卫同一集合
        title: 'Skill 管理',
        url: '/agent-skills',
        icon: BookOpen,
        requiredPermission: 'agent:skill:manage',
      },
    ],
  },
  {
    id: 'testing',
    title: '测试执行',
    items: [
      {
        title: '开始测试',
        url: '/start-test',
        icon: Play,
        // 按实际权限：task:execute 完整交互态，task:read_execute_view 只读观察（INT-449）
        requiredPermissions: ['task:execute', 'task:read_execute_view'],
      },
      {
        title: '任务管理',
        url: '/tasks',
        icon: ClipboardList,
        requiredPermission: 'task:read',
        // 任务详情 /tasks/:id 同项高亮（checkIsActive activeUrls 等价机制）
        activeUrls: ['/tasks'],
      },
    ],
  },
  {
    id: 'assets',
    title: '测试资产',
    items: [
      {
        title: '用例管理',
        url: '/testcases',
        icon: ListChecks,
        requiredPermission: 'testcase:read',
        // 双视图路径 /testcases/$view 同项高亮（checkIsActive activeUrls 等价机制）
        activeUrls: ['/testcases'],
      },
      {
        title: '音频管理',
        url: '/audio-import',
        icon: Music,
        requiredPermission: 'audio:read',
      },
      {
        title: '设备管理',
        url: '/devices',
        icon: Headphones,
        requiredPermission: 'device:read',
      },
      {
        title: '报告中心',
        url: '/report-center',
        icon: FileBarChart,
        requiredPermission: 'report:read',
      },
    ],
  },
  {
    id: 'test-config',
    title: '测试配置',
    items: [
      {
        title: '算法配置',
        url: '/AlgorithmConfig',
        icon: Box,
        // algorithm:read 且非 device_admin（仅设备关联只读，不开放算法配置页）；自定义角色持码放开
        access: ALGORITHM_READ_ACCESS,
      },
      {
        title: '评估维度',
        url: '/Evaluation',
        icon: Gauge,
        requiredPermission: 'evaluation:read',
      },
      {
        title: 'SPL 映射',
        url: '/SPLMapping',
        icon: AudioWaveform,
        requiredPermissions: ['spl:read', 'digital_spl:read'],
      },
      {
        title: '标签管理',
        url: '/TagManagement',
        icon: Tags,
        requiredPermission: 'tag:read',
      },
    ],
  },
  {
    id: 'admin',
    title: '管理',
    items: [
      {
        title: '日志查看',
        url: '/logs',
        icon: FileText,
        requiredPermission: 'log:read',
      },
      {
        title: '系统设置',
        url: '/system-settings/site',
        icon: Settings,
        requiredPermissions: [
          'user:read',
          'role:read',
          'auth:manage_provider',
          'log:manage',
        ],
      },
    ],
  },
]
