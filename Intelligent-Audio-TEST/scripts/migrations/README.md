# 数据库迁移脚本

本目录存放所有数据库结构变更与种子数据脚本。表结构由 [scripts/create_all_tables.py](../create_all_tables.py)（`Base.metadata.create_all()`）初始建表，**此后的模型演进（加列 / 改类型 / 建索引 / 种子数据）一律通过本目录的迁移脚本落地**，禁止回头修改建表脚本。

## 执行顺序总览

按目录时间顺序、目录内按下列编号执行。所有脚本**幂等**（`IF NOT EXISTS` / 已存在即 SKIP），可安全重复执行。

```bash
# 前置：初始建表（仅空库需要）
python scripts/create_all_tables.py

# ── 202608 ──────────────────────────────────────────────
python scripts/migrations/202608/remove_foreign_keys_and_soft_delete.py   # ① 结构基线
python scripts/migrations/202608/add_laboratory_tables.py                 # ② 实验室扩展（可选）
python scripts/migrations/202608/add_audit_columns.py                     # ③ 审计/软删除列兜底
python scripts/migrations/202608/add_reevaluated_at.py                    # ④ 重新评估列
python scripts/migrations/202608/fix_audio_tags_types.py                  # ⑤ 列类型修复（可选）
python scripts/migrations/202608/fix_partial_unique_indexes.py --apply    # ⑥ 部分唯一索引（可选）
python scripts/seed.py --apply --only rbac                               # ⑦ RBAC 种子（统一 seed 的 rbac 段；须在 ⑫ 之后、㉑ 之前）

# ── 202609 ──────────────────────────────────────────────
python scripts/migrations/202609/add_pass_threshold_to_eval_params.py     # ⑧ 评估阈值列
python scripts/migrations/202609/add_task_case_device_type.py             # ⑨ 用例级设备路由列（执行域 P0）
python scripts/migrations/202609/add_published_tasks.py                   # ⑩ 已发布任务表 + 日常任务追溯字段（任务发布功能）

# ── 202610 ──────────────────────────────────────────────
python scripts/migrations/202610/add_timestamp_db_defaults.py             # ⑫ 时间戳列补 DB 级 DEFAULT（INT-47，既有库对齐；全新库为 no-op）
python scripts/migrations/202610/add_benchmark_tables.py                  # ⑬ Benchmark 排行 5 表 + 指标映射种子（D1 双轨排行，INT-27 + INT-481 五表缺口）
python scripts/migrations/202610/fix_users_email_unique.py --apply        # ⑭ users 空邮箱归一化 + 非空 email 部分唯一索引（INT-84；默认 dry-run）
python scripts/migrations/202610/add_device_management_tables.py          # ⑮ 设备管理 5 表 + 索引（INT-80：分组/状态历史/告警规则/告警记录）
python scripts/migrations/202610/drop_task_type_and_testcase_test_type.py # ⑯ 废弃字段收尾：按 test_tasks.type 回填 device_type 并删 task.type / test_cases.test_type（INT-79；published_tasks.type 保留不删，INT-148；**回填被 test_tasks.type 列存在性门控，列已删即整体 SKIP——历史 NULL 行由 ㉝ INT-789 补齐**）
python scripts/migrations/202610/fix_leftover_foreign_keys_and_indexes.py # ⑯ 修复 202608 基线未生效的残留约束（INT-88：补删 FK / test_case_groups.name 唯一约束 / 外键替代索引 / deleted_at 部分索引）
python scripts/migrations/202610/add_api_rms_spl_mappings.py             # ⑰ 建 api_rms_spl_mappings 表 + apis.rms_spl_mapping_id 列（INT-61 数字域灵敏度映射，UC-0902）
python scripts/migrations/202610/add_api_output_types.py                 # ⑱ apis 加 output_types 列（INT-74 多模态输出类型）
python scripts/migrations/202610/add_api_device_adapter_columns.py       # ⑲ apis 加 device_type/adapter_class/audio_config 列（INT-68 UC-0901，audio_config 未配置回退默认格式）
python scripts/migrations/202610/cleanup_compare_report_audios_dup.py --apply  # ⑳ 存量对比报告 audios 重复对象清洗（INT-135；默认 dry-run，本环境 2026-10-11 dry-run 0 受影响、无需执行）
python scripts/migrations/202610/fix_users_schema_drift.py --apply      # ㉑ users 表旧 schema 漂移收敛 + dev 引导用户种子（INT-156；默认 dry-run）
python scripts/migrations/202610/add_user_oauth_bindings.py             # ㉒ 建 user_oauth_bindings 第三方账号绑定表（INT-147 打回 F1；全新库 create_all 已含，执行为全 SKIP）
python scripts/migrations/202610/backfill_report_snapshot_freeze.py --apply  # ㉖ 存量已发布任务 report_snapshot 补冻结（INT-258；默认 dry-run）
python scripts/migrations/202610/cleanup_reeval_ghost_round_rows.py --apply  # ㉗ failed 重评幽灵失败逐轮行清理（INT-364；默认 dry-run）
python scripts/migrations/202610/add_uq_task_case_route_int604.py           # ㉘ task_case_relations (task, case, 路由) 唯一索引（INT-604；建索引前先查重，存在重复即中止）
python scripts/migrations/202610/add_published_task_type_algorithm_type.py # ㉙ published_tasks 补 type/algorithm_type 两列 + idx_published_task_algorithm_type 索引 + 历史快照回填（INT-148 已发布任务类型列，INT-659 落地运行库）
python scripts/migrations/202610/add_system_options_table.py                  # ㉚ 建 system_options 表 + 系统选项默认值种子（INT-620；全新库 create_all 已含，执行为全 SKIP）
python scripts/migrations/202610/add_report_studio_tables.py                 # ㉛ Report Studio 业务资产 4 表（INT-673：documents/versions/chart_specs/export_jobs；全新库 create_all 已含，执行为全 SKIP）
python scripts/migrations/202610/add_cherry_pick_source_result_type_int577.py  # ㉜ 挑选合并购物车/挑选集条目补 source_result_type 列（INT-577 §11-5；依赖 INT-339 cherry-pick 表已建）
python scripts/migrations/202610/backfill_task_case_device_type_int789.py --apply  # ㉝ 历史 task_case_relations.device_type/device_id 按关系表回填（INT-789：⑯ 的回填被 test_tasks.type 列存在性门控 SKIP，历史 NULL 行未补齐 → 误显「API测试」；见下执行记录）
python scripts/migrations/202610/backfill_log_operator_int806.py --apply  # ㉞ 历史审计日志操作人回填（INT-806 可选回填：category∈{auth,benchmark} 且 content 可解析 JSON 且含 operator_id 的审计行 → created_by_user_id；解析失败放弃不阻塞；默认 dry-run）
python scripts/migrations/202610/add_evaluation_deleted_by_int841.py      # ㉟ evaluation categories/dimensions 补 deleted_by_user_id（INT-841，软删操作人列）
python scripts/migrations/202610/add_benchmark_operator_columns_int844.py  # ㊱ 基准线管理操作人 user_id 补齐（INT-844：benchmark_sources/benchmark_metric_mappings 补 created_by_user_id+updated_by_user_id，benchmark_baselines/benchmark_reports 补 created_by_user_id + created_by 索引）
python scripts/migrations/202610/add_api_proxy_columns.py                 # ㊲ apis 加 proxy_type/proxy_url 两列（INT-839 被测 API 网络代理；两列均可 NULL，存量行不迁移数据）
python scripts/migrations/202610/add_report_export_records_int1555.py    # ㊴ 建 report_export_records 报告导出历史表 + 两索引（INT-1555；INT-1609 补迁移守卫缺的建表迁移；全新库 create_all 已含，执行为全 SKIP）
python scripts/migrations/202610/add_transfer_agent_tables_int1623.py     # ㊵ 建 transfer_records / transfer_chunks 传输代理两表 + 三索引 + 唯一约束（INT-1623：create_all_tables 漏导 transfer_agent PO，模型全集收口后补的建表迁移；全新库 create_all 已含，执行为全 SKIP）
python scripts/migrations/202610/add_device_kind_int1679.py --apply     # ㊶ device_status_events 补设备类型列 device_kind（INT-1679：test/playback 区分测试设备与播放设备事件，回填 INT-1579 后写入的播放控制动作；不加索引；默认 dry-run）
python scripts/migrations/202610/add_test_result_result_type_int1510.py --apply  # ㊷ test_results 补结果类型列 result_type + 存量回填（INT-1510 §8.2.3 候选行 DB-first 零 OSS；回填只读 DB 轻量 JSON，缺键保持 NULL = 「结果类型待补充」桶；默认 dry-run）
python scripts/migrations/202610/normalize_api_meta_protocol_int1770.py --apply  # ㊸ apis.meta.protocol 存量取值归一化（INT-1770；幂等）
python scripts/migrations/202610/add_pg_stat_statements_int1783.py --apply  # ㊹ 安装 pg_stat_statements 扩展（INT-1783 PG 观测基线·档 0；服务端 shared_preload_libraries 在 docker-compose.yml 的 postgres 服务；幂等，扩展已存在即 SKIP；默认 dry-run）
python scripts/migrations/202610/add_api_param_field_path_int1747.py --apply    # ㊺ algorithm_api_params 补输出字段取值路径列 field_path（INT-1747 / C2，C0 §9.2 §9.3：非空按路径从厂商原始响应取嵌套值，空 = 按 param_code 取顶层键；VARCHAR(255) NULL 无索引；lock_timeout 5s 可经 DB_MIGRATION_LOCK_TIMEOUT_MS 覆盖；幂等，全新库 create_all 已含为全 SKIP）
python scripts/migrations/202610/add_api_id_scope_int1751.py --apply  # ㊻ algorithm_api_params 补 api_id 作用域 + 唯一索引（INT-1756 C6a；幂等）
python scripts/migrations/202610/add_data_transfer_source_maps_int1760.py  # ㊼ 建 data_transfer_source_maps 离线搬运映射表 + 唯一约束 + 两索引（INT-1760 / D0 A3-A4；建表必须在 INT-1741 ANALYZE 之前；幂等）
python scripts/migrations/202610/drop_redundant_indexes_int1784.py --apply  # ㊽-2 下线 22 个定义级冗余索引 + 废弃空表 report_detail_data（INT-1784 数据库档1 瘦身；索引名+定义双匹配才删，覆盖索引缺失则跳过；默认 dry-run）
python scripts/migrations/202610/alter_report_studio_sources.py --apply  # ㊽-3 Report Studio 文档来源类型（INT-1763：documents 补 source_type/parent_doc_id/source_file_path/source_format/source_file_size 五列，放开 documents/chart_specs.report_id 非空，建 idx_rs_doc_source_type/idx_rs_doc_parent；幂等，列/索引存在即 SKIP）
python scripts/migrations/202610/add_raw_payload_pointers_int1807.py --apply    # ㊽-5 test_result_dimensions 补原始报文指针列（INT-1807 / C1：response / request 两组各五列 uri+sha256+bytes+content_type+created_at，全部可空无默认无索引；只加列，应用读写路径不变；10 列合成一条 ALTER TABLE 只拿一次锁；须在 ㊽ INT-1741 ANALYZE 之前；幂等，全新库 create_all 已含为全 SKIP。存量回填另见 202610/backfill_raw_payload_pointers_int1807.py，按设计不进引导链）
python scripts/migrations/202610/add_merge_snapshots_int1762.py --apply         # ㊽-6 建合并快照两表 evaluation_merge_snapshots / report_merge_snapshots（INT-1762 D4 跨服务合并 RPC；create_all 只建缺失表，存量库缺表即 UndefinedTable；须在 ㊽ INT-1741 ANALYZE 之前；幂等，表/索引存在即 SKIP，全新库为全 SKIP）
python scripts/migrations/202610/fix_voice_llm_reference_params_definitions.py --apply  # ㊽-8 voice_llm 参考参数定义口径订正（INT-2040：algorithm_reference_params 7 行 annotation_code 统一 voice_llm、annotation_format 统一 json、field_path 统一 segments[].<字段>，按文档《参考参数生成器设计文档》口径；只改这三列，不新增行；统一 seed 的快照已是订正后的值，本步仅保留编号稳定；须在 ㊽ INT-1741 ANALYZE 之前；幂等，取值已一致的行不进 UPDATE；默认 dry-run）
python scripts/migrations/202610/drop_published_task_type_and_case_derived_test_type.py  # ㊾ 任务类型 / 用例执行口径列下线：DROP published_tasks.type + test_cases.derived_test_type（含 ix_test_cases_derived_test_type）；任务类型 api/e2e/mixed 概念废除，执行方式只看 task_case_relations.device_type；须在 ㊽ INT-1741 ANALYZE 之前；幂等，列/索引不存在即 SKIP
python scripts/migrations/202610/widen_case_param_scope_to_device_type.py  # ㊿-2 用例参数作用域词表改 device_type：case_algorithm_params.scope VARCHAR(10)→VARCHAR(20)（'websocket_api' 13 字符，不改宽写入必失败）+ 存量值 e2e→physical / api→http_api；须在 ㊽ INT-1741 ANALYZE 之前；幂等，列宽达标即 SKIP、值映射命中 0 行（--dry-run 预览）
# ── 202611 ──────────────────────────────────────────────
# 注：202611 目录另有参数作用域 / 设备参数策略 / 设备绑定 / 音箱组等步骤（㊾、㊾-1~㊾-3），
#     其顺序以 docker/db_bootstrap_entrypoint.py 的 BOOTSTRAP_STEPS 为准（本节此前未同步到本总览）。
python scripts/migrations/202611/add_audios_md5_filepath_index.py --apply  # ㊾-4 audios 补 md5 / file_path 局部索引（INT-2280：上传按 md5 去重、ZIP 回导逐文件去重、stream/download 的 file_path 可见性校验此前每请求全表扫描；两索引均 WHERE deleted = false，与 ORM Audio.__table_args__ 对齐；autocommit 逐条 CREATE INDEX CONCURRENTLY（不阻塞写），已存在即 SKIP，留 invalid 索引时打印 DROP 命令并以非零码退出；默认 dry-run，须在 ㊽ INT-1741 ANALYZE 之前）
python scripts/migrations/202611/normalize_report_status_int2238.py --apply  # ㊾-5 test_reports.status 历史混值归一（INT-2238：该列曾被 pending/generating/completed/failed 与 draft/published 两套词表混写，统计只认 published 导致漏计、页面恒「草稿」；代码侧已统一为 ReportStatus 枚举，本步把 completed→published、其余非标准值→draft；只命中非标准值行，幂等；纯数据 UPDATE、无 DDL；默认 dry-run，引导链须在 ㊽ INT-1741 ANALYZE 之前）
python scripts/migrations/202611/add_agent_runtime_tables.py --apply  # ㊾-8 agent_service 运行底座七表（INT-2451 / 落地方案 §10：agent_session / agent_run / agent_run_event / agent_step / agent_tool_call / agent_artifact / agent_context_snapshot；含 (run_id, sequence) / (run_id, tool_call_id) / idempotency_key 唯一约束与会话/运行索引；agent_approval 由 ㊾-11 INT-2466 另建；幂等，表/索引 IF NOT EXISTS、约束先查 pg_constraint；全新库 create_all 已含为全 SKIP；默认 dry-run，引导链须在 ㊽ INT-1741 ANALYZE 之前）
python scripts/migrations/202611/add_agent_llm_provider_table.py --apply  # ㊾-8.1 agent_llm_provider 用户模型供应商密钥库（INT-2488 / §6.4 / §10：Key 只存 AES-256-GCM 密文 + 掩码；索引 (owner_id, tenant_id, is_default) / (owner_id, status)，部分唯一索引 (owner_id, tenant_id) WHERE is_default AND status <> 'DELETED'；幂等，全新库 create_all 已含为全 SKIP；默认 dry-run，引导链须在 ㊽ INT-1741 ANALYZE 之前）
python scripts/migrations/202611/add_agent_run_provider_id.py --apply  # ㊾-8.2 agent_run 补 provider_id 列（对话页供应商下拉；可 NULL、存量不回填；幂等，列已存在即 SKIP，全新库 create_all / ㊾-8 已含为全 SKIP；须在 ㊾-8 之后、㊽ INT-1741 ANALYZE 之前）
python scripts/migrations/202611/add_agent_tool_call_result_code.py --apply  # ㊾-9 agent_tool_call 补 result_code 审计列（INT-2453 / 方案 §6.3：审计行 run_id / tool / args_hash / decision / latency / result_code 齐全；列可 NULL、存量不迁移；幂等，列存在即 SKIP，全新库 create_all 已含为全 SKIP；须在 ㊽ INT-1741 ANALYZE 之前）
python scripts/migrations/202611/drop_agent_redundant_indexes_int2516.py --apply  # ㊾-10 agent_step / agent_context_snapshot 冗余索引下线（INT-2516：`ix_agent_step_run (run_id, "index")` / `ix_agent_context_snapshot_run (run_id, version)` 与同列同序唯一约束完全重复，纯写放大；ORM Index(...) 与 ㊾-8 的 INDEXES 清单已同步移除，本步兜底删存量库；按「索引名 + 定义」双匹配才 DROP，覆盖的唯一约束索引缺失时跳过并 WARN；DROP INDEX IF EXISTS 幂等，全新库为全 SKIP；默认 dry-run，须在 ㊾-8 之后、㊽ INT-1741 ANALYZE 之前）
python scripts/migrations/202611/add_agent_approval_table.py --apply  # ㊾-11 agent_approval 写操作审批单（INT-2466 / 方案 §9.4 / §10：proposal / diff / status / expires_at / decided_by / decided_at / decision_permissions；唯一约束 (run_id, tool_call_id)、索引 (status, expires_at) / (run_id, created_at)；幂等，表/约束/索引 IF NOT EXISTS、约束先查 pg_constraint，全新库 create_all 已含为全 SKIP；默认 dry-run，引导链须在 ㊽ INT-1741 ANALYZE 之前）
# ── 202612 ──────────────────────────────────────────────
python scripts/migrations/202612/add_perf_resilience_indexes.py --apply  # ㊾-19 Perf P3 列表/模糊检索索引：test_tasks/test_cases/test_reports 补 (deleted, created_at DESC, id) 排序复合索引 + favorites(entity_type, entity_id) + pg_trgm GIN 索引（tasks/test_cases/audios 名称/描述及 test_cases.id，局部 WHERE deleted=false）。全部 CREATE INDEX CONCURRENTLY（autocommit、不阻塞写），已存在即 SKIP，留 invalid 索引时非零退出并打印 DROP 命令；pg_trgm 无超级用户权限时 WARN 并跳过 trgm 索引（排序/收藏索引照常建），DBA 安装扩展后重跑即可；默认 dry-run，须在 ㊽ INT-1741 ANALYZE 之前（lock_timeout 默认 5s，可用 DB_MIGRATION_LOCK_TIMEOUT_MS 调大，繁忙库建议低峰执行或调大后重跑；未设 DATABASE_URL/DATABASE_URI 会回落默认共享库连接串并 WARN，--apply 前必须显式指定目标库）
# ── 统一配置种子（引导链末尾，ANALYZE 之前）──────────────────────────────
python scripts/seed.py                 # 预览（只读，不写库）
python scripts/seed.py --apply         # 执行：RBAC / 用户 / 算法定义与参数 / 评估维度与参数 /
                                       # 参数映射 / 参数策略与绑定 / 系统选项 / 实验室与设备（含逻辑音箱组）
                                       # 数据源 scripts/seed_data.json（本机库只读导出的活跃行快照）
# ── 档4 M1（INT-1995，独立窗口，不进 docker 引导链）──────────────────────
python scripts/migrations/202610/drop_report_cases_payload_columns_int1995.py --apply --confirm-read-path --confirm-backup --strict-24h  # ㊽-9 report_cases 九字段 payload 列 + idx_report_cases_category DROP + VACUUM FULL + ANALYZE（INT-1995 / 档4 M1；**破坏性 DDL + VACUUM FULL 长持锁，须低峰独立窗口 + 备份预案，由部署卡单独执行**；默认 dry-run，--apply 必须带 --confirm-read-path / --confirm-backup；列已删后 --apply --force-vacuum 可续跑压缩）
python scripts/migrations/202610/sweep_report_case_snapshots_int1995.py --apply  # ㊽-10 report_case_snapshots 孤儿快照低频 sweep（INT-1995；**必须在 hard_delete_expired 之后跑**，建议月度 / 手动；子查询显式滤 NULL——PG NOT IN 遇 NULL 返回空集一条都删不掉；不建 refcount 列；默认只打印孤儿统计）
```

> ✅ **2026-09-07 全量迁移记录**：当前环境已执行 ①③④⑧（`remove_foreign_keys_and_soft_delete` 12 步 + `add_audit_columns` 补 24 处 + `add_reevaluated_at` + `add_pass_threshold_to_eval_params`），执行后 `UndefinedColumn` 类报错全部消除。②⑤⑥⑦⑨ 视功能需要执行。

> ✅ **2026-10-10 修复记录（INT-88）**：运行库（疑似晚于迁移重建，`create_all` 按 ORM 重新带出约束）残留 56 个外键、`test_case_groups.name` 唯一约束，且 202608 ① 的 Step 11 / Step 12 索引缺失——软删除重建类用例（tests/api）违反 FK。已执行 ⑯ 补删全部残留 FK（应用层管理引用完整性，202608 既定设计）、补建缺失索引；例外保留 `algorithm_definitions_type_key`（algorithm_definitions.type 完整唯一约束，fix_partial_unique_indexes.py 注明有意保留）。同批补执行 ⑯ 之外发现的未生效迁移 `202610/add_api_device_adapter_columns.py`（INT-68 三列）。同批核对确认 202608 ① 的 Step 2/3/6/7/8/9/10 在运行库均已生效；Step 4 为数据修复类语句，不在本次结构修复范围。

> ✅ **2026-10-12 修复记录（INT-156）**：快照恢复库 users 表为旧 schema（`password_hash`/`email` NOT NULL + legacy `role` NOT NULL，表 0 行），dev 登录引导建号必败（NotNullViolation，阻塞 INT-144 推送）。已对运行库执行 ㉑ `--apply`：password_hash/email 置 nullable、legacy role 列删除（表空无数据，0 行需回填）、种子 dev_user（role_id=1 admin，bcrypt 哈希）。验收实测 12:49：加密登录 200 + access_token、带 token `GET /api/v1/published-tasks` 200、重复登录幂等（users 保持 1 行）。同批在临时库完成红-绿自测（迁移前真实 handler 复现 NotNullViolation / 迁移后 OAuth 建号、bcrypt 校验、三遍幂等全过）。

> ✅ **2026-10-12 修复记录（INT-147 打回 F1）**：UserOAuthBinding PO 新增后存量部署缺 `user_oauth_bindings` 表，`GET/DELETE /oauth/bindings` 直接 500（UndefinedTable）。已补执行 ㉒：运行库执行为全 [SKIP]（验收方当日已按 PO 模型补建该表，脚本回读确认 5 列 + `uq_provider_user` + 双索引与 ORM 一致）；另在临时库完成建表路径验证（dry-run 不落 DDL / 首次执行建表 / 重复执行全 SKIP / 结构与 ORM 逐列比对一致）。

> ✅ **2026-10-18 修复记录（INT-659）**：已发布任务列表 `GET /api/v1/published-tasks` 恒 400（`published_tasks.type` 不存在，INT-638 接线实测发现）。已执行 ㉘：补 `type` 列 [EXEC]（`algorithm_type` 列此前已存在 [SKIP]）、建 `idx_published_task_algorithm_type`、历史快照回填 13 行（type 按快照用例级 device_type 派生 api/e2e，algorithm_type 取快照 algorithmType）。重复执行全列 [SKIP]、回填仅触碰 algorithm_type 为 NULL 的行（快照无 algorithmType 的行写出 NULL 值无变化，幂等无报错）。同批修正 ⑯ `drop_task_type_and_testcase_test_type.py` 反向冲突：`DROP_COLUMNS` 移除 `('published_tasks', 'type')`（INT-148 裁定该列保留），dry-run 确认不再尝试删除该列；本次运行库实测该脚本 dry-run 全 [SKIP]（test_tasks.type / test_cases.test_type 此前已删除）。验收实测：真实后端带/不带 `type` 筛选参数 `GET /api/v1/published-tasks` 均恢复 200。

> ✅ **2026-10-18 执行记录（INT-673）**：Report Studio 业务资产 4 表已执行 ㉚（全新库 create_all 已含，执行为全 SKIP；运行库本次全部 APPLY 11 步：4 表 + 7 索引）。同批执行 ⑦ scripts/seed.py（rbac 段） 注册 `report:studio:create/edit/undo/export` 4 码 + tester/algo_engineer 授权矩阵（幂等，重跑 0 新增）。临时库红-绿自测：建表路径 APPLY → 重复执行全 SKIP → 结构逐列与 ORM 对齐 → 销毁。

> ✅ **2026-10-19 执行记录（INT-789）**：任务用例被测设备类型数据回填。⑯ 的 device_type 回填被 `test_tasks.type` 列存在性门控整体 SKIP（运行库该列先删），历史 NULL 行从未补齐 → 任务列表 E2E 任务误显「API测试」。已执行 ㉝ `--apply`：按关系表确定性回填——task_api_relations→http_api、task_device_relations→physical、websocket 前缀→websocket_api，合并容器任务按设计 §3.3 不回填；device_id 一并回填（physical=task_device_relations.device_id / API=task_api_relations.api_id）。运行库本次 ① 0 行 / ② 4154 行 / ③ 0 行：执行前 `device_type` 已全量非 NULL（FEAT 评审前实测 2877 行 NULL；开发自测阶段一次 psycopg2 隐性事务回滚失败使该批提前落为 physical，值符合评审结论"本库全 dev_only"，`device_id` 全量 NULL）；执行后 `device_type` 全量 physical + `device_id` 4154 行全部回填；重复执行三步均 0 行（幂等）。临时库红-绿自测：fresh 库九分支（device-only/api-only/兼有/合并容器/既有值/无关系/ws 前缀/http 前缀/部分迁移态）全断言通过，重跑三步全 0。

> ✅ **2026-10-19 执行记录（INT-806）**：历史审计日志操作人回填 ㉞。运行库 `logs.created_by_user_id` 列已存在（列迁移先行），存量行全 NULL → 按 content JSON `operator_id` 回填（category=auth 审计行；benchmark 行 content 为用户名串无 operator_id，按脚本设计不回填）。dry-run 共 578 行：待回填 452、解析失败/无 operator_id 跳过 126；`--apply` 回填 452 行（全部 category=auth，operator=admin/183 364 行 + 其余 88 行）。执行后 `logs.created_by_user_id` NULL 计数 300,673 → 300,221，auth 行已回填 452；重跑 dry-run 待回填 0（幂等）。数据仅 UPDATE、无 DDL，无需停服务。

> ✅ **2026-10-19 执行记录（INT-844）**：基准线管理操作人 user_id 补齐 ㉟。运行库与隔离库各执行一次：benchmark_sources / benchmark_metric_mappings 补 created_by_user_id + updated_by_user_id、benchmark_baselines / benchmark_reports 补 created_by_user_id + 各 created_by 索引，重复执行全 [SKIP]（幂等）。存量旧 created_by / published_by 字符串列保留（V9.7.10 兼容，客户端自报不再作为操作人依据）。实测（report_service gRPC 直连隔离库）：带 x-user-id 创建数据源/指标映射/导入基线 → 行 created_by_user_id=当前用户；更新映射 → updated_by_user_id 正确；无 metadata（AUTH_MODE=off 等价）→ 列 NULL。同批修复 `list_baseline_versions` 的 Postgres `max(boolean)` 不兼容（is_current 转 int 聚合），此前基线导入在 Postgres 库必败（SQLite 单测未暴露）。

> ✅ **2026-10-13 移植记录（INT-192）**：补齐三族维度 seed（㉓ turn_eval / ㉔ env_judge / ㉕ interruption_v2，V9.7.10 蓝本金标对齐后移植）。运行库执行实测零插入（全原地更新/SKIP，仅 updated_at 移动，逐字段前后比对无差）；临时库（create_all + seed_voice_llm）fresh 路径实测：首轮 25 维/322 参数/110 映射全插入、重跑全 SKIP/更新零插入，临时库终态与运行库金标逐字段等价（含 api_settings deep-equal）后销毁。UPDATE 不写 status：运行库「逐轮三分类评估」status=FALSE 为现状保留（fresh 库该维为启用态，验收方如判定需对齐可手工关闭）。三个脚本依赖 ⑪ seed_voice_llm 先行（param_mappings/关联外键引用 algorithm_definitions）。



## ⚠️ 执行须知

1. **先停服务再执行**。`ALTER TABLE` / `DROP CONSTRAINT` 需要 `ACCESS EXCLUSIVE` 锁，服务运行期间会持有表锁导致迁移**无限期阻塞**（真实踩坑：`DROP CONSTRAINT` 卡死在锁等待）。已连接的空闲连接也可能阻塞 DDL，必要时重启服务释放连接。
2. **连接串**：默认连 `postgresql://intelligent_audio_test:***@localhost:5432/intelligent_audio_test`。非默认环境通过环境变量指定：
   - 多数脚本读 `DATABASE_URI`；
   - `add_audit_columns.py` 读 `.env` 的 `DATABASE_URL`（支持 `--dry-run`）；
   - `fix_audio_tags_types.py` **硬编码** `postgres/postgres@localhost`，环境不同需先改脚本。
3. **验证结果**：`python scripts/migrations/202608/add_audit_columns.py --dry-run` 输出"所有表均已包含审计列，无需迁移"即结构完整。
4. 部分脚本用法特殊：`fix_partial_unique_indexes.py` 默认 dry-run，需 `--apply` 才真正执行；`add_laboratory_tables.py` 支持 `--dry-run` / `--step N`；统一种子 `scripts/seed.py` 默认只读预览，需 `--apply` 才写库，`--only <段>` 只跑指定段（rbac / users / system / algorithm / evaluation / profiles / environment）。

## 生产环境（`DB_BOOTSTRAP_PROFILE=prod`）

`docker/db_bootstrap_entrypoint.py` 默认是 dev 口径（完整引导链，含统一种子 `scripts/seed.py` 与数据迁移）。**生产禁止直接使用默认档**：

- 生产库的算法参数、评估参数、设备参数与映射是金标，不允许被 seed 或数据迁移改写；
- 用 `DB_BOOTSTRAP_PROFILE=prod` 只执行结构 DDL 白名单（默认拒绝，未列入的步骤一律跳过）。
  **Docker 栈必须同时设 `docker/.env` 的 `DB_BOOTSTRAP_PROFILE=prod`**（compose 的
  `db_bootstrap.environment` 已透传该变量，缺省 `dev`）——否则每次 `docker compose up`
  都会按 dev 全链执行 `scripts/seed.py --apply`，用 `scripts/seed_data.json` 回写生产配置：

  ```bash
  DB_BOOTSTRAP_PROFILE=prod DATABASE_URI=... python docker/db_bootstrap_entrypoint.py
  ```

- `add_param_profiles_scope.py` 在 prod 档自动降级为 `--apply --ddl-only`（只建表/索引、补 `deleted` 默认值，不搬数据、不软删算法级行、不回填绑定）；
- 统一种子 `scripts/seed.py` 在 prod 档**只跑 rbac 段**（权限点 / 角色 / 角色-权限映射，属系统基线），
  其余段（users / system / algorithm / evaluation / profiles / environment）不跑；
- 以下脚本在 prod 档**永不执行**，需要时由 DBA 在变更窗口单独评估后手工执行：
  `fix_voice_llm_reference_params_definitions`、
  `backfill_result_type_channel_*`、`migrate_device_params_to_profiles`、
  `associate_devices_to_default_lab`、
  `normalize_report_status_int2238`、`restore_api_algorithm_level`；
- `add_pg_stat_statements_int1783.py` 也**不在** prod 白名单：`CREATE EXTENSION` 需要超级用户，生产业务账号无此权限（2026-11-02 副本演练实测整链失败）。该扩展由 DBA 用超级用户单独安装，不属于业务上线阻塞项；
- 也可沿用 `docker-compose.simprod.yml` 的 `db_bootstrap: command: ["true"]` 整体关闭，
  再由变更窗口单独跑 prod 档；
- 部署前后各做一次有效行数/内容比对：`algorithm_api_params`、`param_mappings`、
  `algorithm_device_params` 应保持不变（只允许新增空表/列/索引）。

### 生产副本演练（上线前必做）

`create_all` 只建缺失的表，**不会给已有表补列**。生产库 schema 落后于模型时，新代码一读就会 `UndefinedColumn`。2026-11-02 用最新生产热备做演练，查出并已补入引导链的结构缺口：

| 缺口 | 补齐脚本（③.1~③.6） |
|------|----------------------|
| `users.display_name` | `add_users_display_name.py` |
| `apis.proxy_type` / `proxy_url` | `add_api_proxy_columns.py` |
| `categories` / `dimensions.deleted_by_user_id` | `add_evaluation_deleted_by_int841.py` |
| `tags` / `tag_categories` / `test_case_groups.deleted_by_user_id` | `add_tag_operator_columns_int840.py` |
| `evaluation_strategies` 表 + `test_cases.strategy_id` / `strategy_overrides` | `add_evaluation_strategies_int590.py` |
| `test_result_reviews` 表 + `test_results` 复核/剔除列 + `report_summaries.review_count` | `add_test_result_reviews_int340.py` |
| `test_results.excluded` / `excluded_by_user_id` / `excluded_at` | `add_result_excluded_columns_int305.py` |
| `test_tasks` 列表索引 4 条（status / algorithm_type / created_at / status+deleted） | `add_task_list_indexes.py`（202611） |

顺序约束（演练实测，错了就整链失败）：

1. `add_visibility_columns_int423.py` 必须在 `remove_foreign_keys_and_soft_delete.py` **之前**——否则后者建 `(created_by_user_id, visibility)` 索引时列不存在；
2. `add_param_profiles_scope.py --apply --ddl-only` 必须在 `add_device_id_scope.py` **之前**——后者依赖 `param_profiles` 已存在；
3. `add_timestamp_db_defaults.py` 必须在 `scripts/seed.py`（rbac 段）**之前**——存量库 `permissions.created_at` 无 DB 默认值，早跑会 `NotNullViolation`；
4. `scripts/seed.py`（rbac 段）必须在 `fix_users_schema_drift.py` **之前**——后者依赖 `roles` 才能种子管理员；
5. 全量 `scripts/seed.py` 必须排在全部结构 DDL / 数据迁移之后、`analyze_stale_statistics_int1741.py`（末位）之前。

演练验收口径：

- 全链 rc=0，且**二次重跑**仍 rc=0（每套部署都会重跑引导链，幂等是硬要求）；
- ORM 元数据与库结构 diff 为 0：缺表 0、缺列 0（用全部 PO 模型对比 `information_schema`）；
- 金标表行数不变：`algorithm_api_params` 0、`algorithm_device_params` 6、
  `algorithm_reference_params` 3、`param_mappings` 138（case 80 / device 42 / reference 16）。

### 生产变更窗口必做的数据步骤（RBAC 自动 + 6 步手工）

`scripts/seed.py --apply --only rbac` 已进 prod 档白名单（权限点 / 角色 / 角色-权限映射，幂等），由引导链自动执行；
其余 6 步由 DBA 在变更窗口**按序**手工执行（均幂等）：

```bash
export DATABASE_URL=... DATABASE_URI=...   # 生产业务账号；LAB_NAME 与部署口径一致（缺省 lab-a）
# ①~③ 存量业务数据补齐
python scripts/migrations/202611/associate_devices_to_default_lab.py --apply
python scripts/migrations/202610/backfill_result_type_channel_20261029.py --apply
python scripts/migrations/202610/migrate_cases_to_speaker_groups.py          # 用例实体音箱引用 → 逻辑音箱
# ④ 引导管理员（二选一）
#    A. 走「首个注册用户即管理员」：跳过本步（空库 + 自助注册 → admin）
#    B. 预置管理员：显式给强密码执行；之后注册的用户都是 guest
#    prod 档未显式给 DEV_DEFAULT_PASSWORD 时本脚本自动跳过（不用缺省密码建号）
DEV_DEFAULT_PASSWORD='<强密码>' python scripts/migrations/202610/fix_users_schema_drift.py --apply
# ⑤ 设备参数下沉为 scope=device 策略（算法级行保留作兜底层）
python scripts/migrations/202611/migrate_device_params_to_profiles.py --apply
# ⑥ 存量音频源文件 → 对象存储（只上传对象，不改 DB）
#    生产源文件在 D:/00_static/static/audios（脚本默认主根）；
#    主根找不到时按同一相对路径回退 C:\S2TT\...
python scripts/migrations/202610/migrate_audios_to_oss.py --dry-run
python scripts/migrations/202610/migrate_audios_to_oss.py
```

> ⚠️ 原「逻辑音箱补建」与「登录提供方（华为云 OAuth）」两步随 19 个 `seed_*.py` 一并删除，
> 统一快照种子 `scripts/seed.py` **没有等价的生产脚本**：它的 `environment` / `system` 段写的是
> 开发库快照（设备 / API / 实验室 / 自定义 OAuth 提供方），不能对生产执行。这两项如需在生产补齐，
> 须由 DBA 手工 SQL 或在管理后台维护。

| 步骤 | 作用 | 不做的后果 |
|------|------|-----------|
| （自动）`scripts/seed.py --only rbac` | prod 档自动写权限点、角色、角色-权限映射 | 无权限/角色，登录后全部 403 |
| （自动）存量库索引/种子补齐 | `add_system_options_table`（11 条默认 KV）、`fix_users_email_unique --apply`（`uq_users_email`）、`add_logs_query_indexes_int1468`（lower() 函数索引）、`add_test_cases_group_id_index_int1470`（分组计数索引） | 设置项为空、邮箱可重复、日志检索与用例分组统计走全表扫描 |
| `associate_devices_to_default_lab` | `laboratories` 为空时建实验室，未归属设备/播放设备挂上 | 实验室页空、逻辑音箱无法绑设备、任务按实验室路由无实验室可选 |
| `backfill_result_type_channel_20261029` | 按通道回填 `test_results.result_type` | 存量结果全落「待补充」，按类型筛选/报告候选行退化 |
| `migrate_cases_to_speaker_groups` | 用例 `playback_device_id` → `playback_speaker_group_id(s)` | 用例仍引用实体播放设备，与现行模型不一致 |
| `fix_users_schema_drift --apply` | `users` 为空时种子引导管理员 | 方案 B 才有意义；方案 A 跳过，首个注册用户即 admin |
| `migrate_device_params_to_profiles` | 建 `scope=device` 的 `default` 策略并绑定设备 | 设备参数页「策略层」恒空，只能吃算法级兜底 |
| `migrate_audios_to_oss` | 按 `audios.file_path` 作 key 上传本地源文件 | `GET /audios/{id}/stream` 预签名 404，音频播不了 |

实测（1101 干净副本从头）：结构 56 步 + 数据 8 步全绿；`laboratories` 1、逻辑音箱 12/条目 12、
`result_type` e2e 4583 + 待补充 1、用例改写 649 条（1303 处，残留 0）、`permissions` 130、`roles` 5、
`role_permissions` 181、`param_profiles` 1 / 策略参数 6 / 策略映射 42 / 设备绑定 5、
音频 `local_found=1953 / missing_local=0`；金标 `algorithm_device_params` 6、`param_mappings` 138 不变。
方案 A 另经应用层实测：空库首个注册用户 → admin，第二个 → guest。

## 统一配置种子

| 文件 | 用途 |
|------|------|
| [../seed.py](../seed.py) | 统一配置种子入口：按自然键幂等 upsert，全程单事务，默认只读预览，`--apply` 才写库，`--only <段>` 只跑指定段 |
| [../seed_data.json](../seed_data.json) | 数据快照：本机库只读导出的**活跃**配置与环境数据（软删行不导出） |

覆盖段与表：

- `rbac`：`permissions` / `roles` / `role_permissions`
- `users`：`users`（密码哈希 / 邮箱 / oauth_* 脱敏为 NULL，且**只在 INSERT 时写**，重跑不抹掉库内真实凭据）
- `system`：`system_options` / `languages` / `custom_oauth_providers` / `tag_categories` / `benchmark_metric_mappings`
- `algorithm`：`algorithm_groups` / `algorithm_definitions` / `algorithm_api_params` / `algorithm_device_params` / `algorithm_reference_params` / `case_algorithm_params`
- `evaluation`：`categories` / `dimensions` / `evaluation_dimension_params` / `algorithm_dimension_relations` / `param_mappings` / `evaluation_strategies`
- `profiles`：`param_profiles` / `param_profile_params` / `param_profile_mappings` / `api_param_bindings` / `device_param_bindings`
- `environment`：`laboratories` / `devices` / `apis` / `api_rms_spl_mappings` / `playback_devices` / `spl_mappings` / `playback_speaker_groups` / `playback_speaker_group_items`

行为约定：

- 引用一律按自然键重新解析（维度 / 角色 / 设备 / API / 策略 / 实验室），不写死 id，全新库与存量库都能跑；
- 命中已有行则 UPDATE、未命中才 INSERT，从不 DELETE；同键软删行会被复活（`deleted` 置回 false）；
- 循环引用列（`dimensions.parent_dimension_id` / `playback_devices.current_spl_mapping_id` / `apis.rms_spl_mapping_id` / `param_profiles.cloned_from`）先不写，全部表处理完再回填；
- 脱敏列只在 INSERT 时写：`apis.meta` / `apis.api_endpoints` 内的密钥为 `<YOUR_API_KEY>` 占位；
- 连接串取 `DATABASE_URI`（兼容 `DATABASE_URL`），未设置直接失败，不连默认库。

> 原 19 个 `seed_*.py`（202608/202609/202610/202611）已删除，其数据全部并入本快照。

## 脚本明细

### 202608 — 结构基线与软删除改造

| 脚本 | 用途 | 关键操作 |
|------|------|----------|
| [remove_foreign_keys_and_soft_delete.py](202608/remove_foreign_keys_and_soft_delete.py) | 结构基线（12 步） | 删除全库 53 个外键约束；补 `deleted`/`deleted_at` 软删除列；补 `created_by_user_id`/`updated_by_user_id` 审计列；建 RBAC / OAuth 表；建软删除与外键列索引 |
| [add_laboratory_tables.py](202608/add_laboratory_tables.py) | 实验室扩展 | 建 `laboratories`、`task_laboratory_relations`；给 devices / playback_devices / test_results / task_case_relations / logs / task_device_relations 加 `lab_id` 及索引（spl_mappings 不加；test_cases 的 lab_id 存 config JSONB） |
| [add_audit_columns.py](202608/add_audit_columns.py) | 审计/软删除列兜底 | 以 ORM 元数据为准，逐表补齐剩余 `deleted`/`deleted_at`/`created_by_user_id`/`updated_by_user_id`（含 task_tags、test_case_tags 等关联表）并建索引；支持 `--dry-run` 预览缺失清单 |
| [add_reevaluated_at.py](202608/add_reevaluated_at.py) | 重新评估功能 | `test_tasks` 加 `reevaluated_at` / `reevaluation_count` |
| [fix_audio_tags_types.py](202608/fix_audio_tags_types.py) | 类型修复 | `audio_tags` 审计列 VARCHAR(36) → BIGINT（历史临时脚本遗留）；⚠️ 连接串硬编码 |
| [fix_partial_unique_indexes.py](202608/fix_partial_unique_indexes.py) | 唯一约束与软删除冲突 | 将 UniqueConstraint 替换为部分唯一索引（`WHERE deleted = false`），软删除记录不再占用唯一键；默认 dry-run，`--apply` 执行 |

> 原 202608 的 RBAC 种子脚本及 202609/202610/202611 的全部 `seed_*.py`（共 19 个）已删除，
> 种子统一到 [../seed.py](../seed.py) + [../seed_data.json](../seed_data.json)，见下文「统一配置种子」。

### 202609 — 评估维度与算法（结构列）

| 脚本 | 用途 |
|------|------|
| [add_pass_threshold_to_eval_params.py](202609/add_pass_threshold_to_eval_params.py) | `evaluation_dimension_params` 加 `pass_threshold` 列（评估通过阈值） |
| [add_task_case_device_type.py](202609/add_task_case_device_type.py) | `task_case_relations` 加 `device_type` / `device_id` / `lab_id` 列及索引（执行域 P0：用例级设备路由 + 实验室扩展列） |
| [add_published_tasks.py](202609/add_published_tasks.py) | 任务发布功能：建 `published_tasks` 表（不可变版本快照/版本链/归档）；`test_tasks` 加 `execution_source` / `published_task_id` / `published_task_version` 追溯列；`published_tasks.report_snapshot` 冻结报告列 |

### 202610 — Benchmark 排行（D1 双轨排行）

| 脚本 | 用途 |
|------|------|
| [add_timestamp_db_defaults.py](202610/add_timestamp_db_defaults.py) | 时间戳列 DB 级 DEFAULT 对齐（INT-47）：以 ORM 元数据为准，对缺失 DB 级默认值的 created_at/updated_at 等时间戳列 `SET DEFAULT now()`；既有库对齐用，全新库（PO 已带 server_default）为 no-op；幂等，支持 `--dry-run` |
| [add_benchmark_tables.py](202610/add_benchmark_tables.py) | 建 `benchmark_rankings`（排行 ReadModel）/ `benchmark_metric_mappings`（指标映射单一事实源，含设计文档 §5.1 默认映射种子 13 条）/ `benchmark_sources`（外部基线数据源）/ `benchmark_baselines`（外部基线条目，导入即不可变版本快照）/ `benchmark_reports`（Benchmark 报告发布记录第五表，INT-481：发布即排行快照）五表及索引；支持 `--dry-run` |
| [add_device_management_tables.py](202610/add_device_management_tables.py) | 建 `device_groups`（设备分组，含组名未删除部分唯一索引并发兜底）/ `device_group_members`（成员关联，组内设备唯一）/ `device_status_events`（状态历史：在线/离线/健康检查/操作事件）/ `device_alarm_rules`（告警规则：离线时长/健康失败次数/CPU/内存/电池阈值）/ `device_alarms`（告警记录与确认流）五表及索引，DDL 与 device_service ORM 元数据逐列对齐；支持 `--dry-run` |
| [drop_task_type_and_testcase_test_type.py](202610/drop_task_type_and_testcase_test_type.py) | 废弃字段收尾（INT-79/差异#2） | 先按 `test_tasks.type` 回填 `task_case_relations.device_type`（api→http_api / e2e→physical / 其他→physical），再 DROP `test_tasks.type` / `test_cases.test_type`；`published_tasks.type` **保留不删**（INT-148 裁定，见 add_published_task_type_algorithm_type.py）；幂等（列已删即 SKIP）。⚠️ 回填被 `test_tasks.type` 列存在性门控——运行库该列先删即整体 SKIP，历史 NULL 行由 INT-789 ㉝ 按关系表补齐 |
| [fix_leftover_foreign_keys_and_indexes.py](202610/fix_leftover_foreign_keys_and_indexes.py) | 修复 202608 基线未生效的残留约束（INT-88） | 动态枚举并删除全库残留外键（应用层管理引用完整性，含多轮 lock_timeout 重试，被长事务阻塞时跳过并汇总）；删 `test_case_groups.name` 单列唯一约束；补建 202608 Step 11 外键替代索引清单与 Step 12 `deleted_at` 部分索引（动态枚举含 deleted/deleted_at 列的表）。例外保留 `algorithm_definitions_type_key`；支持 `--dry-run` |
| [add_api_rms_spl_mappings.py](202610/add_api_rms_spl_mappings.py) | 建 `api_rms_spl_mappings` 表 + `apis.rms_spl_mapping_id` 列（INT-61，UC-0902） | 被测 API 数字域 RMS→SPL 灵敏度映射表（API 1:N，与 E2E SPLMapping 物理域对称）及默认映射指针列；幂等，支持 `--dry-run` |
| [add_api_output_types.py](202610/add_api_output_types.py) | `apis` 加 `output_types` 列（INT-74） | 多模态输出类型 JSON 数组（OutputType 枚举值子集）；幂等，支持 `--dry-run` |
| [add_api_device_adapter_columns.py](202610/add_api_device_adapter_columns.py) | `apis` 加 `device_type` / `adapter_class` / `audio_config` 列（INT-68，UC-0901） | 被测设备类型（默认 http_api）/ 指定适配器类名 / 目标音频格式 JSON（未配置回退默认）；幂等，支持 `--dry-run`。**提测/上线窗口需人工执行**（INT-68 验收遗留提示：本环境已于 2026-10-10 随 ⑯ 修复批次补执行） |
| [cleanup_compare_report_audios_dup.py](202610/cleanup_compare_report_audios_dup.py) | 存量对比报告 `report_cases.audios` 重复对象清洗（INT-135） | INT-134 修复前落库的 comparison / secondary_comparison 报告 audios 内同一 dict 重复入列；对象级去重（保首见、保顺序，与修复后生成侧口径一致），只写 audios 字段，幂等；`--apply` 前自动备份受影响行并留档执行记录。**本环境 2026-10-11 dry-run 核查 0 受影响**（2 个存量对比报告由旧生成路径产出，不含缺陷形态数据），无需执行 |
| [add_trash_operator_and_favorites.py](202610/add_trash_operator_and_favorites.py) | CUD 操作人列 + 收藏表（INT-141） | `test_tasks`/`test_cases`/`test_reports` 补 `deleted_by_user_id`（幂等兜底补 `created_by_user_id`/`updated_by_user_id` 及索引）；建 `favorites`（task_service 管 task\|testcase）与 `report_favorites`（report_service 管 report；单库部署下 Base.metadata 表名全局唯一，不能同名复用），(user_id, entity_type, entity_id) 唯一；幂等，支持 `--dry-run` |
| [fix_users_schema_drift.py](202610/fix_users_schema_drift.py) | users 表旧 schema 漂移收敛 + dev 引导用户种子（INT-156） | 快照恢复/旧库升级场景 users 表与 ORM 模型漂移导致任何建号必败：① `password_hash` ② `email` 置 nullable（对齐 user_models.py）；③ legacy 列 `role` 按 `roles.name` 回填 `role_id` 后 **DROP COLUMN**（⚠️ 破坏性：原值删除，代码与 202608 后数据均以 role_id 为准）；④ users 表为空时种子 dev 引导用户（`DEV_DEFAULT_USERNAME`/`DEV_DEFAULT_ROLE`/`DEV_DEFAULT_PASSWORD` 环境变量可覆盖，默认 dev_user/admin/dev_password，bcrypt 哈希）。幂等（默认 dry-run，`--apply` 执行），全新库 ①②③ 为 no-op |
| [add_user_oauth_bindings.py](202610/add_user_oauth_bindings.py) | 建 `user_oauth_bindings` 第三方账号绑定表（INT-147 打回 F1） | 第三方身份绑定（user_id BIGINT / provider_id INTEGER / provider_user_id VARCHAR(255) / created_at）；`uq_provider_user (provider_id, provider_user_id)` 唯一约束——一个第三方身份至多绑定一个本地用户；索引 `ix_binding_user(user_id)` / `ix_user_oauth_bindings_provider_id(provider_id)`；无外键（应用层管理引用完整性）；幂等（缺约束自愈），支持 `--dry-run`；DDL 与 auth_service `UserOAuthBinding` ORM 元数据逐列对齐 |
| [backfill_report_snapshot_freeze.py](202610/backfill_report_snapshot_freeze.py) | 存量已发布任务 `report_snapshot` 补冻结（INT-258） | 发布快照语义修正为「引用 + 冻结双轨」（冻结报告管理生成的真实报告 7 表渲染数据 + sourceReportId 引用）：report_snapshot 为空且源任务有未删报告 → 补冻结；存量 v1 旧结构且源报告仍在 → 升级 v2；无报告/无源任务 → 保持空态（v1 快照且报告已不在的保留原数据）；复用 task_service `freeze_report_snapshot` 单一事实源；幂等（schemaVersion=2 一律 SKIP）；默认 dry-run，`--apply` 执行 |
| [cleanup_reeval_ghost_round_rows.py](202610/cleanup_reeval_ghost_round_rows.py) | failed 重评幽灵失败逐轮行清理（INT-364，移植 V9.7.10 f02ba75e 同名脚本） | 删除「逐轮失败（round_number 非空 + failed）+ 同 (result, dimension) 整体行已 completed」的幽灵行——E2E 每轮未配评估维度 + per_round 投影残留 failed 行场景下用例被永久判 failed；随附将不再有失败维度行的用例 TaskCase 恢复 completed、限定 `--task-id` 时同步任务统计；代码侧修复（failed 重评提交前清幽灵行）已随实现落地，本脚本处理存量历史数据；缺省全库扫描（任务过滤 `%(task_id)s IS NULL OR 列 = %(task_id)s`，None 绑定 NULL 恒假的静默失效已修，审计 P3 回归 tests/unit/migration/test_int364_cleanup_script_full_db_mode.py）；幂等，默认 dry-run，`--apply` 执行 |
| [add_uq_task_case_route_int604.py](202610/add_uq_task_case_route_int604.py) | task_case_relations (task, case, 路由) 唯一索引（INT-604 混选前置 + 评审①补录） | 同一用例可同时存在设备侧/API 侧多条 TaskCase，但 (task_id, test_case_id, COALESCE(device_type,''), COALESCE(device_id,'')) 不得重复；**建索引前先查重**——历史无 DB 唯一约束，理论存在 (task,case) 重复行，检测到即 ABORT 并列出重复行（交人工去重），避免唯一索引创建失败；幂等（索引已存在即 SKIP），支持 `--dry-run` |
| [add_cherry_pick_source_result_type_int577.py](202610/add_cherry_pick_source_result_type_int577.py) | 挑选合并购物车/挑选集条目补 `source_result_type` 列（INT-577 §11-5） | `cherry_pick_cart_items` / `cherry_pick_set_items` 各补 `source_result_type VARCHAR(50) NULL`（购物车/挑选集条目来源结果类型快照；依赖 INT-339 `add_cherry_pick_tables_int339.py` 建表先行）；幂等（逐列 information_schema 检查），支持 `--dry-run` |
| [backfill_log_operator_int806.py](202610/backfill_log_operator_int806.py) | 历史审计日志操作人回填（INT-806 可选回填） | `created_by_user_id` 为 NULL 的 category∈{auth,benchmark} 审计行：content 可解析为 JSON 且含 `operator_id`（int>0）→ 回填 `created_by_user_id=operator_id`，使「仅自己」上线即有数据；解析失败/无 operator_id 放弃不阻塞（已核验 benchmark 审计 content 为 operator 用户名串、不含 operator_id，实际只覆盖 auth 行）；幂等（非 NULL 行一律 SKIP）；默认 dry-run，`--apply` 执行 |
| [add_evaluation_deleted_by_int841.py](202610/add_evaluation_deleted_by_int841.py) | evaluation categories/dimensions 补软删操作人列（INT-841） | `categories` / `dimensions` 补 `deleted_by_user_id BIGINT NULL`（created_by/updated_by 已由 add_audit_columns 补齐；软删路径无删除人列可写）；补 `created_by_user_id` 索引兜底（幂等）；全新库 create_all 已含，执行为全 SKIP；幂等，支持 `--dry-run` |
| [add_api_proxy_columns.py](202610/add_api_proxy_columns.py) | `apis` 加网络代理两列（INT-839） | `proxy_type VARCHAR(20)`（http/https/socks5/socks5h，NULL=不用代理）+ `proxy_url VARCHAR(255)`（`user:pass@host:port`，不含 scheme，认证段必填）；两列均可 NULL，存量行不迁移数据（老数据 NULL 不报错，回归行为不变）；幂等（逐列 information_schema 检查，列已存在即 SKIP），支持 `--dry-run` |
| [add_access_tokens_table.py](202610/add_access_tokens_table.py) | 建 `access_tokens` 表（INT-1140 Access Token + skill/MCP 鉴权令牌） | 外部 agent/skill/MCP 鉴权令牌：`user_id BIGINT` / `name VARCHAR(100)` / `token_hash VARCHAR(64)`（SHA-256，`uq_access_tokens_token_hash` 唯一）/ `token_hint VARCHAR(10)`（末 4 位掩码）/ `scopes JSON`（RBAC 权限码列表，空=继承用户全部权限）/ `expires_at TIMESTAMP NULL`（NULL=永不过期）/ `status VARCHAR(20)`（enabled\|disabled）/ `last_used_at` / `last_used_ip VARCHAR(50)` / `deleted_at`（软删+status，对齐收藏/回收站语义）；索引 `ix_access_tokens_user_id(user_id)`；无外键；全新库 create_all 已含，执行为全 SKIP；幂等（缺唯一约束自愈），支持 `--dry-run` |
| [add_derived_test_type_int1469.py](202610/add_derived_test_type_int1469.py) | `test_cases` 补执行口径派生列 `derived_test_type`（INT-1469 用例域性能优化） | 用例不存储类型（⑯ 已删 `test_cases.test_type`），执行口径由 config 形态 + 上传双变体名后缀派生；列表/统计/取 ID 原先物化全量 config 后 Python 过滤（1 万用例实测 ~500ms/请求），改为写时物化该列（task_service ORM `before_insert`/`before_update` 统一刷新，口径 = `derive_case_test_type`）后 SQL 等值过滤。列 `varchar(10) NOT NULL DEFAULT 'api'` + 索引 `ix_test_cases_derived_test_type`；回填按值比对只写有差异的行；幂等，默认 dry-run，`--apply` 执行；全新库 `create_all` 已含列与索引 |

| [add_logs_query_indexes_int1468.py](202610/add_logs_query_indexes_int1468.py) | logs 表过滤索引补齐（INT-1468 日志域压测） | 读侧过滤一律走 `lower(level/module/category)`，既有裸列索引匹配不上 → 全表扫描；新增函数索引 `idx_logs_lower_level_id(lower(level), id)` / `idx_logs_lower_module_id` / `idx_logs_lower_category_id`（尾列 id 覆盖 `ORDER BY id DESC` 分页序）与 `idx_logs_task_id_id(task_id, id)`（任务日志合并视图按 id 倒序拉取）；不新增 created_at 索引（读侧从不按 created_at 过滤，业务时间列 time 已有 idx_time）；幂等（`CREATE INDEX IF NOT EXISTS`），支持 `--dry-run` |
| [add_report_export_records_int1555.py](202610/add_report_export_records_int1555.py) | 建 `report_export_records` 报告导出历史表（INT-1555 导出历史接口） | 报告中心「导出历史」页签数据源：`id BIGSERIAL PK` / `report_ids JSON NOT NULL`（导出范围原始 ID 列表）/ `scope VARCHAR(255)`（范围描述：单报告名 / 已选择 N 个报告）/ `format VARCHAR(10)`（csv\|excel\|pdf\|html）/ `status VARCHAR(20)`（done\|failed）/ `error TEXT NULL` / `filename VARCHAR(255) NULL` / `created_by BIGINT NULL`（x-user-id）/ `created_at`；索引 `idx_report_export_created_at(created_at)` / `idx_report_export_created_by(created_by)`；无外键；DDL 与 `report_service` `ReportExportRecord` ORM 元数据逐列对齐；全新库 create_all 已含，执行为全 SKIP；幂等（`CREATE TABLE/INDEX IF NOT EXISTS`），支持 `--dry-run`（INT-1609 为 INT-1565 迁移守卫补的建表迁移） |
| [add_transfer_agent_tables_int1623.py](202610/add_transfer_agent_tables_int1623.py) | 建 `transfer_records` / `transfer_chunks` 传输代理两表（INT-1623 迁移守卫缺口） | `transfer_agent` 的审计流水表与已收分片表：`transfer_records`（19 列：`transfer_id VARCHAR(64)` 幂等去重键唯一索引 / `pkg_type` / `src_zone` / `dst_zone` / `category` / `key` / `file_hash` / `file_size` / `chunk_size` / `meta` / `ttl_seconds` / `ephemeral` / `timestamp` / `signature` / `status` / `final_path` / `created_at` / `updated_at`）与 `transfer_chunks`（6 列 + `uq_transfer_chunk_index(transfer_id, chunk_index)`）；索引 `ix_transfer_records_transfer_id`（UNIQUE）/ `ix_transfer_records_status` / `ix_transfer_chunks_transfer_id`；无外键；DDL 与 `transfer_agent` ORM 元数据逐列对齐；全新库 create_all（INT-1623 起含两表）已建，执行为全 SKIP；幂等（`CREATE TABLE/INDEX IF NOT EXISTS` + 约束存在性检查），支持 `--dry-run` |
| [add_device_kind_int1679.py](202610/add_device_kind_int1679.py) | `device_status_events` 补设备类型列 `device_kind`（INT-1679 播放设备事件串号缺陷） | 播放设备控制事件与测试设备事件共用 `device_status_events.device_id`，而两张源表 id 各自自增、真实库已重叠 → 播放设备的 restart / reset-config / repair 留痕会串进同 id 测试设备的状态历史与监控统计（契约 §1.2 只统计测试设备）。列 `VARCHAR(20) NOT NULL DEFAULT 'test'`（枚举 `DeviceKind`：test / playback），**不加索引**（`ix_status_event_device_time(device_id, created_at)` 已覆盖两条访问路径，kind 只是命中行上的布尔过滤，播放事件基数每日个位数）；回填只命中 `source='operation' AND detail->>'operation' IN ('restart','reset-config','re-enumerate')` 且 `device_kind='test'` 的存量行（测试设备 `DeviceOperation` 取值与之无交集，不误伤）；幂等（列存在即 SKIP、回填按值比对），默认 dry-run，`--apply` 执行 |
| [add_test_result_result_type_int1510.py](202610/add_test_result_result_type_int1510.py) | `test_results` 补结果类型列 `result_type`（INT-1510 §8.2.3 候选行 DB-first 零 OSS；INT-1669 收口） | 阶段 2 candidates 行接口的 `result_type` 改为落库列，请求路径不再按 `result_data_path` 回源对象存储：加列 `varchar(50) NULL`，写时由 `submit()` 物化（优先 `data['result_type']`，否则 `shared.utils.result_data_store.materialize_result_type` 只读 DB 轻量 JSON），存量按同口径回填（只读 DB JSON、不回源 OSS，缺键保持 NULL = 「结果类型待补充」桶，读侧统一输出 `default`）；已纳入 `docker/db_bootstrap_entrypoint.py` `BOOTSTRAP_STEPS` ㊷，**部署须重建 db_bootstrap 镜像**；幂等（列已存在即 SKIP、回填按值比对），默认 dry-run，`--apply` 执行；不建索引（缺值桶 `IS NULL OR = ''` 用不上等值索引） |
| [normalize_api_meta_protocol_int1770.py](202610/normalize_api_meta_protocol_int1770.py) | `apis.meta.protocol` 存量取值归一化（INT-1770 协议词表冲突） | 前端（旧 Vue FormField / 新 Vue deviceFields）写 http/https/ws/wss，适配器维度枚举 `AdapterProtocol` 只认 http/websocket/realtime/any，旧值在建任务选适配器时直接 `ValueError`；代码侧 `registry.infer_protocol` 已按只读兼容映射兜底（https→http、ws/wss→websocket，WARNING 不抛错），本脚本把存量值回写标准词表：只命中 `meta->>'protocol'` ∈ {https, ws, wss}（大小写不敏感）的行，**不改**其它 meta 键、不碰已标准的值；经 `meta::jsonb` 改写回 json（jsonb 规范化会重排键顺序，语义不变）；已纳入 `BOOTSTRAP_STEPS` ㊸（带 `--apply`）；幂等（归一后再次执行命中 0 行），默认 dry-run 打印「归一前后对照 + 事务内回读」后回滚 |
| [add_pg_stat_statements_int1783.py](202610/add_pg_stat_statements_int1783.py) | 安装 `pg_stat_statements` 扩展（INT-1783 PG 观测基线·档 0） | 「库很卡」此前只能凭感受：监控/索引裁决/慢 SQL 复盘都缺数据源。本步只负责库内对象 `CREATE EXTENSION IF NOT EXISTS pg_stat_statements`（已存在即 SKIP），并回读 `extversion` 与四个配置项；`shared_preload_libraries=pg_stat_statements` / `pg_stat_statements.max=5000` / `pg_stat_statements.track=all` / `log_min_duration_statement=500` 落在 `docker/docker-compose.yml` 的 postgres 服务 command（预加载是服务端启动参数，运行期无法补载），库侧读到不一致只 WARN 不阻断；已纳入 `docker/db_bootstrap_entrypoint.py` `BOOTSTRAP_STEPS` ㊹（排在 INT-1741 统计兜底 ㊽ 之前，后者必须仍是最后一步），**部署须重建 db_bootstrap 镜像**；不建表、不写业务数据、不改 shared_buffers / work_mem（档 5 未批准）；默认 dry-run，`--apply` 执行 |
| [add_api_param_field_path_int1747.py](202610/add_api_param_field_path_int1747.py) | `algorithm_api_params` 补输出字段取值路径列 `field_path`（INT-1747 / C2，C0 §9.2 §9.3） | API 输出字段声明（`direction=output`）增加 `field_path VARCHAR(255) NULL`：非空时按点号 + 数组下标（`data.events[0].text`）从厂商原始响应取嵌套值，为空保持「按 `param_code` 取顶层键」的存量行为；执行侧三条 API 链共用 `shared/utils/api_output_extractor.py`，`apis.meta.result_parser` / `asr_mapping` / `trans_mapping` 只在该算法类型零输出声明时逐键兜底。**不加索引**（列只随 `algorithm_type` 的声明表查询被读取，现有部分唯一索引已覆盖）；`lock_timeout` 默认 5s（`DB_MIGRATION_LOCK_TIMEOUT_MS` 可覆盖），失败打印持锁者 pid 而不是排队；已纳入 `BOOTSTRAP_STEPS` ㊺（带 `--apply`）；幂等（列存在即 SKIP），全新库 `create_all` 已含为全 SKIP。回滚：先回退镜像再 `DROP COLUMN` |
| [drop_redundant_indexes_int1784.py](202610/drop_redundant_indexes_int1784.py) | 下线 22 个定义级冗余 btree 索引 + 废弃空表 `report_detail_data`（INT-1784 数据库档1 瘦身） | 只删「定义层面可证明冗余」的两类：同表**同名同定义**的历史重复索引（`audio_algorithm_relations` 2 个、`logs` 的 `idx_logs_task_id`/`idx_task_id`、`test_reports.idx_report_task_id`）与**被同表复合索引列序前缀覆盖**的短索引（17 个，含 `logs` 的 `idx_category`/`idx_level`、各表 `ix_*_created_by_user_id` 等）；`idx_scan=0` 的 273 个索引一律不动（统计被崩溃 reset 过，扫描计数不可信）。安全边界：先按 (表, 索引名) 取 `pg_get_indexdef` 实际定义，与期望定义归一化后逐字比对（**双匹配**），定义不符（加列 / 改 WHERE / 变 UNIQUE）或覆盖索引缺失/列序不构成前缀时**跳过并 WARN**；`report_detail_data` 先用 `to_regclass` 判存在且 `count(*) = 0` 才 DROP TABLE，有数据跳过。索引三个重建源已同步断掉（ORM 的 `Index(...)`/`Column(index=True)`、202608/202610 采索引脚本、本 drop 迁移兜底）；已纳入 `BOOTSTRAP_STEPS` ㊸（排在 INT-1741 ANALYZE 之前，ANALYZE 保持末步），**部署须重建 db_bootstrap 镜像**；幂等（不存在即 SKIP），默认 dry-run，`--apply` 执行 |
| [fix_voice_llm_reference_params_definitions.py](202610/fix_voice_llm_reference_params_definitions.py) | voice_llm 参考参数定义口径订正（INT-2040 参考参数恒为 0） | `algorithm_reference_params` 的 7 行把「segment 字段名」当 `annotation_code`（correct_answer / pause / input_lastword / is_return_to_topic）、把「segment 字段值类型」当 `annotation_format`（text / boolean），而生成器按文档口径拿它们比 audio_service 实返的 `code`（voice_llm）/ `format`（json）→ 行行不匹配、`GenerateReferenceParams` 恒 0 条。按 `(algorithm_type, code)` 定位这 7 行，只订正 `annotation_code → voice_llm`、`annotation_format → json`、`field_path → segments[].<code>` 三列，`param_type` / `merge_mode` / `name` / `help_text` 保留现值，不新增行、不动软删行；已纳入 `BOOTSTRAP_STEPS` ㊽-8（排在 ⑪ `seed_voice_llm` 之后、㊽ INT-1741 ANALYZE 之前，带 `--apply`）；幂等（取值已一致的行不进 UPDATE，重复执行命中 0 行），默认 dry-run 打印「改前 → 改后」对照后回滚；纯数据 UPDATE 无 DDL |
| [drop_report_cases_payload_columns_int1995.py](202610/drop_report_cases_payload_columns_int1995.py) | 档4 M1：DROP `report_cases` 九字段 payload 列 + `idx_report_cases_category` + `VACUUM FULL`（INT-1995） | 报告用例快照外置 M1：九字段内容列（`name` / `description` / `category` / `tags` / `metrics` / `results` / `audios` / `reference_params` / `algorithm_results`）已由 R1（INT-1994）外置到 `report_case_snapshots`，本步删列 + 删 `idx_report_cases_category`（`category` 随列删）+ `VACUUM FULL` + `ANALYZE`（PG 16 只 DROP 不重写不释放磁盘）。**保留** `id` / `report_id` / `test_case_id` / `algorithm_type` / `logs` 五列（SQL 投影 / 谓词 / 体积可忽略）与 4 个指针列。前置门禁：回填门禁 0（无 NULL 指针 / 无悬空）/ 读路径已切快照（`--confirm-read-path`）/ 近 24h 无内容列写入 / VACUUM FULL 前逻辑备份（`--confirm-backup`）。**破坏性 DDL + VACUUM FULL 长持锁：不进 docker 引导链，须低峰独立窗口，由部署卡单独执行**；幂等（列已删即 SKIP，TOAST 未回收 exit 3 要求 `--force-vacuum` 续跑），默认 dry-run，`--apply` 执行 |
| [sweep_report_case_snapshots_int1995.py](202610/sweep_report_case_snapshots_int1995.py) | `report_case_snapshots` 孤儿快照低频 sweep（INT-1995，必须 `hard_delete_expired` 之后跑） | 内容寻址共享表按报告删会打断别的报告解引用，孤儿由 anti-join 回收：`DELETE FROM report_case_snapshots WHERE sha256 NOT IN (SELECT snapshot_sha256 FROM report_cases WHERE snapshot_sha256 IS NOT NULL)`——**子查询显式滤 NULL**（PG `NOT IN` 遇 NULL 返回空集一条都删不掉）；**不建 refcount 列**（软删/搬运/替换/导入四条链路都会让计数漂移，权威引用集合永远可从 `report_cases` 重算）。建议月度 / 手动执行；不进引导链；默认只打印孤儿统计，`--apply` 删除 |

| [add_perf_resilience_indexes.py](202612/add_perf_resilience_indexes.py) | Perf P3 列表排序与模糊检索索引 | `test_tasks`/`test_cases`/`test_reports` 补 `(deleted, created_at DESC, id)` 复合索引、`favorites(entity_type, entity_id)`；`CREATE EXTENSION IF NOT EXISTS pg_trgm` 后建 tasks/test_cases/audios 的 name/description 及 test_cases.id GIN(gin_trgm_ops) 局部索引（WHERE deleted=false）。autocommit 逐条 `CREATE INDEX CONCURRENTLY IF NOT EXISTS`，幂等、留 invalid 索引非零退出；扩展权限不足时 WARN 并跳过 trgm 索引不阻断引导链；默认 dry-run，已进 `BOOTSTRAP_STEPS` ㊾-19 与 prod DDL 白名单；lock_timeout 默认 5s（`DB_MIGRATION_LOCK_TIMEOUT_MS` 可调），繁忙库建议低峰/调大重跑；未显式设置 `DATABASE_URL`/`DATABASE_URI` 时回落默认共享库连接串并 WARN，`--apply` 前必须显式指定目标库 |

> ✅ **2026-10-23 修复记录（INT-1565）**：㊳ 的派生列迁移脚本虽随 INT-1469 落盘（`202610/add_derived_test_type_int1469.py`），但**没接 docker db_bootstrap 引导链** —— `create_all` 只建缺失的表、不给已被 `create_all` 建过的存量表补列，真实库 / 隔离库始终没有 `test_cases.derived_test_type`，task_service 新镜像一重建即 `UndefinedColumn` 400（冒烟门禁 S2）。本卡把该步纳入 `docker/db_bootstrap_entrypoint.py` 的 `BOOTSTRAP_STEPS`（带 `--apply`，脚本默认 dry-run），存量库每次部署自动补列 + 按 `derive_case_test_type` 回填 + 建索引（幂等：列/索引存在即 SKIP、回填按值比对，全新建的库为全 SKIP）。真实 Postgres 临时库红-绿验收：`tests/integration/test_int1565_derived_test_type_migration_pg.py`（存量形态插入报 UndefinedColumn → `--apply` 后列 NOT NULL DEFAULT 'api' / 索引 / e2e 存量行回填正确 → 二次执行全 SKIP、待改 0）；静态守卫：`tests/unit/test_int1565_schema_migration_guard.py`（模型列必须有迁移脚本 + 迁移必须在引导链，基线快照 `tests/data/schema_baseline.json`）。**不跑 docker 引导链的环境（如本机 Postgres 并行栈的隔离库）仍需手工执行一次**：`DATABASE_URL=<隔离库连接串> python scripts/migrations/202610/add_derived_test_type_int1469.py --apply`。


> ✅ **2026-10-23 修复记录（INT-1609）**：INT-1555 新增整张 `report_export_records` 表时只靠 `create_all` 建表，未补建表迁移；INT-1565 的迁移守卫（基线快照采集于 INT-1555 之前，不含该表）因此把整表列判为「缺迁移」，`report_export_records.filename` / `report_export_records.report_ids` 两个列名未在迁移文本出现 → `test_every_post_baseline_column_has_migration` 红，阻断 INT-1568 集成推送。本卡补 ㊴ `add_report_export_records_int1555.py`（`CREATE TABLE/INDEX IF NOT EXISTS`，DDL 与 ORM 逐列对齐）并纳入 `docker/db_bootstrap_entrypoint.py` 的 `BOOTSTRAP_STEPS`；存量库（建库早于 INT-1555）由该步建表自愈，全新库与已含该表的库执行为全 SKIP。未改基线快照（守卫 docstring 禁止改基线绕过迁移检查）。

> ✅ **2026-10-23 修复记录（INT-1623）**：`scripts/create_all_tables.py::_import_all_models()` 从未导入 `transfer_agent` 的 PO（`TransferRecord` / `TransferChunk`），注册 87 张表、比真实全集（89 张）少两张；`tests/data/schema_baseline.json` 按这份不完整元数据采集，同样漏收这两张表。真实库有表是 `transfer_agent` 启动时自行 `create_all` 的次生路径，全新库 / 重引导库没有。更麻烦的是：INT-1565 守卫读进程级全局 `Base.metadata`，任一测试 import transfer_agent 应用层就注册进这两张表，`-n 8 --dist loadgroup` 下守卫随调度红/绿不定，阻塞 INT-1568 推送。本卡：① `create_all_tables.py` 补导入两表 + `EXPECTED_TABLE_COUNT=89`（模型全集唯一来源，漏登记即被 `tests/unit/migration/test_int1623_transfer_tables_migration.py` 的仓库 PO 扫描抓红）；② 补 ㊵ `add_transfer_agent_tables_int1623.py` 并纳入 `BOOTSTRAP_STEPS`（存量库兜底建表，全新库全 SKIP）；③ 两表登记进基线快照（属快照漏收的存量表，不是本批新增列，登记不算绕过）。真实 Postgres 临时库实测：dry-run 全列举 → 建表/索引 → 二次执行全 SKIP → 25 列（19+6）与生产库 `information_schema` 逐项一致 → ORM 写入读回正常，用后即删。

> ✅ **2026-10-23 修复记录（INT-1652）**：db_bootstrap 的 DDL 没有锁预算 —— `ALTER TABLE` 要 `ACCESS EXCLUSIVE`，被一条应用层 `idle in transaction` 的 `ACCESS SHARE` 一挡就无限等待；发起它的 run 容器被删后 Postgres 后端不退出，永久占住 `case_algorithm_params` 的锁队列头部，algorithm_service 所有查该表的 SELECT 全部排在它后面，`/algorithm/*` 全站 60s 超时（`DEADLINE_EXCEEDED`）。修复：① `docker/db_bootstrap_entrypoint.py` 给每个迁移子进程注入 `PGOPTIONS`（`lock_timeout=5s` / `statement_timeout=300s` / `idle_in_transaction_session_timeout=60s`，可用 `DB_BOOTSTRAP_LOCK_TIMEOUT_MS` / `DB_BOOTSTRAP_STATEMENT_TIMEOUT_MS` / `DB_BOOTSTRAP_IDLE_IN_TX_TIMEOUT_MS` / `DB_BOOTSTRAP_STEP_TIMEOUT_SECONDS` 覆盖），外加 `application_name=db_bootstrap`；单步另有进程级超时兜底，失败时打印锁诊断（表名 + 持锁者 pid）并定向 terminate 本 job 的 `idle in transaction` 后端，非零退出。② 迁移脚本里「已存在即跳过」的判断一律改成 SQLSTATE（`42701`/`42P07`/`42710` 等），不再按异常文本匹配 —— SQLAlchemy 的异常串带原 SQL，`ADD COLUMN IF NOT EXISTS ...` 会让 `'exists'` 命中**所有**错误，`lock_timeout`（`55P03`）被当成「列已存在」吞掉、迁移报 SKIP 却什么都没建成（本次实测复现）。真实 Postgres 临时库验收：`tests/integration/test_int1652_ddl_lock_timeout_pg.py`（持 `ACCESS EXCLUSIVE` → DDL 在 3s 预算内失败退出 → 放锁后同一 DDL 成功 → 不留 `idle in transaction`），静态/接线守卫见 `tests/unit/migration/test_int1652_ddl_lock_budget.py`。

> ✅ **2026-10-24 实施记录（INT-1679）**：`device_status_events` 以前没有设备类型列，而 `devices` / `playback_devices` 的 id 各自自增、真实主库已重叠（`devices` 活跃 `[9,10,11,12]`，`playback_devices` `[1..14,54..81]`），INT-1579 落的播放设备控制事件会串进同 id 测试设备的状态历史与监控统计。本卡补 ㊶ `add_device_kind_int1679.py`（`VARCHAR(20) NOT NULL DEFAULT 'test'`，**不加索引**：现有 `ix_status_event_device_time(device_id, created_at)` 已覆盖两条访问路径，kind 只是命中行上的布尔过滤）并纳入 `BOOTSTRAP_STEPS`（带 `--apply`）。实测：**真实主库只跑 dry-run** 报「列未创建、按播放控制动作预检待回填 0 行」——主库未加列、未回填，事件总数 6972 / max id 7295 前后一致。**隔离库**（`int1679_verify`，`pg_dump` 复制主库 `devices` + `device_status_events` 两表、6972 条真实事件、基线 schema 无设备类型列）红-绿：① 按旧写入形态插 3 条播放控制动作（restart / reset-config / re-enumerate）+ 1 条测试设备 `connect`；② dry-run 报待回填 3 行 → `--apply` 加列 + 回填 3 行（`connect` 保持 `test`）→ 重复 `--apply` 全 SKIP、待改 0 行；列回读 `character varying(20) NOT NULL DEFAULT 'test'`；③ 新代码读侧复核：状态历史只命中 `connect`（3 条 playback 不入）、当日 `operations=1` 不受影响；走真实播放写入口 `PlaybackCommandService._record_control_event` 再落 1 条 kind=`playback`、再落 1 条失败 playback operation 后，状态历史 / `operations` / `errors` 均不变；④ 反向回归：测试设备自己的 operation 事件仍可见、`operations` +1。隔离库与临时脚本用后即删。

> ✅ **2026-10-25 修复记录（INT-1875）**：INT-1746（C1）的种子 `seed_api_eval_mapping_int1746.py` **文件在、但没挂进引导链** —— 集成合入 INT-1746/INT-1749（`f8a97ea94`）时整份取了 int-1749 侧的 `docker/db_bootstrap_entrypoint.py`，把 C1 分支上的追加项静默丢掉（`git diff 5e2d6cb0b f8a97ea94 -- docker/db_bootstrap_entrypoint.py` 为空，README 的执行顺序行同批丢失）。后果只落在**引导链从零建库 / 新环境**：`voice_llm` 的 `direction=output` 声明只剩主库既有的 `response_audio`，INT-1748（C3）删掉执行侧硬编码 7 字段后展示字段清单无来源，任务详情与报告的 voice_llm 结果整段降级。本卡补 ㊾ 步（带 `--apply`，排在 ⑪ `seed_voice_llm` 之后、㊽ INT-1741 `ANALYZE` 之前；INT-1748 的设备输出声明种子合入后应排在它之前）+ 恢复本 README 的执行顺序行 + `tests/unit/migration/test_int1875_bootstrap_seed_wiring.py` 静态守卫（步骤在链内且早于 ANALYZE）。**教训**：种子脚本存在 ≠ 会被引导链执行，验收引导链类缺陷一律按「`BOOTSTRAP_STEPS` 里能否 grep 到脚本名」核对，不看文件是否落盘。

## 新增迁移脚本约定
1. 放入 `scripts/migrations/YYYYMM/`，一个变更一个脚本，文件名即意图（`add_xxx` / `fix_xxx`）。
   **不再新增 `seed_*.py`**：配置/环境种子统一改 `scripts/seed.py` + `scripts/seed_data.json`
   （新增表要进种子时，在 `scripts/seed.py` 的 `SPECS` 登记规格并重新导出快照）。
2. 沿用现有模板：psycopg2/SQLAlchemy 直连 + savepoint 逐表回滚 + `[SKIP]` 跳过已完成项；文件头 docstring 写明目标、幂等性、用法、依赖。
3. 必须幂等——重复执行不得报错、不得产生重复数据。
4. 涉及破坏性操作（DROP / 改类型）时在 docstring 与本 README 中显著标注。
5. 执行完成后更新本 README 的「执行顺序总览」与执行记录。
6. 「已就绪即跳过」只能按 SQLSTATE 判定（`42701` duplicate_column / `42P07` duplicate_table / `42710` duplicate_object / `42703` undefined_column / `42P01` undefined_table / `42704` undefined_object 等），**禁止按异常文本匹配**：SQLAlchemy 异常串里带原 SQL，`IF NOT EXISTS` 会让 `'exists'` 命中所有错误，把锁超时（`55P03`）当成「已存在」吞掉（INT-1652）。
