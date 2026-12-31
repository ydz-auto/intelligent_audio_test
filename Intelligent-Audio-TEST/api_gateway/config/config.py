"""API Gateway 领域配置"""
import os

from shared.agent_access import (
    ENV_AGENT_GRAY_TENANTS, ENV_AGENT_GRAY_USERS, parse_gray_values,
)
from shared.config.service_ports import AGENT_SERVICE_HTTP_PORT
from shared.infrastructure.config import BaseConfig, _get_int
from shared.utils.base_path import configured_base_path

# 项目根目录（仓内 ``Intelligent-Audio-TEST/``）：本文件位于 api_gateway/config/
_PROJECT_DIR = os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))))


class Config(BaseConfig):
    PORT = int(os.environ.get('PORT', 5000))
    # 平台 Skill 目录（INT-2476）：``GET /api/v1/agent/skill`` 的平台下载包按
    # ``skills/<name>/`` 生成，与 agent_service 的 AGENT_SKILLS_ROOT 同一物理
    # 目录（部署挂载 ../skills:ro）。缺失时 skill 下载回退内置模板，不阻断。
    SKILLS_ROOT = os.environ.get(
        'AGENT_SKILLS_ROOT', os.path.join(_PROJECT_DIR, 'skills'))
    # 本地音频上传临时存储路径（分片上传、合并、转码中间文件）
    AUDIO_STORAGE_PATH = os.environ.get(
        'AUDIO_STORAGE_PATH',
        os.path.join(os.environ.get('LOCAL_STORAGE_ROOT', './storage'), 'audios')
    )

    # WSGI 线程池上限（Werkzeug ThreadedWSGIServer monkey-patch）
    # 100 并发用户场景下，并发 HTTP 请求约 30-40，其余为 WebSocket 长连接
    # None = 使用默认值 40；可通过环境变量 WSGI_MAX_THREADS 覆盖
    WSGI_MAX_THREADS = int(os.environ.get('WSGI_MAX_THREADS', 40))

    # ===== 认证配置 =====
    # 认证模式: dev(本地OAuth) / prod(华为云OAuth) / off(无认证)
    AUTH_MODE = os.environ.get('AUTH_MODE', 'off')

    # 自助注册开关（INT-51）：关闭后 POST /api/v1/auth/register 返回 403
    AUTH_REGISTRATION_ENABLED = os.environ.get(
        'AUTH_REGISTRATION_ENABLED', 'true').strip().lower() in (
        '1', 'true', 'yes', 'on')

    # OAuth state 防伪签名有效期（秒）：授权跳转到回调的最长间隔
    OAUTH_STATE_TTL_SECONDS = int(os.environ.get('OAUTH_STATE_TTL_SECONDS', '600'))

    # OAuth 绑定票据有效期（秒）：intent=bind 回调回前端票据的完成窗口（INT-147）
    OAUTH_BIND_TICKET_TTL_SECONDS = int(
        os.environ.get('OAUTH_BIND_TICKET_TTL_SECONDS', '300'))

    # ===== 登录密码 RSA 加密传输（INT-147 对齐旧库安全基线）=====
    # false 时 /auth/login、/auth/register 接受明文 password 字段（灰度回退）
    AUTH_PASSWORD_ENCRYPTION_ENABLED = os.environ.get(
        'AUTH_PASSWORD_ENCRYPTION_ENABLED', 'true').strip().lower() in (
        '1', 'true', 'yes', 'on')
    # RSA 私钥 PEM 持久化路径（不存在时自动生成；务必纳入备份）
    AUTH_RSA_KEY_PATH = os.environ.get(
        'AUTH_RSA_KEY_PATH',
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))),
            'data', 'auth_key.pem'))
    # 降级 RSA 私钥路径（INT-245：非安全上下文 http+IP 前端 WebCrypto
    # 不可用 → jsencrypt PKCS1v15；与主密钥成对独立，kid 即算法绑定）
    AUTH_RSA_FALLBACK_KEY_PATH = os.environ.get(
        'AUTH_RSA_FALLBACK_KEY_PATH',
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))),
            'data', 'auth_key_fallback.pem'))

    # ===== 上下文根 / 子路径部署 =====
    # 空 = 根路径部署（默认）；/agent = 平台挂在该前缀下。外层 nginx 剥离
    # 前缀后转发，本配置只用于生成对外链接（OAuth 跳转、分享、skill 包地址等）。
    BASE_PATH = configured_base_path()

    # 自定义 OAuth 提供方回调基址（authorize redirect_uri 由它 + slug 拼接）
    # 留空时回落缺省值；前缀由 BASE_PATH 统一补齐（见 oauth_bp._frontend_base）。
    OAUTH_REDIRECT_BASE = os.environ.get(
        'OAUTH_REDIRECT_BASE') or 'http://localhost:8000'

    # 用户管理建号 / 改资料带密码的长度边界（INT-1590）：admin 入口显式
    # 8–128 位。这是「用户管理」产品面的契约，与自助注册
    # （AUTH_PASSWORD_MIN_LENGTH 默认 6，见 doc/UX设计规范/12_登录与错误页.md）
    # 和自助改密（同 6，13_个人中心.md）不是同一入口，不共用、不统一。
    AUTH_USER_ADMIN_PASSWORD_MIN_LENGTH = int(os.environ.get(
        'AUTH_USER_ADMIN_PASSWORD_MIN_LENGTH', '8'))
    AUTH_PASSWORD_MAX_LENGTH = int(os.environ.get(
        'AUTH_PASSWORD_MAX_LENGTH', '128'))

    # JWT 配置
    JWT_SECRET = os.environ.get('JWT_SECRET', 'dev-secret-change-in-production')
    JWT_EXPIRE_HOURS = int(os.environ.get('JWT_EXPIRE_HOURS', '24'))
    JWT_ALGORITHM = os.environ.get('JWT_ALGORITHM', 'HS256')
    # 会话最长有效期（小时）：/auth/refresh 可续期但不超过自首次登录起的该上限，
    # 防止 refresh 无限续期（SEC-02）。
    JWT_REFRESH_MAX_HOURS = int(os.environ.get('JWT_REFRESH_MAX_HOURS', '168'))

    # CORS 来源白名单（SEC-09）：逗号分隔，显式配置；默认空 = 不下发跨域头
    # （前端经 nginx / dev server 同源代理访问网关，无需跨域；禁止 * + credentials）。
    CORS_ALLOW_ORIGINS = tuple(
        origin.strip()
        for origin in os.environ.get('CORS_ALLOW_ORIGINS', '').split(',')
        if origin.strip()
    )

    # OAuth Discovery 外呼安全（SEC-04）：默认拒绝内网/回环/保留地址；
    # 仅测试/受控内部 IdP 可显式置 true（或使用 OAUTH_DISCOVERY_ALLOWED_HOSTS）。
    OAUTH_DISCOVERY_ALLOW_PRIVATE = os.environ.get(
        'OAUTH_DISCOVERY_ALLOW_PRIVATE', 'false').strip().lower() in (
        '1', 'true', 'yes', 'on')
    OAUTH_DISCOVERY_ALLOWED_HOSTS = tuple(
        h.strip() for h in os.environ.get(
            'OAUTH_DISCOVERY_ALLOWED_HOSTS', '').split(',') if h.strip()
    )

    # 权限实时化（JWT 请求 → auth_service 当前权限）：
    # 缓存秒数（0=关闭实时化，回退 JWT 快照，供回滚）；RPC 超时秒数。
    # 权限变更入口会主动清缓存，正常路径无需等待 TTL。
    AUTH_PERMISSION_CACHE_TTL_SECONDS = int(os.environ.get(
        'AUTH_PERMISSION_CACHE_TTL_SECONDS', '10'))
    AUTH_PERMISSION_RPC_TIMEOUT_SECONDS = int(os.environ.get(
        'AUTH_PERMISSION_RPC_TIMEOUT_SECONDS', '3'))

    # ===== 通用接口限流（令牌桶，见 api_gateway/rate_limit.py）=====
    # 默认开启；压测/排障可用 RATE_LIMIT_ENABLED=false 整体关闭。
    RATE_LIMIT_ENABLED = os.environ.get(
        'RATE_LIMIT_ENABLED', 'true').strip().lower() in (
        '1', 'true', 'yes', 'on')
    # 身份桶（Bearer token 哈希；匿名回退 IP）默认阈值：N req/s + 突发容量
    RATE_LIMIT_DEFAULT_RATE = float(os.environ.get(
        'RATE_LIMIT_DEFAULT_RATE', '50'))
    RATE_LIMIT_DEFAULT_BURST = int(os.environ.get(
        'RATE_LIMIT_DEFAULT_BURST', '100'))
    # 客户端 IP 聚合桶阈值（防同一来源换 token 绕过）
    RATE_LIMIT_IP_RATE = float(os.environ.get(
        'RATE_LIMIT_IP_RATE', '150'))
    RATE_LIMIT_IP_BURST = int(os.environ.get(
        'RATE_LIMIT_IP_BURST', '300'))
    # 豁免路径（逗号分隔；空 = 使用代码内默认集合：health/docs/认证入口等）。
    # 注意：非空自定义值会整体替换默认豁免集（不是追加），需要保留默认项时请
    # 把完整列表一并写入。
    RATE_LIMIT_EXEMPT_PREFIXES = tuple(
        p.strip() for p in os.environ.get(
            'RATE_LIMIT_EXEMPT_PREFIXES', '').split(',') if p.strip()
    ) or (
        '/health', '/docs', '/openapi.json', '/redoc', '/socket.io',
        '/api/v1/auth/login', '/api/v1/auth/register', '/api/v1/auth/refresh',
        '/api/v1/auth/encryption-key', '/api/v1/auth/mode',
        '/api/v1/auth/callback', '/api/v1/sse',
    )
    # 接口分组规则（JSON 数组：[{"method":"GET","prefix":"/api/v1/reports","rate":20,"burst":40}]）
    RATE_LIMIT_RULES = ()
    # 反代场景按 X-Forwarded-For **最右侧**（最近可信跳）取客户端 IP（默认关，
    # 防伪造）。生产（Docker/nginx 反代）必须置 true 且配合 nginx 以
    # `proxy_set_header X-Forwarded-For $remote_addr` 覆盖客户端自带值；
    # 若为 false，网关看到的都是 nginx 容器 IP，登录失败限流会退化为账号级
    # 全局锁定（知道用户名即可 60s 内 5 次错密码锁号，存在 DoS 风险）。
    RATE_LIMIT_TRUST_FORWARDED_FOR = os.environ.get(
        'RATE_LIMIT_TRUST_FORWARDED_FOR', 'false').strip().lower() in (
        '1', 'true', 'yes', 'on')
    # 是否读取系统选项 security.rate_limit（库内关闭即整体放行）
    RATE_LIMIT_HONOR_SYSTEM_OPTION = os.environ.get(
        'RATE_LIMIT_HONOR_SYSTEM_OPTION', 'true').strip().lower() in (
        '1', 'true', 'yes', 'on')
    RATE_LIMIT_SYSTEM_OPTION_TTL_SECONDS = float(os.environ.get(
        'RATE_LIMIT_SYSTEM_OPTION_TTL_SECONDS', '10'))

    # ===== 登录失败限流（按「账号 + 客户端 IP」失败计数，见 api_gateway/rate_limit.py）=====
    # 默认开启：同一账号 + IP 在 AUTH_LOGIN_FAILURE_WINDOW_SECONDS 秒内累计
    # AUTH_LOGIN_FAILURE_MAX_ATTEMPTS 次登录失败（密码错误/禁用/加密载荷无效等，
    # 加密载荷无效计入失败）后临时锁定 AUTH_LOGIN_FAILURE_LOCKOUT_SECONDS 秒。
    # 语义：第 N 次失败仍返回原认证失败响应（401/403，本次完成计数并写入锁定），
    # 第 N+1 次请求起返回 429 + Retry-After；成功登录清零。
    # 账号维度优先按解析后的规范账号（user_id）归并，用户名/邮箱/工号别名共享
    # 计数；解析不到（不存在用户等）回退 lower(identifier)。
    # 置 AUTH_LOGIN_FAILURE_LIMIT_ENABLED=false 关闭。
    # 与通用接口限流 RATE_LIMIT_ENABLED 独立；refresh/OAuth 回调等路径不计数。
    # 多副本口径：当前为进程内计数，适用于单副本/本机 dev；多副本 prod 时各副本
    # 独立计数，后续可切换 Redis/共享存储实现跨副本统一计数。
    AUTH_LOGIN_FAILURE_LIMIT_ENABLED = os.environ.get(
        'AUTH_LOGIN_FAILURE_LIMIT_ENABLED', 'true').strip().lower() in (
        '1', 'true', 'yes', 'on')
    AUTH_LOGIN_FAILURE_MAX_ATTEMPTS = int(os.environ.get(
        'AUTH_LOGIN_FAILURE_MAX_ATTEMPTS', '5'))
    AUTH_LOGIN_FAILURE_WINDOW_SECONDS = float(os.environ.get(
        'AUTH_LOGIN_FAILURE_WINDOW_SECONDS', '60'))
    AUTH_LOGIN_FAILURE_LOCKOUT_SECONDS = float(os.environ.get(
        'AUTH_LOGIN_FAILURE_LOCKOUT_SECONDS', '60'))

    # 开发模式 - 本地 OAuth
    DEV_OAUTH_CLIENT_ID = os.environ.get('DEV_OAUTH_CLIENT_ID', 'local_dev_client')
    DEV_OAUTH_CLIENT_SECRET = os.environ.get('DEV_OAUTH_CLIENT_SECRET', 'local_dev_secret')
    DEV_OAUTH_REDIRECT_URI = os.environ.get(
        'DEV_OAUTH_REDIRECT_URI', 'http://localhost:8000/api/v1/auth/callback'
    )
    DEV_DEFAULT_USERNAME = os.environ.get('DEV_DEFAULT_USERNAME', 'admin')
    DEV_DEFAULT_PASSWORD = os.environ.get('DEV_DEFAULT_PASSWORD', 'admin123')
    DEV_DEFAULT_ROLE = os.environ.get('DEV_DEFAULT_ROLE', 'admin')

    # 生产模式 - 华为云 OAuth
    HW_OAUTH_CLIENT_ID = os.environ.get('HW_OAUTH_CLIENT_ID', '')
    HW_OAUTH_CLIENT_SECRET = os.environ.get('HW_OAUTH_CLIENT_SECRET', '')
    HW_OAUTH_REDIRECT_URI = os.environ.get(
        'HW_OAUTH_REDIRECT_URI', 'http://localhost:8000/api/v1/auth/callback'
    )
    HW_OAUTH_AUTHORIZE_URL = os.environ.get(
        'HW_OAUTH_AUTHORIZE_URL', 'https://oauth.huaweicloud.com/oauth2/authorize'
    )
    HW_OAUTH_TOKEN_URL = os.environ.get(
        'HW_OAUTH_TOKEN_URL', 'https://oauth.huaweicloud.com/oauth2/token'
    )
    HW_OAUTH_USERINFO_URL = os.environ.get(
        'HW_OAUTH_USERINFO_URL', 'https://oauth.huaweicloud.com/oauth2/userinfo'
    )

    # ===== 报告分享（INT-971）=====
    # 分享链接拼接用公开 origin（请求 base URL 不可用时回退；
    # 形态与前端路由 /report/:reportId?share= 一致）
    PUBLIC_ORIGIN = os.environ.get('PUBLIC_ORIGIN') or 'http://localhost:5000'

    # ===== MCP 自转发基址（INT-1150）=====
    # MCP tools/call 把调用转发回网关自身 REST 端点时使用的内部基址。
    # 必须服务端配置，不得跟随客户端 Host 头 —— 已认证调用者把网关当跳板
    # 向内网任意地址发注册表内工具路径请求属认证 SSRF（审计打回 P2）。
    # 空 = 回退网关自身监听地址 http://127.0.0.1:{PORT}；部署在反向代理/
    # 容器网络后如需显式指定内部入口，设 MCP_SELF_FORWARD_BASE
    # （如 http://api_gateway:5000）。
    MCP_SELF_FORWARD_BASE = os.environ.get('MCP_SELF_FORWARD_BASE', '')

    # ===== Agent 运行底座代理（INT-2451）=====
    # 网关只做鉴权 / 租户 / 审计后转发，Agent Loop 在 agent_service。
    # 部署编排（compose）由 M0-06 负责；此处缺省指向同机端口。
    AGENT_SERVICE_URL = os.environ.get(
        'AGENT_SERVICE_URL', f'http://127.0.0.1:{AGENT_SERVICE_HTTP_PORT}')
    AGENT_SERVICE_TIMEOUT_SECONDS = float(
        os.environ.get('AGENT_SERVICE_TIMEOUT_SECONDS', '30'))
    # LLM 分析查询代理：网关只做鉴权后的透明转发
    ANALYSIS_SERVICE_URL = os.environ.get(
        'ANALYSIS_SERVICE_URL', 'http://127.0.0.1:5012').rstrip('/')
    ANALYSIS_SERVICE_TIMEOUT_SECONDS = float(
        os.environ.get('ANALYSIS_SERVICE_TIMEOUT_SECONDS', '30'))
    # SSE 连接读超时（秒）；0 = 不设读超时（长连接）。连接超时单独限制。
    AGENT_SERVICE_SSE_READ_TIMEOUT_SECONDS = float(
        os.environ.get('AGENT_SERVICE_SSE_READ_TIMEOUT_SECONDS', '0'))
    AGENT_DEFAULT_TENANT_ID = os.environ.get('AGENT_DEFAULT_TENANT_ID', 'default')

    # INT-2456：Agent 总开关（方案 07 §13-1 / 03 §7「AGENT_ENABLED=false」）。
    # 默认关闭。关闭时 /api/v1/agent 的会话 / Run / 事件 / 审批 / provider
    # 接口返回 503 + code=AGENT_DISABLED，**不转发**到 agent_service；任务、
    # 用例、报告等人工流程不经过这些路由，完全不受影响。agent_service 不发布
    # 宿主端口，网关是该开关的唯一执行点（不写第二套口径）。
    # 按调用时环境求值而非进程初始化时冻结：灰度切换与测试注入都以即时值为准。
    @classmethod
    def agent_enabled(cls) -> bool:
        return os.environ.get('AGENT_ENABLED', 'false').strip().lower() in (
            '1', 'true', 'yes', 'on')

    # INT-2478：总闸之上的灰度白名单（方案 07 §13-1 / 08 运维手册 §1）。
    # 只做「总闸开启后谁可以用」，不新增开关名；两个都为空 = 全员放行
    # （向后兼容现役 AGENT_ENABLED=true 的部署）。判定逻辑统一在
    # shared/agent_access.py，网关按调用时环境求值，改配置后无需重启
    # （容器内 env 仍是启动时快照，真实切换按 env 重启目标服务）。
    @classmethod
    def agent_gray_tenants(cls) -> frozenset:
        return parse_gray_values(
            os.environ.get(ENV_AGENT_GRAY_TENANTS))

    @classmethod
    def agent_gray_users(cls) -> frozenset:
        return parse_gray_values(os.environ.get(ENV_AGENT_GRAY_USERS))

    # ===== 报告对比（INT-1406）=====
    # 跨任务大结果集同步聚合的 GenerateCompareReport gRPC 调用显式超时（秒）。
    # 客户端默认 deadline 为 60s（GRPC_CLIENT_DEADLINE_SECONDS），跨任务大结果集
    # 同步聚合实测 >60s → DEADLINE_EXCEEDED → 网关 400；此配置显式放宽该调用。
    GRPC_REPORT_COMPARE_TIMEOUT_SECONDS: int = _get_int(
        'GRPC_REPORT_COMPARE_TIMEOUT_SECONDS', 600)

    # ===== 用例平均值聚合（报告分组/标签筛选）=====
    # 大任务（数百条用例）需逐条取维度原始响应（REPORT_DIM_RESULT_BODY_CHUNK_SIZE
    # 保守为 1，串行 RPC），实测 >60s → DEADLINE_EXCEEDED → 网关 400；
    # 与对比报告同因，此处显式放宽该调用。
    GRPC_REPORT_CASE_AVERAGES_TIMEOUT_SECONDS: int = _get_int(
        'GRPC_REPORT_CASE_AVERAGES_TIMEOUT_SECONDS', 300)

    @classmethod
    def validate(cls):
        """启动校验必填项 + AUTH_MODE 枚举合法性（INT-180：非法取值启动即自曝，
        杜绝拼错的模式静默落入 JWT 强制态）"""
        super().validate()
        from shared.constants.auth_mode import normalize_auth_mode
        from shared.infrastructure.config import ConfigValidationError
        try:
            mode = normalize_auth_mode(cls.AUTH_MODE)
        except ValueError as exc:
            raise ConfigValidationError(str(exc)) from exc
        # SEC-12：生产模式禁止公开缺省/占位 JWT_SECRET，缺失或过弱启动即失败
        if mode == 'prod':
            secret = (cls.JWT_SECRET or '').strip()
            weak_secrets = {
                'dev-secret-change-in-production',
                'change-me-to-a-random-secret',
                'change-me',
                'secret',
            }
            if (not secret or secret in weak_secrets or len(secret) < 32
                    or secret.lower() in {s.lower() for s in weak_secrets}):
                raise ConfigValidationError(
                    'AUTH_MODE=prod 时 JWT_SECRET 必须显式配置为长度不少于 '
                    '32 的随机强密钥（禁止使用公开缺省值）')


# 兼容旧代码中的 GatewayConfig 引用
GatewayConfig = Config
