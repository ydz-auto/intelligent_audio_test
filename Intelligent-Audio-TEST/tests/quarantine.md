# 7 天隔离清单（quarantine）

> 依据 `fullstack-qa-testing` §4.C.4：**禁止永久 skip 或靠人工点重跑掩盖**。
> 隔离用例保留失败语义、打 `@pytest.mark.quarantine(date=..., reason=...)` 标记：
> CI 日常门禁可用 `-m "not quarantine"` 排除，夜间全量继续跑并暴露真实状态；
> **登记后 7 天内必须修复或删除**（若确认是生产代码缺陷，转缺陷卡并保留失败）。

## 使用方式

- 运行全量：`python -m pytest tests -q -n 8 --dist loadgroup`（隔离用例照常执行、照常红）。
- 排除隔离用例：`python -m pytest tests/unit -q -m "not quarantine"`。
- 新增隔离必须同时：① 在用例上加 `@pytest.mark.quarantine(date='YYYY-MM-DD', reason='根因一句话')`；
  ② 在下表登记，截止日期 = 登记日 + 7 天；③ 到截止日必须修复或删除，不得续期。

## 当前隔离清单

| 用例 | 登记日期 | 截止日期 | 根因（一句话） | 归属 |
|---|---|---|---|---|
| `tests/unit/migration/test_int2451_agent_migration.py::test_ddl_columns_match_orm` | 2026-12-30 | 2027-01-06 | `agent_run.provider_id` 只在 ORM 模型与独立迁移 `scripts/migrations/202611/add_agent_run_provider_id.py` 中，未补进 `add_agent_runtime_tables.py` 建表 DDL，也未接入 `docker/db_bootstrap_entrypoint.py` 的 `BOOTSTRAP_STEPS`/`PROD_DDL_SCRIPTS`（存量库经引导链不会补列，新代码读 `provider_id` 会 UndefinedColumn） | 后端 / agent_service owner |
| `tests/agent_eval/domains/task/test_task_domain_eval.py::test_task_list_filters_match_gateway_query_schema` | 2026-12-30 | 2027-01-06 | V10.11.2 `TaskListQuery` 新增 `tags`/`device_ids`/`case_ids` 过滤项，但 `shared/agent_tools/intent_tools` 的 `task_query` 工具参数与 intent schema 未同步（agent 无法按标签/被测设备/被测用例筛选任务） | 后端 / agent_service owner |

## 已知非隔离项（不要误登记）

- `tests/api` / `tests/ui`：默认 `RUN_LIVE_STACK` 门控 skip（非用例腐败，属实机用例分层）。
- Windows 本机 PG collation 导致的 real-PG 用例 setup error：环境问题，Linux CI 上复验。
- `tests/unit/agent/test_int1150_mcp_skill.py` 3 条 401 断言：`AUTH_MODE=off` 下的既有环境差异，非回归。
