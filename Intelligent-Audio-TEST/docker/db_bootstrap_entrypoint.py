# -*- coding: utf-8 -*-
"""INT-272：数据库结构引导 job 入口（compose db_bootstrap 服务 CMD）。

执行 scripts/migrations/README.md 全新库初始化链（全脚本幂等）：
    1. create_all_tables.py            —— 69 表建表（Base.metadata.create_all）
    2. 202608 结构基线 + 审计列 + RBAC 种子
    3. 202609 结构列 + 种子
    4. 202610 结构迁移 + dev 引导用户种子
    （数据回填/清洗类脚本不在引导链内：仅对存量数据有意义，全新库为 no-op）

任一步非零退出即整体失败 —— compose 以 service_completed_successfully 门控
后端服务启动，未引导完成的库不会被业务服务连接。

种子/迁移脚本以子进程运行（与 README 手工口径 1:1，脚本各自处理幂等与输出）；
连接串统一经 DATABASE_URI 环境变量注入（compose 设置）。

档位（``DB_BOOTSTRAP_PROFILE``）：
    - ``dev``（默认）：跑完整引导链（含 seed / 数据迁移），用于开发与演示环境；
    - ``prod``：**只跑结构 DDL**（``PROD_DDL_SCRIPTS`` 白名单，默认拒绝），
      seed / 数据迁移全部跳过——生产库的算法参数、评估参数、设备参数与映射
      是金标，不允许被迁移脚本改写。生产形态也可整体关闭 bootstrap
      （见 ``docker-compose.simprod.yml`` 的 ``command: ["true"]``），由变更
      窗口单独执行本入口的 prod 档。

INT-1652（DDL 锁预算）：本入口给每个子进程注入 PGOPTIONS，让它们建立的**每一条**
数据库连接（psycopg2 与 SQLAlchemy/psycopg2 底层同是 libpq）在会话级带上：
    lock_timeout                       —— DDL 等锁上限（默认 5s），不再无限等
    statement_timeout                  —— 单条语句上限（默认 300s）
    idle_in_transaction_session_timeout —— 会话在事务里空转上限（默认 60s）
外加 application_name=db_bootstrap（失败时据此只清理本 job 自己的孤儿后端）。
任一步失败 / 超时：打印锁诊断（持锁者 pid + 表名）、清理本 job 的 idle in
transaction 后端，并以非零码退出 —— 迁移进程或容器消失后不会留下占着
ACCESS EXCLUSIVE 锁队列头部的孤儿 Postgres 后端（2026-10-23 事故形态）。
"""
import os
import subprocess
import sys

SCRIPTS = os.environ.get('BOOTSTRAP_SCRIPTS_DIR', '/opt/scripts')
APP_ROOT = os.environ.get('BOOTSTRAP_APP_ROOT', '/app')

# ===== INT-1652：DDL 锁预算 =====
# 事故：db_bootstrap 的 ALTER TABLE 需要 ACCESS EXCLUSIVE，被应用层 idle in
# transaction 一挡就无限等待；发起它的 run 容器被删后 Postgres 后端不退出，
# 永久占住锁队列头部，把整张表的读写全部堵死（/algorithm/* 全站 40s+ → 60s 超时）。
# 没有 lock_timeout 就没有任何自愈可能，故这三个上限是硬性预算（可用环境变量覆盖）。
BOOTSTRAP_APP_NAME = 'db_bootstrap'
DEFAULT_LOCK_TIMEOUT_MS = 5000
DEFAULT_STATEMENT_TIMEOUT_MS = 300000
DEFAULT_IDLE_IN_TX_TIMEOUT_MS = 60000
# 单步进程级兜底：statement_timeout 之外仍有 Python 层死循环 / 交互提示卡住等
# 不受 SQL 超时约束的等待，超时即 kill 该步并按失败收口（不留孤儿进程/后端）。
DEFAULT_STEP_TIMEOUT_SECONDS = 900


def _int_env(name, default):
    """读取正整数环境变量，非法值回落默认（预算类配置不接受 0/负数）。"""
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == '':
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        print(f"[BOOTSTRAP] [WARN] 环境变量 {name}={raw!r} 非法，回落默认 {default}", flush=True)
        return default
    if value <= 0:
        print(f"[BOOTSTRAP] [WARN] 环境变量 {name}={raw!r} 非正数，回落默认 {default}", flush=True)
        return default
    return value


def lock_budget():
    """本次引导的锁预算（毫秒 / 秒），环境变量可覆盖以便大库放宽。"""
    return {
        'lock_timeout_ms': _int_env('DB_BOOTSTRAP_LOCK_TIMEOUT_MS', DEFAULT_LOCK_TIMEOUT_MS),
        'statement_timeout_ms': _int_env('DB_BOOTSTRAP_STATEMENT_TIMEOUT_MS',
                                         DEFAULT_STATEMENT_TIMEOUT_MS),
        'idle_in_tx_timeout_ms': _int_env('DB_BOOTSTRAP_IDLE_IN_TX_TIMEOUT_MS',
                                          DEFAULT_IDLE_IN_TX_TIMEOUT_MS),
        'step_timeout_s': _int_env('DB_BOOTSTRAP_STEP_TIMEOUT_SECONDS',
                                   DEFAULT_STEP_TIMEOUT_SECONDS),
    }


def build_pgoptions(budget):
    """把锁预算编成 libpq 的 PGOPTIONS 串（会话级 SET 的等价物）。"""
    return (
        f'-c lock_timeout={budget["lock_timeout_ms"]} '
        f'-c statement_timeout={budget["statement_timeout_ms"]} '
        f'-c idle_in_transaction_session_timeout={budget["idle_in_tx_timeout_ms"]}'
    )

# 引导链：按 scripts/migrations/README.md「执行顺序总览」精选结构/种子项。
# 排除项（数据回填/清洗/一次性修复）：backfill_*、cleanup_*、
# drop_task_type_and_testcase_test_type（破坏性收尾，全新库无此列）、
# fix_audio_tags_types（历史临时脚本遗留 + 硬编码连接串）、
# fix_partial_unique_indexes（可选项，沿用运行库现状）。
# （add_laboratory_tables 已于 INT-537 纳入：实验室扩展随 ① 落地，全新库须建表）
BOOTSTRAP_STEPS = [
    # ① 初始建表（69 表）
    ('python', 'scripts/create_all_tables.py'),
    # ①.1 数据可见性基座列（INT-423）：10 张资源表补 visibility（默认 shared）+
    #     复合索引。全新库由 create_all 带出（本步全 SKIP）；建库早于 INT-423 的
    #     存量库必须在本步补齐——否则 ② 的 (created_by_user_id, visibility)
    #     索引会因列不存在直接失败（2026-11-02 生产副本演练实测）。
    ('python', 'scripts/migrations/202610/add_visibility_columns_int423.py'),
    # ② 结构基线：删 FK（应用层管理引用完整性）+ 软删除/审计列 + 索引
    ('python', 'scripts/migrations/202608/remove_foreign_keys_and_soft_delete.py'),
    # ③ 审计/软删除列兜底（逐表对齐 ORM 元数据）
    ('python', 'scripts/migrations/202608/add_audit_columns.py'),
    # ③.1~③.6 存量库结构补齐（create_all 只建缺失表、不给已有表补列）：
    #     2026-11-02 生产副本演练用 ORM 元数据做结构 diff，查出 19 列缺口
    #     （新代码一读就 UndefinedColumn）。这些脚本全是幂等 DDL，全新库为
    #     全 SKIP，因此 dev / prod 两档都必须执行。
    #     用户名展示列
    ('python', 'scripts/migrations/202610/add_users_display_name.py'),
    #     被测 API 网络代理两列（INT-839）
    ('python', 'scripts/migrations/202610/add_api_proxy_columns.py'),
    #     评估域软删操作人列（INT-841：categories / dimensions）
    ('python', 'scripts/migrations/202610/add_evaluation_deleted_by_int841.py'),
    #     标签域软删操作人列（INT-840：tags / tag_categories / test_case_groups）
    ('python', 'scripts/migrations/202610/add_tag_operator_columns_int840.py'),
    #     评估策略实体 + test_cases.strategy_id / strategy_overrides（INT-590）
    ('python', 'scripts/migrations/202610/add_evaluation_strategies_int590.py'),
    #     人工复核：test_result_reviews 表 + test_results 复核/剔除列 +
    #     report_summaries.review_count（INT-340）
    ('python', 'scripts/migrations/202610/add_test_result_reviews_int340.py'),
    #     结果排除标记三列（INT-305：excluded / excluded_by_user_id / excluded_at）
    ('python', 'scripts/migrations/202610/add_result_excluded_columns_int305.py'),
    # ④ 重新评估列
    ('python', 'scripts/migrations/202608/add_reevaluated_at.py'),
    # ④.1 实验室扩展：laboratories 主表 + task_laboratory_relations + 各表 lab_id 列
    #     （INT-493/INT-537 拆分①；脚本幂等，全步骤 CREATE IF NOT EXISTS / 列存在跳过）
    ('python', 'scripts/migrations/202608/add_laboratory_tables.py'),
    # ⑦ RBAC 种子（权限点 + 5 角色，含 INT-537 lab:* 三码）——
    #     必须排在 ⑫ add_timestamp_db_defaults 之后：存量库的 permissions/roles
    #     没有 DB 级 created_at 默认值，脚本的 INSERT 只写 name/description，
    #     早跑会 NotNullViolation（2026-11-03 干净副本实测）。
    # ⑧ 评估阈值列
    ('python', 'scripts/migrations/202609/add_pass_threshold_to_eval_params.py'),
    # ⑨ 用例级设备路由列
    ('python', 'scripts/migrations/202609/add_task_case_device_type.py'),
    # ⑩ 已发布任务表 + 日常任务追溯字段
    ('python', 'scripts/migrations/202609/add_published_tasks.py'),
    # 维度列扩展（dimension seeds 的前置：sort_order / agg_denominator /
    # exclude_rounds 为 fresh create_all 库缺失的列；worker_instance_id 为
    # test_results 执行实例列）
    ('python', 'scripts/migrations/202609/add_dimension_sort_order.py'),
    ('python', 'scripts/migrations/202609/add_agg_denominator_column.py'),
    ('python', 'scripts/migrations/202609/add_exclude_rounds_column.py'),
    ('python', 'scripts/migrations/202609/add_worker_instance_id.py'),
    # 维度种子（评估域金标；seed_voice_llm 为 ㉓㉔㉕ 前置）
    ('python', 'scripts/migrations/202609/seed_voice_llm.py'),
    ('python', 'scripts/migrations/202609/seed_interruption_dimensions.py'),
    ('python', 'scripts/migrations/202609/seed_noise_latency.py'),
    ('python', 'scripts/migrations/202609/seed_reject_judge.py'),
    ('python', 'scripts/migrations/202609/seed_non_interactive_latency.py'),
    ('python', 'scripts/migrations/202609/seed_xiaoyi_dimensions.py'),
    ('python', 'scripts/migrations/202609/seed_env_sound_judge.py'),
    # ⑫ 时间戳列 DB 级 DEFAULT（INT-47；create_all 新库为 no-op）
    ('python', 'scripts/migrations/202610/add_timestamp_db_defaults.py'),
    # ⑦（续）RBAC 种子：依赖 ⑫ 已补齐 permissions/roles 的 created_at 默认值；
    #     必须早于 fix_users_schema_drift（后者依赖 roles 才能种子引导管理员）。
    ('python', 'scripts/migrations/202608/seed_rbac.py'),
    # ⑬ Benchmark 排行 4 表 + 指标映射种子（INT-27）
    ('python', 'scripts/migrations/202610/add_benchmark_tables.py'),
    # ⑬.1 system_options 表 + 11 条默认 KV（INT-620）：全新库 create_all 只建表、
    #      不写种子行；存量库（生产副本实测 0 行）缺默认值 → 页面设置项为空。
    #      幂等（表存在即 SKIP、键存在即 SKIP）。
    ('python', 'scripts/migrations/202610/add_system_options_table.py'),
    # ⑯ INT-88 残留约束修复（FK / 唯一约束 / 缺失索引）
    ('python', 'scripts/migrations/202610/fix_leftover_foreign_keys_and_indexes.py'),
    # ⑰-⑲ apis 列扩展（RMS-SPL 映射 / output_types / device adapter 三列）
    ('python', 'scripts/migrations/202610/add_api_rms_spl_mappings.py'),
    ('python', 'scripts/migrations/202610/add_api_output_types.py'),
    ('python', 'scripts/migrations/202610/add_api_device_adapter_columns.py'),
    # ㉑ users schema 漂移收敛 + dev 引导用户种子（INT-156）
    ('python', 'scripts/migrations/202610/fix_users_schema_drift.py', '--apply'),
    # ㉑-1 users 邮箱唯一口径（INT-84）：空邮箱归一 NULL + 删历史 users_email_key +
    #      建部分唯一索引 uq_users_email（仅非空 email 唯一）。存量库缺该索引时
    #      邮箱可重复注册。脚本默认 dry-run，引导链必须带 --apply。
    ('python', 'scripts/migrations/202610/fix_users_email_unique.py', '--apply'),
    # ㉒ user_oauth_bindings 表（全新库 create_all 已含，执行为全 SKIP）
    ('python', 'scripts/migrations/202610/add_user_oauth_bindings.py'),
    # INT-1140 access_tokens 表（Access Token + skill/MCP 鉴权令牌；全新库 create_all 已含，执行为全 SKIP）
    ('python', 'scripts/migrations/202610/add_access_tokens_table.py'),
    # ㉓㉔㉕ INT-192 三族维度种子（依赖 seed_voice_llm）
    ('python', 'scripts/migrations/202610/seed_turn_eval.py'),
    ('python', 'scripts/migrations/202610/seed_env_judge.py'),
    ('python', 'scripts/migrations/202610/seed_interruption_v2.py'),
    # INT-299 CUD 操作人列（幂等兜底）
    ('python', 'scripts/migrations/202610/add_operator_columns_int299.py'),
    # INT-141 收藏表 + 删除操作人列
    ('python', 'scripts/migrations/202610/add_trash_operator_and_favorites.py'),
    # published_tasks 算法类型列（INT-303 追溯）
    ('python', 'scripts/migrations/202610/add_published_task_type_algorithm_type.py'),
    # 自定义 OAuth 提供方种子（INT-147 数据行形态）
    ('python', 'scripts/migrations/202610/seed_custom_oauth_providers.py'),
    # ㉘ task_case_relations (task, case, 路由) 唯一索引（INT-604；建索引前先查重）
    ('python', 'scripts/migrations/202610/add_uq_task_case_route_int604.py'),
    # ㊴ report_export_records 报告导出历史表（INT-1555；INT-1609 补迁移守卫）：
    #     create_all 只建缺失的表，建库早于 INT-1555 的存量库在引导链里建表自愈；
    #     脚本幂等（表/索引存在即 SKIP），全新库为全 SKIP。
    ('python', 'scripts/migrations/202610/add_report_export_records_int1555.py'),
    # ㊵ transfer_records / transfer_chunks 传输代理两表（INT-1623）：
    #     create_all_tables.py 此前漏导 transfer_agent 的 PO，这两张表只靠
    #     transfer_agent 启动时自建；本次已收口模型全集（89 表），本步为建库早于
    #     该模块的存量库兜底建表 + 索引 + 唯一约束。脚本幂等（表/索引/约束存在
    #     即 SKIP），全新库为全 SKIP。
    ('python', 'scripts/migrations/202610/add_transfer_agent_tables_int1623.py'),
    # ㊶ device_status_events 补设备类型列 device_kind（INT-1679）：
    #     播放设备控制事件与测试设备事件 id 空间重叠，查询侧按 device_kind='test'
    #     过滤（契约 §1.2）。create_all 只建缺失的表、不给存量表补列，建库早于本卡
    #     的存量库在引导链里自愈；回填只命中 detail.operation ∈ 三个播放控制动作。
    #     脚本幂等（列存在即 SKIP、回填按值比对），全新库为全 SKIP；默认 dry-run，
    #     引导链必须带 --apply。
    ('python', 'scripts/migrations/202610/add_device_kind_int1679.py', '--apply'),
    # ㊷ test_results 结果类型列（INT-1510 §8.2.3）：create_all 只建缺失的表、
    #     不给存量表补列；候选/树接口的 result_type 改 DB-first（请求路径零 OSS
    #     往返）依赖该列。脚本幂等（列存在即 SKIP、回填按值比对，只读 DB 轻量
    #     JSON 不回源对象存储），全新库为全 SKIP；默认 dry-run，引导链须 --apply。
    ('python', 'scripts/migrations/202610/add_test_result_result_type_int1510.py', '--apply'),
    # ㊷-2 test_results.result_type 按执行通道回填（api / e2e）：写入链路此前未透传
    #     结果类型导致存量全 NULL（全部落「结果类型待补充」桶）。幂等（只写 NULL/空串），
    #     全新库为全 SKIP；默认 dry-run，引导链须 --apply。
    ('python', 'scripts/migrations/202610/backfill_result_type_channel_20261029.py', '--apply'),
    # ㊸-1 apis 协议 × 流式性两列（INT-1799 / B0 裁定）：create_all 只建缺失的表、
    #     不给存量表补列。步骤固定为 加两列 → 按 device_type 回填（http_api→
    #     http/false，websocket_api→websocket/true，非法或与 meta.protocol 冲突即
    #     中止并列 id）→ 收紧 NOT NULL/默认 → 删除 apis.meta 的 protocol 键。
    #     脚本幂等（列已 NOT NULL 即 SKIP、回填按值比对、meta 无键即跳过），
    #     全新库为全 SKIP。**必须排在 INT-1741 统计兜底之前**（那步是引导链末步，
    #     tests 有守护用例）。默认 dry-run，引导链须带 --apply。
    ('python', 'scripts/migrations/202610/add_api_protocol_streaming_int1798.py', '--apply'),
    # ㊸ apis.meta.protocol 存量取值归一化（INT-1770）：前端写真 http/https/ws/wss，
    #     适配器维度枚举只认 http/websocket/realtime/any，旧值在建任务时抛
    #     ValueError。代码侧已按映射兜底（只读兼容），本步把存量值回写标准词表；
    #     只命中 protocol ∈ {https, ws, wss} 的行，脚本幂等（归一后再次执行 0 行），
    #     全新库为 0 行；默认 dry-run，引导链须 --apply。
    #     注（INT-1799）：本卡的 ㊸-1 已把 apis.meta.protocol 整键删除，本步对存量库
    #     恒为空转（命中 0 行），保留只为历史引导链编号稳定、不动 INT-1827 已排定的
    #     ㊸~㊽ 顺序。
    ('python', 'scripts/migrations/202610/normalize_api_meta_protocol_int1770.py', '--apply'),
    # ㊹ pg_stat_statements 扩展（INT-1783 观测基线·档 0）：库侧建扩展是「存量库 /
    #     全新库都要自愈」的结构对象，create_all 只建表，故进引导链。扩展的共享内存
    #     依赖服务端启动参数 shared_preload_libraries（本卡落在 docker/docker-compose.yml
    #     的 postgres 服务），脚本只回读配置、不一致只 WARN 不阻断。幂等（扩展存在即
    #     SKIP），默认 dry-run，引导链必须带 --apply。
    ('python', 'scripts/migrations/202610/add_pg_stat_statements_int1783.py', '--apply'),
    # ㊺ algorithm_api_params 补输出字段取值路径列 field_path（INT-1747 / C2）：
    #     API 输出字段按 field_path 从厂商原始响应取嵌套值（data.events[0].text），
    #     为空保持「按 param_code 取顶层键」的存量行为。create_all 只建缺失的表、
    #     不给存量表补列，存量库（真实库 / 隔离库）缺该列时新镜像读声明表即
    #     UndefinedColumn。脚本幂等（列存在即 SKIP），全新库为全 SKIP。
    ('python', 'scripts/migrations/202610/add_api_param_field_path_int1747.py', '--apply'),
    # ㊻ api_id 作用域（INT-1751 第八节 / INT-1756 C6a）：algorithm_api_params /
    #     param_mappings 补 api_id 列并把两条旧唯一索引拆成「算法级 / API 级」
    #     各一条（统一 NULLS NOT DISTINCT）。create_all 只建缺失的表、不给存量表
    #     补列，存量库缺列时新镜像读参数即 UndefinedColumn；脚本幂等（列/索引存在
    #     即 SKIP）、默认 dry-run，引导链必须带 --apply（等锁超过 10s 抛 55P03 不吞）。
    ('python', 'scripts/migrations/202610/add_api_id_scope_int1751.py', '--apply'),
    # ㊼ data_transfer_source_maps 离线搬运映射表（INT-1760 / D0 A3-A4）：
    #     create_all 只建缺失的表，建库早于本卡的存量库（真实库 / 隔离库）在引导
    #     链里建表自愈，否则整包导入段 6 登记即 UndefinedTable。脚本幂等（表 /
    #     索引 / 唯一约束存在即 SKIP），全新库为全 SKIP。
    #     注：本步是建表 DDL，必须排在 ㊽ 的 ANALYZE 之前（INT-1741 口径：统计
    #     兜底在建表之后、且保持引导链末位），不要追加到末尾。
    ('python', 'scripts/migrations/202610/add_data_transfer_source_maps_int1760.py'),
    # ㊽-1 voice_llm 设备输出声明修正种子（INT-1748 / C3）：`rounds` 轮内子键的
    #     类型与音频路径归一改由 algorithm_device_params(direction=output) 解析
    #     （改造前取硬编码 DEVICE_FIELDS）。补 record_file=audio_file、user_wav /
    #     ai_wav 由 text 改 audio_file，否则历史结果的完整录音路径丢失、两个通道
    #     音频不做路径归一。脚本幂等（自然键已存在且类型正确即 SKIP、软删行恢复），
    #     默认 dry-run，引导链须 --apply。API 输出声明与 source='api' 映射归 INT-1746。
    ('python', 'scripts/migrations/202610/seed_voice_llm_device_output_int1748.py', '--apply'),
    # ㊽-2 冗余索引下线 + 废弃空表报告明细表（INT-1784）：索引有三个重建源（ORM 的
    #     Index(...) / Column(index=True)、本链里 202608/202610 的采索引脚本、存量库的
    #     历史索引），前两者已同步移除，本步兜底——按「索引名 + 定义」双匹配才 DROP，
    #     定义对不上（被人改过）或覆盖索引缺失时跳过并 WARN。report_detail_data 先确认
    #     to_regclass 存在且 0 行才 DROP TABLE。幂等（第二次执行全部 SKIP）。
    #     默认 dry-run，引导链必须带 --apply。
    ('python', 'scripts/migrations/202610/drop_redundant_indexes_int1784.py', '--apply'),
    # ㊽-3 Report Studio 文档来源类型（INT-1763 §6.2/§6.4）：create_all 只建缺失的表、
    #     不给存量表补列，建库早于本卡的存量库在引导链里自愈——补 source_type /
    #     parent_doc_id / source_file_path / source_format / source_file_size 五列，
    #     放开 documents 与 chart_specs 的 report_id 非空，建 idx_rs_doc_source_type /
    #     idx_rs_doc_parent 两个索引。脚本幂等（列/索引存在即 SKIP，DROP NOT NULL
    #     先查 is_nullable），全新库为全 SKIP；默认 dry-run，引导链必须带 --apply。
    #     须排在 ㊸ 统计兜底 ANALYZE 之前（该步固定为引导链末步，见
    #     test_int1741::test_bootstrap_step_is_last）。
    ('python', 'scripts/migrations/202610/alter_report_studio_sources.py', '--apply'),
    # ㊽-4 voice_llm 的 API 输出声明 + source='api' 评估映射种子（INT-1746 / C1，
    #     C0 裁定 1/3；本步在 INT-1875 补回——C1 交付分支有这个追加项，但集成
    #     合入 INT-1746/INT-1749 时整份取了 int-1749 侧的引导链，本步静默丢失，
    #     新环境跑完引导链 voice_llm 只剩 response_audio 一条输出声明）：
    #     ① algorithm_api_params 补 8 条 direction=output 声明（answer + C3 展示
    #        字段 session_id / round_count / total_latency / context_mode /
    #        history_count / error / rounds）。INT-1748（C3）删除执行侧硬编码
    #        7 字段后，展示字段清单只剩这份声明一个来源，缺 rounds 会让任务详情
    #        的轮次展开整段降级；② param_mappings 逐未删除的 llm_judge 维度补
    #        api.answer→answer，否则 API 用例走 llm_judge 维度时入参恒空。
    #     脚本幂等（自然键已存在即 SKIP），默认 dry-run，引导链必须带 --apply。
    #     依赖：必须在 ⑪ seed_voice_llm（Step 5 会 DELETE session_id 等会话协议
    #     字段）之后，否则补回的 session_id 会被它删掉。
    #     序号按 V9.7.31 现状顺延（㊸~㊽ 已由 INT-1827 重排，不复用旧号），物理位置
    #     落在 ㊽ ANALYZE 之前的末尾追加位；INT-1748 的设备输出声明种子合入后须排在
    #     本步之前（同为 voice_llm 声明种子，两步一起排在 ANALYZE 之前）。
    #     盲点：llm_judge 维度种子（202609/seed_llm_judge_dimension.py）不在引导链内，
    #     全新库 / 维度全部软删时 B 段插入 0 条，只补 A 段并提示（既有前置，非本步缺陷）。
    ('python', 'scripts/migrations/202610/seed_api_eval_mapping_int1746.py', '--apply'),
    # ㊽-5 test_result_dimensions 原始报文指针列（INT-1807 / C1）：补两组各五列
    #     （response / request 各自 uri + sha256 + bytes + content_type + created_at），
    #     为「报文按内容寻址搬进对象存储」做准备。create_all 只建缺失的表、不给存量表
    #     补列，建库早于本卡的存量库（真实库 / 隔离库）缺列时 C2 的读写路径即
    #     UndefinedColumn，故本步进引导链。**只加列**：应用读写路径不变，回填是独立
    #     运维脚本（scripts/migrations/202610/backfill_raw_payload_pointers_int1807.py，
    #     按设计不进引导链——主库要解压约 695MB TOAST，需限流并分次执行）。
    #     幂等（列存在即 SKIP，10 列合成一条 ALTER TABLE 只拿一次锁），全新库为全 SKIP；
    #     默认 dry-run，引导链必须带 --apply。须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202610/add_raw_payload_pointers_int1807.py', '--apply'),
    # ㊽-6 增量回导合并快照两表（INT-1762 D4）：evaluation_merge_snapshots /
    #     report_merge_snapshots。create_all 只建缺失的表，建库早于本卡的存量库
    #     （真实库 / 隔离库）缺这两张表 → 合并 RPC 首次调用即 UndefinedTable。
    #     脚本幂等（表/索引存在即 SKIP），全新库为全 SKIP；默认 dry-run，引导链
    #     必须带 --apply。序号按 V9.7.31 现状顺延（㊸~㊽ 已由 INT-1827 重排；㊽-5 已被
    #     INT-1807 指针列占用，本步取 ㊽-6 保持编号唯一），物理位置落在 ㊽ ANALYZE
    #     之前的末尾追加位（DDL 步骤一律排在 ANALYZE 前）。
    ('python', 'scripts/migrations/202610/add_merge_snapshots_int1762.py', '--apply'),
    # ㊽-7 report_case_snapshots 表 + report_cases 4 个指针列（INT-1994 / 档4 R1）：
    #     create_all 只建缺失的表、不给存量表补列，建库早于本卡的存量库（真实库 /
    #     隔离库）缺表缺列 → 快照外置的写路径（算 sha → 写快照 → 写指针）即
    #     UndefinedTable / UndefinedColumn。**只建表加列**：应用双写路径随镜像上线，
    #     回填与门禁是独立运维脚本（backfill_report_case_snapshots_int1994.py，
    #     按设计不进引导链——33,925 行写 + 主库要解压 258MB 表，需限流分次执行）。
    #     幂等（表/列存在即 SKIP，4 列合成一条 ALTER TABLE 只拿一次锁，payload_gz 的
    #     STORAGE EXTERNAL 可重复执行），全新库为全 SKIP；默认 dry-run，引导链必须
    #     带 --apply。须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202610/add_report_case_snapshots_int1994.py', '--apply'),
    # ㊽-8 voice_llm 参考参数定义口径订正（INT-2040）：algorithm_reference_params 里
    #     voice_llm 的 7 行把「segment 字段名」当 annotation_code、把「segment 字段值
    #     类型」当 annotation_format，与 audio_service 实返（code=voice_llm /
    #     format=json）对不上 → GenerateReferenceParams 恒生成 0 条。本步按
    #     (algorithm_type, code) 定位这 7 行，只订正 annotation_code / annotation_format /
    #     field_path 三列（param_type / merge_mode 保留现值），不新增行、不改其他列。
    #     ⑪ seed_voice_llm 的「已存在即 SKIP」对老库无效，故老库必须由本步订正。
    #     幂等（取值已一致的行不进 UPDATE，重复执行命中 0 行），默认 dry-run，
    #     引导链必须带 --apply。纯数据 UPDATE、无 DDL；须排在 ⑪ 之后、㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202610/fix_voice_llm_reference_params_definitions.py', '--apply'),
    # ㊾ 任务类型 / 用例执行口径列下线：published_tasks.type（api/e2e 任务类型）
    #     与 test_cases.derived_test_type（INT-1469 为列表 test_type 过滤物化的
    #     冗余列）随概念废除删除，列存在即 DROP，全新库为全 SKIP。
    #     须排在 ㊽ ANALYZE 之前（ANALYZE 固定为引导链末步）。
    ('python', 'scripts/migrations/202610/drop_published_task_type_and_case_derived_test_type.py'),
    # ㊿-1 参数策略三表 + API 策略绑定表（API 参数下沉）：param_profiles /
    #     param_profile_params / param_profile_mappings / api_param_bindings 建表，
    #     按 algorithm_type 生成 default 策略并把算法级默认行（api_id IS NULL）搬进
    #     策略，回填 API 绑定，再软删默认行；实例级行（api_id 非空）保留为覆盖。
    #     INT-2184：四张表的 deleted 列补 DB 默认值 false，并把存量 deleted IS NULL
    #     行归 false（create_all 先建表时列上没有默认值，迁移 INSERT 曾落 NULL，
    #     读侧按 deleted=false 过滤导致策略/API 参数/映射接口全空）。
    #     幂等（建表/加列 IF NOT EXISTS、复制 ON CONFLICT 跳过、NULL 归 false 命中 0 行）；
    #     INT-2361 已完成守卫：数据搬迁只在首次执行——param_profiles 已有 scope='api'
    #     name='default' 策略或 api_param_bindings 已有任何行时，只打印
    #     [SKIP] 已完成迁移，跳过默认层搬迁与绑定回填（DDL / 存量修复照跑），
    #     避免每次部署「本步软删 → ㊾-7 恢复 → 解绑」空转。
    #     默认 dry-run，引导链必须带 --apply。读侧按「策略 + 实例覆盖」解析必须与本次
    #     部署同版本上线，否则默认行搬走后读成空。须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202610/add_param_profiles_scope.py', '--apply'),
    # ㊿-2 用例参数作用域词表改 device_type：case_algorithm_params.scope 由
    #     common/api/e2e 改为 common/physical/http_api/websocket_api。列宽
    #     VARCHAR(10) → VARCHAR(20)（'websocket_api' 13 字符，不改宽写入必失败），
    #     存量值映射 e2e→physical、api→http_api。幂等（列宽达标即 SKIP、值映射命中
    #     0 行）；纯 DDL + 值 UPDATE，须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202610/widen_case_param_scope_to_device_type.py'),
    # ㊾ 设备级参数作用域（device_id）：algorithm_device_params / param_mappings 加
    #     device_id INTEGER NULL（NULL = 算法类型级默认），唯一索引按「算法级 / API 级 /
    #     设备级」拆分并统一 NULLS NOT DISTINCT。幂等（列/索引存在即 SKIP）；须排在
    #     ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_device_id_scope.py', '--apply'),
    # ㊾-1 设备 → 参数策略绑定表（device_param_bindings）：与 api_param_bindings 同构，
    #     支撑「设备覆盖 > 设备绑定策略 > 算法类型级默认」三层解析。幂等（建表/索引
    #     IF NOT EXISTS、deleted 补默认值 + NULL 归 false 命中 0 行）；纯 DDL，
    #     须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_device_param_bindings.py', '--apply'),
    # ㊾-1.1 设备参数下沉：按 algorithm_definitions 逐算法类型建 scope=device 的
    #     default 策略，复制 algorithm_device_params（device_id IS NULL）与
    #     param_mappings(source='device')，并把 supported_algorithms 命中该类型的
    #     设备绑定到策略。算法级行保留作兜底层（与 API 侧软删口径不同）。
    #     幂等（INT-2275 语义级）：只补「从未有过」的数据——策略/参数/映射/绑定
    #     都按「含已软删行的历史行」判重，管理员在 UI 解绑设备、删策略参数或软删
    #     default 策略后重跑迁移不会复活；第二遍插入 0 行。纯数据写入，须排在
    #     ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/migrate_device_params_to_profiles.py', '--apply'),
    # ㊾-2 设备/播放设备统一归属缺省实验室：laboratories 为空时按 LAB_NAME
    #     （缺省 lab-a）建实验室，并把 lab_id IS NULL 的在用设备与播放设备挂上去。
    #     幂等（实验室按 code 复用，UPDATE 只命中未归属行）。纯数据写入，
    #     须排在 ㊽ ANALYZE 之前；须先于 ㊾-3（组内条目要求 lab_id 非空）。
    ('python', 'scripts/migrations/202611/associate_devices_to_default_lab.py', '--apply'),
    # ㊾-3 逻辑音箱补建：每个在用播放设备确保存在同名逻辑音箱组，并写入
    #     (group_id, lab_id, playback_device_id) 组内条目（用例只引用逻辑音箱）。
    #     幂等（组按名复用、设备已有条目即跳过）。纯数据写入，须排在 ㊽ 之前。
    ('python', 'scripts/migrations/202611/seed_playback_speaker_groups.py', '--apply'),
    # ㊾-4 audios 补 md5 / file_path 局部索引（INT-2280）：上传按 md5 去重、ZIP 回导
    #     逐文件去重（INT-2215）、stream/download 的 file_path 可见性校验此前无索引
    #     可命中，每次都是整表顺序扫描（O(文件数 × 表行数)）。两条索引都是局部索引
    #     （WHERE deleted = false，三条读路径恒带该谓词），与 ORM
    #     Audio.__table_args__ 定义一致；全新库 create_all 已建，本步为存量库兜底。
    #     脚本用 autocommit 连接逐条 CREATE INDEX CONCURRENTLY（不在事务块内、不长时间
    #     阻塞写），索引已存在即 SKIP；CONCURRENTLY 中途失败留下的 invalid 索引会被
    #     检出并以非零码退出并打印 DROP 命令（IF NOT EXISTS 不会自愈它）。
    #     默认 dry-run，引导链必须带 --apply；须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_audios_md5_filepath_index.py', '--apply'),
    # ㊾-4.1 test_tasks 列表查询索引补齐（生产副本结构对齐）：task_models.TestTask
    #     声明的 idx_task_status / idx_task_algorithm_type / idx_task_created_at /
    #     idx_task_status_deleted 只由 create_all 建表时带出，存量库（生产热备实测）
    #     一条都没有——任务列表的状态/时间/算法类型筛选全部走顺序扫描。
    #     幂等（索引已存在即 SKIP、表不存在即跳过）；须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_task_list_indexes.py'),
    # ㊾-4.2 logs 过滤索引（INT-1468）：读侧恒用 lower(level/module/category)，
    #      裸列索引命中不了 → 24.3 万行的日志检索/统计全表扫描。建 3 个函数索引
    #      （列尾带 id 覆盖 ORDER BY id DESC）+ (task_id, id)。幂等；非 CONCURRENTLY，
    #      事务内可重复执行，须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202610/add_logs_query_indexes_int1468.py'),
    # ㊾-4.3 用例分组计数索引（INT-1470）：GET /groups 每次下发
    #      GROUP BY group_id 统计，缺索引即全表扫描。部分索引（WHERE deleted=false），
    #      幂等；须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202610/add_test_cases_group_id_index_int1470.py'),
    # ㊾-5 test_reports.status 历史混值归一（INT-2238）：同一列曾被两套互斥词表
    #     混写（域实体/命令侧 pending/generating/completed/failed vs 生成/统计/
    #     渲染/前端 draft/published），统计只认 published → 混写报告永久漏计、
    #     页面恒「草稿」。代码侧已统一走 shared.models.common_enums.ReportStatus
    #     （draft/published），本步把存量值归一：completed→published，其余
    #     非标准值→draft。幂等（只命中 status NOT IN (draft, published) 的行，
    #     归一后重复执行命中 0 行），纯数据 UPDATE、无 DDL；默认 dry-run，
    #     引导链必须带 --apply；须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/normalize_report_status_int2238.py', '--apply'),
    # ㊾-6 参数变更历史表（param_change_history）：设备 / API 参数与映射的版本快照，
    #     支撑「历史列表 + 回滚」。幂等（建表/索引 IF NOT EXISTS）；纯 DDL，
    #     须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_param_change_history.py', '--apply'),
    # ㊾-7 恢复 API 算法级默认层（三层解析兜底）：把 add_param_profiles_scope 软删的
    #     algorithm_api_params / source='api' 映射恢复为可见，并解绑迁移期 default 策略。
    #     幂等（只命中 deleted=true 且同键无活跃行的记录）；纯数据 UPDATE，须排在 ㊽ 之前。
    ('python', 'scripts/migrations/202611/restore_api_algorithm_level.py', '--apply'),
    # ㊾-8 agent_service 运行底座七表（INT-2451，落地方案 §10）：
    #     agent_session / agent_run / agent_run_event / agent_step /
    #     agent_tool_call / agent_artifact / agent_context_snapshot。
    #     create_all 只建缺失的表，建库早于本卡的存量库在本步自愈；含
    #     (run_id, sequence) / (run_id, tool_call_id) / idempotency_key 唯一约束。
    #     幂等（表/索引 IF NOT EXISTS、约束先查 pg_constraint），全新库为全 SKIP；
    #     默认 dry-run，引导链必须带 --apply。须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_agent_runtime_tables.py', '--apply'),
    # ㊾-8.1 agent_llm_provider 用户模型供应商密钥库（INT-2488 / 落地方案
    #     §6.4 / §10）：Key 只存 AES-256-GCM 密文 + 掩码；索引
    #     (owner_id, tenant_id, is_default) / (owner_id, status)，
    #     部分唯一索引 (owner_id, tenant_id) WHERE is_default AND status
    #     <> 'DELETED' 保证每用户唯一默认。幂等（表/索引 IF NOT EXISTS），
    #     全新库为全 SKIP；默认 dry-run，引导链必须带 --apply。须排在 ㊽
    #     ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_agent_llm_provider_table.py', '--apply'),
    # ㊾-9 agent_tool_call 补 result_code 审计列（INT-2453 §6.3）：
    #     审计行字段 run_id / tool / args_hash / decision / latency / result_code
    #     齐全。列可 NULL，存量行不迁移；幂等（列存在即 SKIP，全新库 create_all
    #     已含为全 SKIP）；须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_agent_tool_call_result_code.py', '--apply'),
    # ㊾-10 agent_step / agent_context_snapshot 冗余索引下线（INT-2516）：
    #     `ix_agent_step_run (run_id, "index")` 与 `ix_agent_context_snapshot_run
    #     (run_id, version)` 与同列同序的唯一约束完全重复，纯写放大。ORM 的
    #     Index(...) 与 ㊾-8 的 INDEXES 清单已同步移除；本步兜底删存量库的索引。
    #     按「索引名 + 定义」双匹配才 DROP，定义对不上或覆盖的唯一约束索引
    #     缺失时跳过并 WARN。幂等（DROP INDEX IF EXISTS，第二次执行全 SKIP）；
    #     默认 dry-run，引导链必须带 --apply。须排在 ㊾-8 之后、㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/drop_agent_redundant_indexes_int2516.py',
     '--apply'),
    # ㊾-11 agent_approval 写操作审批单（INT-2466，落地方案 §9.4 / §10）：
    #     proposal / diff / status / expires_at / decided_by / decided_at /
    #     decision_permissions，唯一约束 (run_id, tool_call_id)，
    #     (status, expires_at) 索引服务待办与过期扫描。幂等（表/约束/索引
    #     均 IF NOT EXISTS，约束先查 pg_constraint），全新库为全 SKIP；
    #     默认 dry-run，引导链必须带 --apply。须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_agent_approval_table.py', '--apply'),
    # ㊾-12 自定义 Skill 三表（INT-2549，落地方案 §4.4 / §10）：
    #     agent_skill（当前版本指针，正文不双写）+ agent_skill_version
    #     （不可变版本快照，正文唯一事实源）+ agent_run_skill（run 激活快照）。
    #     唯一性用局部唯一索引 (owner_id,name)/(tenant_id,name)。
    #     幂等（表/约束/索引均 IF NOT EXISTS，约束先查 pg_constraint），
    #     全新库为全 SKIP；默认 dry-run，引导链必须带 --apply。
    ('python', 'scripts/migrations/202611/add_agent_skill_tables.py', '--apply'),
    # ㊾-13 TENANT 级 Skill 审核链（INT-2551，落地方案 §4.4 / §10）：
    #     agent_skill_review（提交 / 批准 / 驳回 / 撤回 / 停用各一行，只追加）。
    #     索引 (skill_id, version) / (tenant_id, status_to) / (skill_id, created_at)。
    #     幂等（表/索引 IF NOT EXISTS），全新库为全 SKIP；默认 dry-run，引导链
    #     必须带 --apply。须排在 ㊾-12 之后、㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_agent_skill_review_table.py',
     '--apply'),
    # ㊾-14 核心查询路径补索引（查询性能，2026-11-21）：test_results(task_id) /
    #     test_result_dimensions(dimension_id) / test_cases(algorithm_type) 局部索引 /
    #     dimensions(parent_dimension_id) —— 用例结果按任务拉取、评估维度批量反查、
    #     用例列表按算法类型过滤、维度树 BFS 此前均无索引可命中。脚本用 autocommit
    #     连接逐条 CREATE INDEX CONCURRENTLY（不在事务块内、不长时间阻塞写），索引
    #     已存在即 SKIP；CONCURRENTLY 中途失败留下的 invalid 索引会被检出并以非零码
    #     退出并打印 DROP 命令。默认 dry-run，引导链必须带 --apply。须排在
    #     ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202611/add_query_perf_indexes.py', '--apply'),
    # ㊾-15 task_case_relations 新增 deleted 软删除列（用例移除权威标记）：
    #     历史「移除用例」只靠 error_message='用例已被移除' 留痕，统计/列表/派发
    #     全按文案判断，脆弱且易被覆盖。本步补 BOOLEAN NOT NULL DEFAULT false，
    #     并把存量移除行回填 deleted=true；新代码以 deleted 为准（兼容旧标记）。
    #     幂等（列存在即 SKIP、回填只命中未删行）；默认 dry-run，引导链必须带
    #     --apply。须排在 ㊽ ANALYZE 之前。
    ('python', 'scripts/migrations/202612/add_task_case_deleted.py', '--apply'),
    # ㊾-16 test_results 新增 deleted 用例软删除联动列：用例库软删后其历史结果
    #     需从候选/容器/报告剔除；存量软删用例的结果回填 deleted=TRUE。幂等（列存在
    #     即 SKIP、回填只命中未删行）；默认 dry-run，引导链必须带 --apply。
    ('python', 'scripts/migrations/202612/add_test_result_deleted.py', '--apply'),
    # ㊾-17 test_results.excluded 由 INTEGER 统一为 BOOLEAN：与 deleted 同口径，
    #     历史 0/1 原地转 false/true（USING excluded <> 0）。幂等（已是 BOOLEAN
    #     只补 DEFAULT/NOT NULL）；默认 dry-run，引导链必须带 --apply。
    ('python', 'scripts/migrations/202612/convert_test_result_excluded_boolean.py', '--apply'),
    # ㊽ 统计信息兜底重建（INT-1741）：Postgres 统计子系统在**非正常关机**后从零
    #     开始计数（本机 2026-10-23 一天 7 次 crash-restart），而 autoanalyze 的
    #     触发阈值 = 50 + 0.1×reltuples，大表（logs 304k 行需 3 万次变更）在计数器
    #     归零后长期不会触发 → 83/95 张表 last_analyze 恒为 NULL、n_live_tup 与真实
    #     行数差 2~3 个数量级。本步在业务服务连库前，对「本统计周期从未分析过且
    #     行数 ≥ 1000」的表补一次 ANALYZE（只更新统计，不动数据）。
    #     幂等（ANALYZE 写入 last_analyze，重复执行命中 0 张表）；best-effort，
    #     单表失败只 WARN 不阻断部署。默认 dry-run，引导链必须带 --apply。
    #     必须留在引导链末尾（INT-1741 单测断言）：ANALYZE 之后再有 DDL/写入会
    #     立刻作废统计，INT-1770 的 apis UPDATE 因此排在它前面。
    #     必须是引导链最后一步（tests/unit/test_int1741_analyze_stale_statistics.py
    #     的 test_bootstrap_step_is_last 钉死）：分析完若再跑 DDL，统计又会过期。
    #     必须保持 BOOTSTRAP_STEPS 末位（新增 DDL 步骤一律插到本步之前）。
    ('python', 'scripts/migrations/202610/analyze_stale_statistics_int1741.py', '--apply'),
]


# ===== 生产口径（DB_BOOTSTRAP_PROFILE=prod）=====
# 生产库的算法参数 / 评估参数 / 设备参数 / 映射是金标，**不允许由 seed 或数据迁移
# 改写**。prod 只跑结构 DDL，默认拒绝：未列入本集合的步骤一律跳过，避免以后新增
# 的 seed 脚本「默认就跑进生产」。
PROD_DDL_SCRIPTS = frozenset({
    'scripts/create_all_tables.py',
    'scripts/migrations/202610/add_visibility_columns_int423.py',
    'scripts/migrations/202608/remove_foreign_keys_and_soft_delete.py',
    'scripts/migrations/202608/add_audit_columns.py',
    'scripts/migrations/202608/add_reevaluated_at.py',
    # RBAC 系统基线（130 权限点 / 5 系统角色 / 角色-权限映射）：属结构级参考数据，
    # 不是业务金标。脚本幂等；位置在 add_timestamp_db_defaults 之后（否则
    # permissions.created_at 无默认值 → NotNullViolation）、fix_users 之前。
    'scripts/migrations/202608/seed_rbac.py',
    # 存量库结构补齐（③.1~③.6）：生产副本演练实测缺这 19 列，纯 DDL、幂等
    'scripts/migrations/202610/add_users_display_name.py',
    'scripts/migrations/202610/add_api_proxy_columns.py',
    'scripts/migrations/202610/add_evaluation_deleted_by_int841.py',
    'scripts/migrations/202610/add_tag_operator_columns_int840.py',
    'scripts/migrations/202610/add_evaluation_strategies_int590.py',
    'scripts/migrations/202610/add_test_result_reviews_int340.py',
    'scripts/migrations/202610/add_result_excluded_columns_int305.py',
    'scripts/migrations/202608/add_laboratory_tables.py',
    'scripts/migrations/202609/add_pass_threshold_to_eval_params.py',
    'scripts/migrations/202609/add_task_case_device_type.py',
    'scripts/migrations/202609/add_published_tasks.py',
    'scripts/migrations/202609/add_dimension_sort_order.py',
    'scripts/migrations/202609/add_agg_denominator_column.py',
    'scripts/migrations/202609/add_exclude_rounds_column.py',
    'scripts/migrations/202609/add_worker_instance_id.py',
    'scripts/migrations/202610/add_timestamp_db_defaults.py',
    'scripts/migrations/202610/add_benchmark_tables.py',
    # 存量库实测缺口补齐（建表种子 / 索引 / 用户唯一口径），均幂等
    'scripts/migrations/202610/add_system_options_table.py',
    'scripts/migrations/202610/fix_users_email_unique.py',
    'scripts/migrations/202610/add_logs_query_indexes_int1468.py',
    'scripts/migrations/202610/add_test_cases_group_id_index_int1470.py',
    'scripts/migrations/202610/fix_leftover_foreign_keys_and_indexes.py',
    'scripts/migrations/202610/add_api_rms_spl_mappings.py',
    'scripts/migrations/202610/add_api_output_types.py',
    'scripts/migrations/202610/add_api_device_adapter_columns.py',
    'scripts/migrations/202610/fix_users_schema_drift.py',
    'scripts/migrations/202610/add_user_oauth_bindings.py',
    'scripts/migrations/202610/add_access_tokens_table.py',
    'scripts/migrations/202610/add_operator_columns_int299.py',
    'scripts/migrations/202610/add_trash_operator_and_favorites.py',
    'scripts/migrations/202610/add_published_task_type_algorithm_type.py',
    'scripts/migrations/202610/add_uq_task_case_route_int604.py',
    'scripts/migrations/202610/add_report_export_records_int1555.py',
    'scripts/migrations/202610/add_transfer_agent_tables_int1623.py',
    'scripts/migrations/202610/add_device_kind_int1679.py',
    'scripts/migrations/202610/add_test_result_result_type_int1510.py',
    'scripts/migrations/202610/add_api_protocol_streaming_int1798.py',
    # 注意：add_pg_stat_statements_int1783.py 不在 prod 白名单——它需要超级用户，
    # 生产业务账号（intelligent_audio_test）没有该权限，演练实测会整链失败。
    # 观测扩展由 DBA 用超级用户单独安装，不属于业务上线阻塞项。
    'scripts/migrations/202610/add_api_param_field_path_int1747.py',
    'scripts/migrations/202610/add_api_id_scope_int1751.py',
    'scripts/migrations/202610/add_data_transfer_source_maps_int1760.py',
    'scripts/migrations/202610/drop_redundant_indexes_int1784.py',
    'scripts/migrations/202610/alter_report_studio_sources.py',
    'scripts/migrations/202610/add_raw_payload_pointers_int1807.py',
    'scripts/migrations/202610/add_merge_snapshots_int1762.py',
    'scripts/migrations/202610/add_report_case_snapshots_int1994.py',
    'scripts/migrations/202610/drop_published_task_type_and_case_derived_test_type.py',
    'scripts/migrations/202610/widen_case_param_scope_to_device_type.py',
    'scripts/migrations/202611/add_device_id_scope.py',
    'scripts/migrations/202611/add_device_param_bindings.py',
    'scripts/migrations/202611/add_audios_md5_filepath_index.py',
    'scripts/migrations/202611/add_task_list_indexes.py',
    'scripts/migrations/202611/add_param_change_history.py',
    # INT-2451 agent_service 运行底座七表（结构 DDL，幂等）
    'scripts/migrations/202611/add_agent_runtime_tables.py',
    # INT-2488 用户模型供应商密钥库（结构 DDL，幂等）
    'scripts/migrations/202611/add_agent_llm_provider_table.py',
    # INT-2453 agent_tool_call 补 result_code 审计列（纯 DDL，幂等）
    'scripts/migrations/202611/add_agent_tool_call_result_code.py',
    # INT-2516 agent_step / agent_context_snapshot 冗余索引下线（纯 DDL，幂等）
    'scripts/migrations/202611/drop_agent_redundant_indexes_int2516.py',
    # INT-2466 agent_approval 写操作审批单（结构 DDL，幂等）
    'scripts/migrations/202611/add_agent_approval_table.py',
    # INT-2549 自定义 Skill 三表（结构 DDL，幂等）
    'scripts/migrations/202611/add_agent_skill_tables.py',
    # INT-2551 TENANT 级 Skill 审核链（结构 DDL，幂等）
    'scripts/migrations/202611/add_agent_skill_review_table.py',
    # task_case_relations.deleted 软删除列（纯 DDL + 幂等回填，结构口径）
    'scripts/migrations/202612/add_task_case_deleted.py',
    # test_results.deleted 用例软删除联动列（纯 DDL + 幂等回填，结构口径）
    'scripts/migrations/202612/add_test_result_deleted.py',
    # test_results.excluded 统一为 BOOLEAN（原地类型转换，结构口径）
    'scripts/migrations/202612/convert_test_result_excluded_boolean.py',
    'scripts/migrations/202610/analyze_stale_statistics_int1741.py',
})

# 生产口径下个别脚本要换参数：只建结构、不搬数据。
PROD_STEP_ARGS = {
    'scripts/migrations/202610/add_param_profiles_scope.py': ('--apply', '--ddl-only'),
    # 默认 dry-run 的结构/数据收敛脚本：prod 档必须带 --apply 才真正执行
    'scripts/migrations/202610/fix_users_email_unique.py': ('--apply',),
}
# 允许以「改参数」形式进入 prod 的脚本（本身仍是白名单的一部分）。
PROD_DDL_SCRIPTS = PROD_DDL_SCRIPTS | frozenset(PROD_STEP_ARGS)


def bootstrap_profile():
    """引导档位：dev（默认，全链） / prod（仅结构 DDL）。"""
    return (os.environ.get('DB_BOOTSTRAP_PROFILE') or 'dev').strip().lower()


def select_steps():
    """按档位筛选引导步骤。

    prod 为**默认拒绝**：只有 PROD_DDL_SCRIPTS 里的结构步骤会执行，seed /
    数据迁移 / 回填一律跳过；需要时由 DBA 在变更窗口手工执行。
    """
    if bootstrap_profile() != 'prod':
        return list(BOOTSTRAP_STEPS)
    steps = []
    for step in BOOTSTRAP_STEPS:
        script = step[1]
        if script not in PROD_DDL_SCRIPTS:
            continue
        args = PROD_STEP_ARGS.get(script, tuple(step[2:]))
        steps.append((step[0], script) + tuple(args))
    return steps


def _prepare_env(budget):
    """子进程环境：库连接串映射 + OSS 兜底凭据 + 锁预算 PGOPTIONS。"""
    env = os.environ.copy()
    # 脚本读 BaseConfig.DATABASE_URL（required=True）而非 DATABASE_URI：
    # compose 注入的 DATABASE_URI（迁移脚本口径）同步映射到 DATABASE_URL。
    env.setdefault('DATABASE_URL', env['DATABASE_URI'])
    # BaseConfig 还要求 OSS 凭据（建表路径不触网，仅 import 期校验非空）：
    # 缺省注入与 rustfs 容器一致的本地凭据，显式配置的值优先。
    env.setdefault('OSS_ACCESS_KEY', 'intelligent_audio_test')
    env.setdefault('OSS_SECRET_KEY', 'intelligent_audio_test666')

    # INT-1652：锁预算经 PGOPTIONS 下发到子进程建立的每条连接（libpq 会话参数，
    # 与执行 DDL 前 SET lock_timeout / statement_timeout 等价，且覆盖到全部 76 个
    # 迁移脚本 —— 它们分别用 psycopg2.connect / create_engine，无法统一插钩子）。
    pgoptions = build_pgoptions(budget)
    inherited = (env.get('PGOPTIONS') or '').strip()
    env['PGOPTIONS'] = f'{inherited} {pgoptions}'.strip() if inherited else pgoptions
    # 只标记本 job 的连接：失败清理时据此 terminate，绝不碰业务服务的会话。
    env['PGAPPNAME'] = BOOTSTRAP_APP_NAME
    return env


def _diagnostic_connection(env):
    """打开一条 autocommit 诊断连接（只读系统视图，不参与迁移事务）。"""
    import psycopg2
    conn = psycopg2.connect(env['DATABASE_URI'], connect_timeout=10,
                            application_name=f'{BOOTSTRAP_APP_NAME}_diag')
    conn.autocommit = True
    return conn


def _print_lock_diagnostics(env):
    """打印当前库的等锁 / 空转会话（表名 + 持锁者 pid），供失败时定位。

    只在失败路径调用：此时迁移子进程已退出，但挡住它的那个会话（例如应用层
    idle in transaction）仍在，正好指出「谁占着哪张表」。
    """
    queries = [
        ('等锁会话', """
            SELECT w.pid AS waiting_pid,
                   host(w.client_addr) AS waiting_client,
                   c.relname AS relation,
                   l.mode AS lock_mode,
                   b.pid AS blocker_pid,
                   host(b.client_addr) AS blocker_client,
                   b.state AS blocker_state,
                   now() - b.state_change AS blocker_state_age,
                   left(regexp_replace(b.query, '\\s+', ' ', 'g'), 100) AS blocker_last_query
              FROM pg_locks l
              JOIN pg_stat_activity w ON w.pid = l.pid
              JOIN pg_locks bl ON bl.locktype = l.locktype
                              AND bl.database IS NOT DISTINCT FROM l.database
                              AND bl.relation IS NOT DISTINCT FROM l.relation
                              AND bl.granted AND bl.pid <> l.pid
              JOIN pg_stat_activity b ON b.pid = bl.pid
              LEFT JOIN pg_class c ON c.oid = l.relation
             WHERE NOT l.granted
               AND l.database = (SELECT oid FROM pg_database
                                  WHERE datname = current_database())
             ORDER BY w.pid
             LIMIT 10
        """),
        ('idle in transaction 会话', """
            SELECT pid, host(client_addr) AS client, state,
                   now() - state_change AS idle_age,
                   left(regexp_replace(query, '\\s+', ' ', 'g'), 100) AS last_query
              FROM pg_stat_activity
             WHERE datname = current_database()
               AND pid <> pg_backend_pid()
               AND state LIKE 'idle in transaction%'
             ORDER BY state_change
             LIMIT 10
        """),
        # 失败那一刻迁移语句本身已经退出，等锁方可能已不在——把「持有强锁的会话」
        # 一并列出，才能真正回答「谁占着哪张表」（事故里就是应用层的那个会话）。
        ('持有强锁的会话', """
            SELECT a.pid, host(a.client_addr) AS client, a.state,
                   now() - a.state_change AS state_age,
                   c.relname AS relation, l.mode AS lock_mode,
                   left(regexp_replace(a.query, '\\s+', ' ', 'g'), 100) AS last_query
              FROM pg_locks l
              JOIN pg_stat_activity a ON a.pid = l.pid
              JOIN pg_class c ON c.oid = l.relation
              JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE l.granted
               AND l.locktype = 'relation'
               AND l.mode IN ('AccessExclusiveLock', 'ExclusiveLock',
                              'ShareRowExclusiveLock', 'ShareLock')
               AND n.nspname NOT IN ('pg_catalog', 'information_schema')
               AND a.pid <> pg_backend_pid()
             ORDER BY a.state_change
             LIMIT 10
        """),
    ]
    print("[BOOTSTRAP] ---- 锁诊断（失败时的库内等锁 / 空转会话）----", flush=True)
    try:
        conn = _diagnostic_connection(env)
    except Exception as exc:  # noqa: BLE001 - 诊断失败不得遮盖原始失败
        print(f"[BOOTSTRAP] 锁诊断连接失败: {exc}", flush=True)
        return
    try:
        with conn.cursor() as cur:
            for title, sql in queries:
                try:
                    cur.execute(sql)
                    rows = cur.fetchall()
                    cols = [d[0] for d in cur.description]
                except Exception as exc:  # noqa: BLE001
                    print(f"[BOOTSTRAP] [{title}] 查询失败: {exc}", flush=True)
                    continue
                if not rows:
                    print(f"[BOOTSTRAP] [{title}] 无", flush=True)
                    continue
                for row in rows:
                    detail = ', '.join(f'{k}={v}' for k, v in zip(cols, row))
                    print(f"[BOOTSTRAP] [{title}] {detail}", flush=True)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def _cleanup_own_orphans(env):
    """terminate 本 job 遗留的 idle in transaction 后端（application_name 精确匹配）。

    迁移步超时被 kill、或脚本异常没关连接时，Postgres 后端可能仍挂在事务里持锁。
    这里只清理 application_name=db_bootstrap 的会话，业务服务连接不受影响。
    返回被终止的 pid 列表。
    """
    terminated = []
    try:
        conn = _diagnostic_connection(env)
    except Exception as exc:  # noqa: BLE001
        print(f"[BOOTSTRAP] 孤儿会话清理跳过（诊断连接失败）: {exc}", flush=True)
        return terminated
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT pid FROM pg_stat_activity
                 WHERE datname = current_database()
                   AND application_name = %s
                   AND pid <> pg_backend_pid()
                   AND state LIKE 'idle in transaction%%'
            """, (BOOTSTRAP_APP_NAME,))
            pids = [row[0] for row in cur.fetchall()]
            for pid in pids:
                cur.execute('SELECT pg_terminate_backend(%s)', (pid,))
                terminated.append(pid)
    except Exception as exc:  # noqa: BLE001
        print(f"[BOOTSTRAP] 孤儿会话清理失败: {exc}", flush=True)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    if terminated:
        print(f"[BOOTSTRAP] 已清理本 job 的 idle in transaction 后端: {terminated}", flush=True)
    return terminated


def _run_step(step, script_root, env, confirmation, step_timeout_s):
    """跑单个引导步；返回 (returncode, timed_out)。

    timeout 兜底覆盖 SQL 超时照不到的 Python 层等待；超时时子进程被 kill，
    其连接随进程结束关闭。
    """
    try:
        result = subprocess.run(list(step), cwd=script_root, env=env,
                                input=confirmation + '\n', text=True,
                                timeout=step_timeout_s)
        return result.returncode, False
    except subprocess.TimeoutExpired:
        print(f"[BOOTSTRAP] [FAIL] {step[1]} 超过单步时限 {step_timeout_s}s，已终止进程",
              flush=True)
        return 1, True


def main():
    if not os.path.isdir(SCRIPTS):
        print(f"[BOOTSTRAP] scripts 卷未挂载: {SCRIPTS} 不存在", flush=True)
        return 1
    if not os.environ.get('DATABASE_URI'):
        print("[BOOTSTRAP] DATABASE_URI 未设置", flush=True)
        return 1

    budget = lock_budget()
    env = _prepare_env(budget)
    print(f"[BOOTSTRAP] DDL 锁预算：lock_timeout={budget['lock_timeout_ms']}ms "
          f"statement_timeout={budget['statement_timeout_ms']}ms "
          f"idle_in_transaction_session_timeout={budget['idle_in_tx_timeout_ms']}ms "
          f"单步时限={budget['step_timeout_s']}s", flush=True)
    steps = select_steps()
    profile = bootstrap_profile()
    print(f"[BOOTSTRAP] profile={profile}：执行 {len(steps)} 个步骤"
          f"（引导链共 {len(BOOTSTRAP_STEPS)} 个，跳过 {len(BOOTSTRAP_STEPS) - len(steps)} 个）",
          flush=True)
    # 交互式确认类 seed 脚本（202609 seed_voice_llm 等 6 个的 input() 提示）：
    # stdin 预喂 y 逐条确认（脚本幂等，重复执行安全）。
    confirmations = ['y'] * len(steps)
    # 脚本以「仓库根」为 cwd 运行（README 手工口径：python scripts/migrations/...）。
    # BOOTSTRAP_STEPS 的路径自带 scripts/ 前缀，故 script_root 必须是仓库根：
    #   - 卷挂载形态：scripts/ 挂在 /opt/scripts → 取其父目录 /opt 为根；
    #   - 镜像内兜底：COPY 已把 scripts/ 打入 /app/scripts → 根即 /app。
    # （.dockerignore 只排除 scripts/**/__pycache__，镜像内含脚本副本，卷缺席
    #   也可引导；两者内容同源。）
    if os.path.isdir(os.path.join(SCRIPTS, 'migrations')):
        script_root = os.path.dirname(SCRIPTS)
    else:
        script_root = APP_ROOT
    for step in steps:
        script = step[1]
        if not os.path.isfile(os.path.join(script_root, script)):
            print(f"[BOOTSTRAP] [SKIP] 脚本不存在: {script}", flush=True)
            continue
        print(f"[BOOTSTRAP] ==> {script}", flush=True)
        returncode, timed_out = _run_step(step, script_root, env,
                                          confirmations.pop(0),
                                          budget['step_timeout_s'])
        if timed_out or returncode != 0:
            print(f"[BOOTSTRAP] [FAIL] {script} 退出码 {returncode}"
                  f"{'（超时）' if timed_out else ''}", flush=True)
            # INT-1652：失败即收口——先把「谁占着哪张表」打出来（表名 + 持锁者
            # pid），再清掉本 job 自己遗留的空转事务，最后非零退出。既不无声地
            # 挂在锁队列里，也不把连接留在 idle in transaction。
            _print_lock_diagnostics(env)
            _cleanup_own_orphans(env)
            return returncode or 1

    print("[BOOTSTRAP] 数据库结构引导完成（全脚本幂等通过）。", flush=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - 未预期异常也必须非零退出且可诊断
        import traceback
        traceback.print_exc()
        print(f"[BOOTSTRAP] [FAIL] 引导入口异常: {exc}", flush=True)
        sys.exit(1)
