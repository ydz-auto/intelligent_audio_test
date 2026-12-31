# 7 天隔离清单（quarantine）

> 依据 `fullstack-qa-testing` §4.C.4：**禁止永久 skip 或靠人工点重跑掩盖**。
> 隔离用例保留失败语义、打 `@pytest.mark.quarantine(date=..., reason=...)` 标记：
> CI 门禁可用 `-m "not quarantine"` 排除，nightly 另有独立非阻断步骤（`continue-on-error`）
> 跑 `-m "quarantine"` 暴露真实状态；
> **登记后 7 天内必须修复**；若确认是生产代码缺陷，**转缺陷卡并保留失败/隔离**（不得静默续期或仅删用例）。

## 使用方式

- 运行全量：`python -m pytest tests -q -n 8 --dist loadgroup`（隔离用例照常执行、照常红）。
- 排除隔离用例：`python -m pytest tests/unit -q -m "not quarantine"`。
- 专跑隔离用例（nightly 非阻断步骤同口径）：`python -m pytest tests/unit tests/agent_eval -q -m "quarantine"`。
- 新增隔离必须同时：① 在用例上加 `@pytest.mark.quarantine(date='YYYY-MM-DD', reason='根因一句话')`；
  ② 在下表登记，截止日期 = 登记日 + 7 天；③ 到期必须修复；确认为生产缺陷则转缺陷卡并保留失败/隔离，不得续期或仅删用例。

## 当前隔离清单

| 用例 | 登记日期 | 截止日期 | 根因（一句话） | 归属 | 处置建议 |
|---|---|---|---|---|---|

> 当前无隔离用例（2026-12-30 登记的两项已修复并移除标记：`agent_run.provider_id`
> 建表/引导链缺口、`task_query` 标签/设备/用例筛选契约缺口）。新增隔离仍须按上方
> 规则登记，到期未修复的必须转缺陷卡；缺陷卡修复后移除 `@pytest.mark.quarantine`
> 并从本表删除。

## 已知非隔离项（不要误登记）

- `tests/api`：默认 `RUN_LIVE_STACK` 门控 skip（非用例腐败，属实机用例分层）；旧 `tests/ui` 已退役删除。
- Windows 本机 PG collation 导致的 real-PG 用例 setup error：环境问题，Linux CI 上复验。
- `tests/unit/agent/test_int1150_mcp_skill.py` 3 条 401 断言：`AUTH_MODE=off` 下的既有环境差异，非回归。
