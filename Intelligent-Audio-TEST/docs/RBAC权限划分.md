# RBAC 权限划分文档

> 本文档定义智能语音测试平台的 RBAC（Role-Based Access Control）角色与权限划分方案，作为认证鉴权落地的依据。
>
> 关联文档：[oauth.md](./oauth.md)（认证方案设计）、[系统架构.md](./系统架构.md)、数据模型 [auth_service/infrastructure/persistence/models/user_models.py](../auth_service/infrastructure/persistence/models/user_models.py)
>
> **当前口径与同步说明（2026-12-30）**：本平台 RBAC 以数据库 `roles` / `permissions` / `role_permissions` 为唯一事实源，当前与 `scripts/seed_data.json`（2026-12-11 只读导出快照 + `b802ce33b` 为 `device_admin` 新增 `algorithm:read`）逐项一致：8 个系统角色、134 个权限点、528 条 `role_permissions`。旧文档中「4/5 个角色」「`algo_engineer` 只读观察（不可执行测试/设备操作）」「`tester` 不含算法定义管理」等描述与实际库不符，已按实际矩阵同步（详见 §2、§4.1、§4.2）。`algo_engineer` 实际持有 `task:execute` 及设备/SPL 等写权限（108 项），**不是只读观察角色**；后端执行类端点只认 `task:execute`（本次不改后端口径），前端 `role.ts` 的静态权限表由前端按 DB 实际值同步，前端只读观察逻辑也需按实际权限调整。

## 一、现状与目标

### 1.1 当前状态

| 维度 | 状态 |
|---|---|
| RBAC 数据模型 | **已定义** — `Role` / `Permission` / `RolePermission` / `UserPermission` / `User` 表已建，User 内置 `has_permission()`，PO 下沉到 auth_service |
| 权限命名约定 | `资源:操作`（如 `task:create`），支持 `*` 通配 |
| 认证中间件 | **已实现** — `middleware.py` 含 `AuthMiddleware`（JWT 解析 → request.state.user_id / role_id / permissions），另有 `RequestAdapterMiddleware` + `NamingAliasMiddleware` |
| 路由权限校验 | **可接入** — `api_gateway/application/services/auth/dependencies.py` 提供 `require_permission`，路由层按需标注 |
| 用户/角色/权限管理 API | **待实现** — `auth_bp` 已提供 login/callback/refresh/logout/me；`user_bp` / `role_bp`（用户/角色/权限管理）尚未实现，见 3.16 节设计依据 |

### 1.2 目标

- 为系统所有 REST 端点定义清晰的权限点
- 划分 8 个系统内置角色：`admin` / `tester` / `algo_engineer` / `device_admin` / `guest` / `test_manager` / `project_manager` / `dev_manager`，覆盖测试工程师、测试主管、测试经理、算法工程师、质量负责人、开发经理、设备管理员、项目经理、游客等业务角色
- 提供权限点 → 角色 → 端点的完整映射表，供落地实现参考

## 二、角色定义

角色划分对齐测试工程师、测试经理/测试主管、算法工程师、开发经理、质量负责人、设备管理员、项目经理、游客等业务角色，共 8 个系统内置角色；下表权限范围按 §4.1 实际矩阵描述（角色 id 与库/种子一致）：

| id | 角色 | name | 对应业务角色 | 说明 | is_system |
|---|---|---|---|---|---|
| 1 | 超级管理员 | `admin` | — | 显式持有 `*` 与 `agent:skill:admin`（2 项）；`*` 通配全部 134 个权限点，可管理用户/角色/权限 | `true` |
| 2 | 测试工程师 | `tester` | 测试工程师 + 测试主管 | 实际 119 项：除 `*`、`agent:skill:admin`、`task:read_execute_view`、用户/角色/权限管理及 `auth:manage_provider` 外全量持有；含被测设备/播放设备/SPL/数字域 SPL/实验室写、算法配置全 5 码、报告发布、Benchmark/评估、Agent 供应商与 Skill | `true` |
| 3 | 算法工程师 | `algo_engineer` | 算法工程师 + 质量负责人 | 实际 108 项：含 `task:execute` 及任务/用例/音频/被测设备/SPL/数字域 SPL/API 配置写、算法配置全 5 码、报告发布/删除、评估执行、Benchmark、Agent 供应商与 Skill；另含 `task:read_execute_view`；不含 `home:refresh`、`lab:*`、`log:manage`、`option:write`、播放设备写、`published_task:version/archive` 与用户角色管理。**实际非只读观察角色**（口径见顶部说明与 §4.1） | `true` |
| 4 | 设备管理员 | `device_admin` | 设备管理员 | 实际 32 项：被测设备/播放设备/SPL/数字域 SPL/实验室写 + 首页/状态/系统选项只读/SSE/认证 + `algorithm:read`（只读，用于设备新增/更新的算法关联，不授予任何 `algorithm:*_manage` 写权限）；不含用例/任务/报告/用户角色管理 | `true` |
| 5 | 游客 | `guest` | — | 实际 10 项：报告只读 + 报告对比 + 首页统计 + 状态 + SSE + 认证；不可看日志、不可执行任何写操作 | `true` |
| 6 | 测试经理 | `test_manager` | 测试经理（含测试团队管理） | 权限集合与 `tester` 完全一致（实际 119 项） | `true` |
| 7 | 项目经理 | `project_manager` | 项目经理 | 实际 30 项：只读查看任务/已发布任务/用例/音频/被测设备/播放设备/SPL/数字域 SPL/API 配置/报告（含对比与下载日志）/Benchmark/评估/算法/分组/标签/日志/首页/状态/系统选项/SSE + 认证；无任何写权限 | `true` |
| 8 | 开发经理 | `dev_manager` | 开发经理（含算法与报告管理） | 权限集合与 `algo_engineer` 完全一致（实际 108 项） | `true` |

> 系统内置角色 `is_system=true`，不可删除，但可按需调整权限。未来可新增自定义角色，由 `admin` 分配权限点。

### 2.1 业务角色与系统角色映射

| 业务角色（Agent 场景） | 系统角色 | 典型需求 |
|---|---|---|
| 测试工程师 | `tester` | 快速建用例、跑测试、出报告 |
| 测试主管 | `tester` | 批量任务、无人值守（Solo 模式）、结果对比 |
| 测试经理 | `test_manager` | 测试团队管理与测试全流程（权限同 tester） |
| 算法工程师 | `algo_engineer` | 查看报告、结果对比、找优化方向、算法配置 |
| 质量负责人 | `algo_engineer` | 报告审阅、趋势分析、跨任务对比、报告发布 |
| 开发经理 | `dev_manager` | 算法配置与报告管理（权限同 algo_engineer） |
| 设备管理员 | `device_admin` | 新设备接入、驱动生成、设备健康、SPL 校准、实验室管理 |
| 项目经理 | `project_manager` | 只读查看任务、报告与评估进展 |

## 三、权限点定义

权限点命名遵循 `资源:操作` 约定，与 `Permission.name` 字段对应。

### 3.1 任务管理（task）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `task:read` | 查看任务列表/详情/进度/统计 | `GET /api/v1/tasks`、`GET /tasks/{id}`、`GET /tasks/{id}/progress`、`GET /tasks/{id}/stats`、`GET /tasks/{id}/cases/{cid}/detail`、`GET /tasks/{id}/cases/{cid}/results` |
| `task:create` | 创建任务 | `POST /api/v1/tasks` |
| `task:update` | 修改任务 | `PUT /api/v1/tasks/{id}` |
| `task:delete` | 删除任务 | `DELETE /api/v1/tasks/{id}` |
| `task:execute` | 启动/停止/重试/控制任务 | `POST /tasks/{id}/start`、`POST /tasks/{id}/stop`、`POST /tasks/{id}/retry`、`POST /tasks/{id}/control`、`POST /execution/{id}/start`、`POST /execution/{id}/control` |
| `task:read_execute_view` | 只读观察任务执行页（E2ETest/APITest/任务详情）：页面结构/流程/只读数据可见，按钮/控制/提交隐藏（INT-449） | 前端路由 `/E2ETest`、`/APITest`、`/tasks/{id}`；后端读取数据沿用 `task:read` 门禁 |
| `task:merge` | 合并任务 | `POST /api/v1/tasks/merge` |
| `task:batch` | 批量操作任务 | `POST /api/v1/tasks/batch-action`、`PATCH /tasks/{id}/cases` |
| `task:reextract` | 重新提取设备结果 | `POST /api/v1/tasks/{id}/reextract` |
| `task:share` | 分享任务（数据可见性，INT-423 行级共享授权） | 由 423-2/3/4 起的数据可见性路由按 `visibility` 行级过滤 |

> 实际权限说明：`task:read_execute_view` 只是只读观察页面的入口码；实际库/种子中 `algo_engineer` / `dev_manager` 同时持有 `task:execute` 等任务写权限（见 §4.1）。后端任务执行类端点只校验 `task:execute`，不会因角色名或本码而降级为只读；前端只读观察需按实际 DB 权限调整。

### 3.2 测试用例（testcase）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `testcase:read` | 查看用例列表/详情/统计/标签 | `GET /api/v1/testcases`、`GET /testcases/{id}`、`GET /testcases/stats`、`GET /testcases/tags`、`GET /testcases/refresh_task/{tid}`、`GET /testcases/{id}/rounds/{r}/ref-params` |
| `testcase:create` | 创建用例 | `POST /api/v1/testcases`、`POST /testcases/batch` |
| `testcase:update` | 修改用例/参考参数 | `PUT /api/v1/testcases/{id}`、`PUT /testcases/{id}/rounds/{r}/ref-params` |
| `testcase:delete` | 删除用例 | `DELETE /api/v1/testcases/{id}` |
| `testcase:copy` | 复制用例 | `POST /api/v1/testcases/{id}/copy` |
| `testcase:preview` | 预览执行/停止预览 | `POST /testcases/{id}/preview`、`POST /testcases/{id}/stop_preview`、`POST /testcases/{id}/stop-preview` |
| `testcase:import_export` | 导入/导出/模板下载 | `POST /testcases/export`、`POST /testcases/import`、`GET /testcases/template/download`、`POST /testcases/import/preview` |
| `testcase:share` | 分享测试用例（数据可见性，INT-423 行级共享授权） | 由 423-2/3/4 起的数据可见性路由按 `visibility` 行级过滤 |

### 3.3 音频管理（audio）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `audio:read` | 查看音频详情/标签/算法/流播放 | `GET /audios/{id}`、`GET /audios/tags`、`GET /audios/{id}/algorithms`、`GET /audios/{id}/stream`、`GET /audios/stream-by-path`、`GET /audios/upload/progress` |
| `audio:upload` | 上传/导入/录制音频 | `POST /audios/by-ids`、`POST /audios/by-md5`、`POST /audios/url-import`、`POST /audios/record`、`POST /audios/upload/*`（init/register/chunk/merge/presign/presign-part/complete-direct） |
| `audio:update` | 修改音频元数据/算法/标注 | `PUT /audios/{id}/metadata`、`PUT /audios/{id}/algorithms`、`PUT /audios/batch/algorithms`、`POST /audios/batch/annotations`、`POST /audios/batch-action` |
| `audio:delete` | 删除音频 | `DELETE /api/v1/audios/{id}` |
| `audio:convert` | 音频转码/预览 | `POST /audios/{id}/convert`、`POST /audios/{id}/preview`、`POST /audios/{id}/stop-preview` |
| `audio:folder` | 文件夹树管理 | `POST /api/v1/audios/folder-tree` |
| `audio:share` | 分享音频（数据可见性，INT-423 行级共享授权） | 由 423-2/3/4 起的数据可见性路由按 `visibility` 行级过滤 |

### 3.4 被测设备（device）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `device:read` | 查看设备列表/详情/状态/驱动关键字/序列号 | `GET /api/v1/test-devices`、`GET /test-devices/status`、`GET /test-devices/{id}`、`GET /test-devices/driver-keywords`、`GET /test-devices/serials` |
| `device:create` | 新增设备 | `POST /api/v1/test-devices` |
| `device:update` | 修改设备 | `PUT /api/v1/test-devices/{id}` |
| `device:delete` | 删除设备 | `DELETE /api/v1/test-devices/{id}` |
| `device:control` | 健康检查/扫描/测试/停止测试 | `POST /test-devices/health-check`、`POST /test-devices/scan`、`POST /test-devices/{id}/test`、`POST /test-devices/{id}/stop-test` |

### 3.5 播放设备（playback）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `playback:read` | 查看播放设备列表/详情/状态 | `GET /api/v1/playback-devices`、`GET /playback-devices/{id}`、`GET /playback-devices/check-status` |
| `playback:create` | 新增播放设备 | `POST /api/v1/playback-devices` |
| `playback:update` | 修改播放设备/关联 SPL | `PUT /api/v1/playback-devices/{id}`、`POST /playback-devices/{id}/associate-spl` |
| `playback:delete` | 删除播放设备 | `DELETE /api/v1/playback-devices/{id}` |
| `playback:control` | 扫描/测试/停止测试 | `POST /playback-devices/scan`、`POST /playback-devices/{id}/test`、`POST /playback-devices/{id}/stop-test` |

### 3.6 声压级映射（spl）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `spl:read` | 查看 SPL 映射/历史/统计/按设备查询 | `GET /api/v1/spl`、`GET /spl/{id}`、`GET /spl/{id}/history`、`GET /spl/{id}/calibration-data`、`GET /spl/stats`、`GET /spl/by-device/{did}` |
| `spl:create` | 创建 SPL 映射 | `POST /api/v1/spl` |
| `spl:update` | 修改 SPL 映射/校准 | `PUT /api/v1/spl/{id}`、`POST /spl/{id}/calibrate` |
| `spl:delete` | 删除 SPL 映射 | `DELETE /api/v1/spl/{id}` |
| `spl:test_tone` | 测试音播放/停止 | `POST /api/v1/spl/test-tone`、`POST /spl/test-tone/stop` |

### 3.7 API 配置（api_config）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `api_config:read` | 查看 API 列表/详情 | `GET /api/v1/apis`、`GET /apis/{id}` |
| `api_config:create` | 新增 API 配置 | `POST /api/v1/apis` |
| `api_config:update` | 修改 API 配置 | `PUT /api/v1/apis/{id}` |
| `api_config:delete` | 删除 API 配置 | `DELETE /api/v1/apis/{id}` |
| `api_config:test` | 测试/停止测试 API 连接 | `POST /apis/{id}/health`、`POST /apis/{id}/stop-test` |

### 3.8 报告（report）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `report:read` | 查看报告列表/详情/进度/用例 | `GET /api/v1/reports`、`GET /reports/{id}`、`GET /reports/{id}/progress`、`GET /reports/{id}/cases`、`POST /reports/{id}/cases/search` |
| `report:create` | 生成任务报告 | `POST /api/v1/reports/generate-task` |
| `report:update` | 修改报告 | `PUT /api/v1/reports/{id}` |
| `report:delete` | 删除报告/批量删除 | `DELETE /api/v1/reports/{id}`、`POST /reports/batch-delete` |
| `report:publish` | 发布报告 | `POST /api/v1/reports/{id}/publish` |
| `report:compare` | 报告对比/二次对比/均值/导出 | `POST /reports/compare`、`POST /reports/secondary-compare`、`POST /reports/case-averages`、`POST /reports/export` |
| `report:download_log` | 下载用例日志 | `GET /api/v1/reports/{id}/cases/{cid}/logs/download` |
| `report:share` | 分享报告（数据可见性，INT-423 行级共享授权） | 由 423-2/3/4 起的数据可见性路由按 `visibility` 行级过滤 |

### 3.9 评估维度（evaluation）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `evaluation:read` | 查看维度/选项/分类 | `GET /evaluation/dimensions`、`GET /evaluation/dimensions/options`、`GET /evaluation/categories`、`GET /evaluation/dimensions/export` |
| `evaluation:execute` | 触发重新评估 | `POST /api/v1/evaluation/task/reevaluate` |
| `evaluation:dim_manage` | 维度 CRUD / 批量 / 计算 | `POST /evaluation/dimensions`、`PUT /evaluation/dimensions/{id}`、`DELETE /evaluation/dimensions/{id}`、`POST /evaluation/dimensions/{id}/calculate`、`POST /evaluation/dimensions/batch` |
| `evaluation:category_manage` | 评估分类 CRUD | `POST /evaluation/categories`、`PUT /evaluation/categories/{id}`、`DELETE /evaluation/categories/{id}` |
| `evaluation:import_export` | 维度导入/导出 | `POST /evaluation/dimensions/import`、`GET /evaluation/dimensions/export` |
| `evaluation:share` | 分享评估维度/分类（数据可见性，INT-423 行级共享授权） | 由 423-2/3/4 起的数据可见性路由按 `visibility` 行级过滤 |

### 3.10 算法配置（algorithm）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `algorithm:read` | 查看算法定义/分组/参数/用例参数/参考参数/映射/选项/表单 Schema/维度参数 | `GET /algorithm/definitions`、`GET /algorithm/definitions/{type}`、`GET /algorithm/definitions/draft/{type}`、`GET /algorithm/groups`、`GET /algorithm/groups/{id}`、`GET /algorithm/params`、`GET /algorithm/params/{id}`、`GET /algorithm/param-profiles`、`GET /algorithm/param-profiles/{id}`、`GET /algorithm/param-history`、`GET /algorithm/case-params`、`GET /algorithm/case-params/{id}`、`GET /algorithm/reference-params`、`GET /algorithm/reference-params/{id}`、`GET /algorithm/mappings`、`GET /algorithm/options`、`GET /algorithm/form-schema/{type}`、`GET /algorithm/dimensions/{type}`、`GET /algorithm/dimension-params/{id}` |
| `algorithm:definition_manage` | 算法定义 CRUD | `POST /algorithm/definitions`、`PUT /algorithm/definitions/{type}`、`DELETE /algorithm/definitions/{type}` |
| `algorithm:group_manage` | 算法分组 CRUD | `POST /algorithm/groups`、`PUT /algorithm/groups/{id}`、`DELETE /algorithm/groups/{id}` |
| `algorithm:param_manage` | 算法参数 CRUD | `POST /algorithm/params`、`PUT /algorithm/params/{id}`、`DELETE /algorithm/params/{id}` |
| `algorithm:case_param_manage` | 用例算法参数 CRUD | `POST /algorithm/case-params`、`PUT /algorithm/case-params/{id}`、`DELETE /algorithm/case-params/{id}` |

> 实际授权（以库/种子为准）：`algorithm:read` 授予 `tester` / `test_manager` / `algo_engineer` / `dev_manager` / `device_admin` / `project_manager`（`device_admin` 仅因设备算法关联需读取算法选项而获只读码，不授予任何 `algorithm:*_manage`；`project_manager` 仅只读）；`algorithm:definition_manage` / `group_manage` / `param_manage` / `case_param_manage` 授予 `tester` / `test_manager` / `algo_engineer` / `dev_manager`；`guest` 不授予任何算法权限；`admin` 经 `*` 通配。

### 3.11 用例分组（group）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `group:read` | 查看用例分组列表 | `GET /api/v1/groups` |
| `group:create` | 创建分组 | `POST /api/v1/groups` |
| `group:update` | 修改分组/移动用例 | `PUT /api/v1/groups/{id}`、`POST /groups/move-cases` |
| `group:delete` | 删除分组 | `DELETE /api/v1/groups/{id}` |
| `group:share` | 分享用例分组（数据可见性，INT-423 行级共享授权） | 由 423-2/3/4 起的数据可见性路由按 `visibility` 行级过滤 |

### 3.12 标签管理（tag）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `tag:read` | 查看标签/分类/按分类查/名称列表 | `GET /api/v1/tags`、`GET /tags/names`、`GET /tags/by-category`、`GET /tags/{id}`、`GET /tags/categories`、`GET /tags/categories/{id}` |
| `tag:create` | 创建标签/分类 | `POST /api/v1/tags`、`POST /tags/categories` |
| `tag:update` | 修改标签/分类/批量分类 | `PUT /api/v1/tags/{id}`、`PUT /tags/categories/{id}`、`PUT /tags/batch-category` |
| `tag:delete` | 删除标签/分类 | `DELETE /api/v1/tags/{id}`、`DELETE /tags/categories/{id}` |
| `tag:share` | 分享标签/分类（数据可见性，INT-423 行级共享授权） | 由 423-2/3/4 起的数据可见性路由按 `visibility` 行级过滤 |

### 3.13 日志（log）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `log:read` | 查看日志/统计/归档状态/归档列表/归档文件 | `GET /api/v1/logs`、`GET /logs/stats`、`GET /logs/archive/status`、`GET /logs/archive/logs`、`GET /logs/archive/{filename}` |
| `log:manage` | 标记/刷新/清空/归档/删除归档 | `PUT /logs/mark`、`POST /logs/refresh`、`POST /logs/clear`、`POST /logs/archive`、`DELETE /logs/archive/{filename}` |

### 3.14 首页（home）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `home:read` | 查看首页统计汇总/详情 | `GET /api/v1/home/stats/summary`、`GET /home/stats/details` |
| `home:refresh` | 刷新首页统计 | `POST /api/v1/home/stats/refresh` |

### 3.15 实时事件（sse）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `sse:read` | 订阅 SSE 事件流 | `GET /api/v1/sse/events` |
| `log:websocket` | 订阅 WebSocket 日志推送 | `WS /api/v1/logs`（websocket 路由） |

### 3.16 Benchmark 排行（benchmark）

> INT-429 补定义（2026-10-16）：权限码以 [benchmark_bp.py](../api_gateway/routes/benchmark_bp.py) 实际挂载为准，冒号风格对齐现有编码（[报告Benchmark排行功能设计文档](../doc/功能设计文档/05_报告管理/报告Benchmark排行功能设计文档.md) §9 原预留点号形式废弃）。
>
> INT-481 补定义（2026-10-16）：`benchmark:report:read` / `benchmark:report:publish` 两码对应 Benchmark 报告发布/查询端点（[benchmark_bp.py](../api_gateway/routes/benchmark_bp.py) 报告节），授权 tester / algo_engineer（admin 经 `*` 全量持有）。

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `benchmark:ranking:read` | 查看 Benchmark 排行/被测主体/指标映射 | `GET /api/v1/benchmarks/ranking`、`GET /benchmarks/ranking/subjects`、`GET /benchmarks/metric-mappings` |
| `benchmark:ranking:compute` | 触发排行计算 | `POST /api/v1/benchmarks/ranking/compute` |
| `benchmark:baseline:read` | 查看外部基线数据源/基线 | `GET /api/v1/benchmarks/sources`、`GET /benchmarks/baselines` |
| `benchmark:baseline:write` | 创建外部基线数据源 | `POST /api/v1/benchmarks/sources` |
| `benchmark:baseline:publish` | 导入外部基线/发布基线版本 | `POST /api/v1/benchmarks/baselines`、`POST /benchmarks/baselines/version` |
| `benchmark:mapping:manage` | 管理指标映射 | `POST /api/v1/benchmarks/metric-mappings`、`PUT /benchmarks/metric-mappings/{id}` |
| `benchmark:report:read` | 查看 Benchmark 报告 | `GET /api/v1/benchmarks/reports`、`GET /benchmarks/reports/{report_id}` |
| `benchmark:report:publish` | 发布 Benchmark 报告 | `POST /api/v1/benchmarks/reports` |

### 3.17 用户与权限管理（user/role/permission）

> 以下权限点对应尚未实现的 `auth_bp` / `user_bp` / `role_bp` 路由，作为后续开发的设计依据。

| 权限点 | 说明 | 计划端点 |
|---|---|---|
| `user:read` | 查看用户列表/详情 | `GET /api/v1/auth/users`、`GET /auth/users/{id}` |
| `user:create` | 创建用户（dev 模式注册） | `POST /api/v1/auth/register` |
| `user:update` | 修改用户信息/状态/密码 | `PUT /api/v1/auth/users/{id}` |
| `user:delete` | 禁用/删除用户 | `DELETE /api/v1/auth/users/{id}` |
| `user:assign_role` | 给用户分配角色 | `POST /api/v1/auth/users/{id}/role` |
| `user:grant_permission` | 授予/撤销用户额外权限 | `POST /api/v1/auth/users/{id}/permissions`、`DELETE /auth/users/{id}/permissions/{pid}` |
| `role:read` | 查看角色列表/详情/权限 | `GET /api/v1/auth/roles`、`GET /auth/roles/{id}` |
| `role:create` | 创建自定义角色 | `POST /api/v1/auth/roles` |
| `role:update` | 修改角色信息/权限分配 | `PUT /api/v1/auth/roles/{id}`、`POST /auth/roles/{id}/permissions` |
| `role:delete` | 删除自定义角色（不可删系统角色） | `DELETE /api/v1/auth/roles/{id}` |
| `permission:read` | 查看所有权限点 | `GET /api/v1/auth/permissions` |
| `auth:login` | 登录 | `GET/POST /api/v1/auth/login` |
| `auth:callback` | OAuth 回调 | `GET /api/v1/auth/callback` |
| `auth:refresh` | 刷新令牌 | `POST /api/v1/auth/refresh` |
| `auth:logout` | 登出 | `POST /api/v1/auth/logout` |
| `auth:me` | 获取当前用户信息 | `GET /api/v1/auth/me` |

### 3.18 Agent 模型供应商（agent）

| 权限点 | 说明 | 对应端点 |
|---|---|---|
| `agent:provider:manage` | 管理自己的模型供应商与密钥（Key 加密落库、响应只回 `sk-****abcd` 掩码；含上下文窗口覆盖与模型目录读取，INT-2488） | `GET/POST /api/v1/agent/providers`、`PUT/DELETE /api/v1/agent/providers/{id}`、`POST /api/v1/agent/providers/{id}/verify`、`POST /api/v1/agent/providers/{id}/set-default`、`GET /api/v1/agent/model-catalog` |

## 四、角色-权限映射矩阵

### 4.1 完整矩阵

> **事实来源与统计口径（2026-12-30 同步）**：角色-权限矩阵以数据库 `role_permissions` 为唯一事实源，当前与 `scripts/seed_data.json`（RBAC 段，2026-12-11 只读导出快照 + `b802ce33b` 为 `device_admin` 新增 `algorithm:read`）逐项一致；`permissions` 共 134 个权限点，`role_permissions` 共 528 行。
>
> 当前 8 个系统角色显式权限点数：`admin` 2 / `tester` 119 / `test_manager` 119 / `algo_engineer` 108 / `dev_manager` 108 / `device_admin` 32 / `project_manager` 30 / `guest` 10。`test_manager` 与 `tester` 权限集合完全相同，`dev_manager` 与 `algo_engineer` 完全相同。
>
> `admin` 在 DB 中显式持有 `*`（超级通配，id 130）与 `agent:skill:admin`（id 134）共 2 行；`*` 通配其余全部权限点，故下表 `admin` 列统一标 `✓`。
>
> **`algo_engineer` 只读观察口径说明**：该角色在库/种子中实际持有 `task:execute` 以及任务/用例/音频/被测设备/SPL/数字域 SPL/API 配置写等 108 项权限（见下表），**并非只读观察角色**。后端任务执行类端点只校验 `task:execute`，不会因角色名或 `task:read_execute_view` 而降级为只读；`task:read_execute_view` 只是额外授予的只读观察码，无法抵消 `task:execute`。前端「只读观察」逻辑须按 DB 实际权限调整（原 `!task:execute && 角色==algo_engineer` 判定在实际种子下不成立）；后端鉴权口径本次不改，前端 `role.ts` 的静态权限表由前端按 DB/实际种子值同步。

| 权限点 | admin | tester | test_manager | algo_engineer | dev_manager | device_admin | project_manager | guest |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **任务管理（task）** | | | | | | | | |
| task:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| task:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:execute | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:merge | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:batch | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:reextract | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:publish | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:export | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:import | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:cherry_pick | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:share | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task:read_execute_view | ✓ | ✗ | ✗ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **任务结果复核（task.result）** | | | | | | | | |
| task.result.review | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| task.result.ai_review | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **已发布任务（published_task）** | | | | | | | | |
| published_task:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| published_task:execute | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| published_task:version | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ |
| published_task:archive | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **测试用例（testcase）** | | | | | | | | |
| testcase:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| testcase:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| testcase:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| testcase:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| testcase:copy | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| testcase:preview | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| testcase:import_export | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| testcase:share | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **音频管理（audio）** | | | | | | | | |
| audio:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| audio:upload | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| audio:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| audio:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| audio:convert | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| audio:folder | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| audio:share | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **被测设备（device）** | | | | | | | | |
| device:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ |
| device:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| device:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| device:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| device:control | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| **播放设备（playback）** | | | | | | | | |
| playback:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ |
| playback:create | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | ✗ | ✗ |
| playback:update | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | ✗ | ✗ |
| playback:delete | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | ✗ | ✗ |
| playback:control | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | ✗ | ✗ |
| **声压级映射（spl）** | | | | | | | | |
| spl:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ |
| spl:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| spl:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| spl:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| spl:test_tone | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| **数字域 SPL（digital_spl）** | | | | | | | | |
| digital_spl:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ |
| digital_spl:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| digital_spl:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| digital_spl:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| **API 配置（api_config）** | | | | | | | | |
| api_config:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| api_config:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| api_config:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| api_config:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| api_config:test | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **报告（report）** | | | | | | | | |
| report:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✓ |
| report:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| report:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| report:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| report:publish | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| report:compare | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✓ |
| report:download_log | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| report:share | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **Report Studio（report:studio）** | | | | | | | | |
| report:studio:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| report:studio:edit | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| report:studio:undo | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| report:studio:export | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **Benchmark 排行（benchmark）** | | | | | | | | |
| benchmark:ranking:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| benchmark:ranking:compute | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| benchmark:baseline:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| benchmark:baseline:write | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| benchmark:baseline:publish | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| benchmark:mapping:manage | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| benchmark:report:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| benchmark:report:publish | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **评估维度（evaluation）** | | | | | | | | |
| evaluation:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| evaluation:execute | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| evaluation:dim_manage | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| evaluation:category_manage | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| evaluation:import_export | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| evaluation:share | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **算法配置（algorithm）** | | | | | | | | |
| algorithm:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ |
| algorithm:definition_manage | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| algorithm:group_manage | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| algorithm:param_manage | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| algorithm:case_param_manage | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **用例分组（group）** | | | | | | | | |
| group:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| group:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| group:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| group:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| group:share | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **标签管理（tag）** | | | | | | | | |
| tag:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| tag:create | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| tag:update | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| tag:delete | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| tag:share | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| **日志（log）** | | | | | | | | |
| log:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| log:manage | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ |
| log:websocket | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
| **首页（home）** | | | | | | | | |
| home:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| home:refresh | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **实验室（lab）** | | | | | | | | |
| lab:create | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | ✗ | ✗ |
| lab:update | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | ✗ | ✗ |
| lab:delete | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | ✗ | ✗ |
| **站点状态与系统选项（status / option）** | | | | | | | | |
| status:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| option:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ |
| option:write | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **实时事件（sse）** | | | | | | | | |
| sse:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| **用户管理（user）** | | | | | | | | |
| user:read | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| user:create | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| user:update | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| user:delete | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| user:assign_role | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| user:grant_permission | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **角色管理（role）** | | | | | | | | |
| role:read | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| role:create | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| role:update | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| role:delete | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **权限点（permission）** | | | | | | | | |
| permission:read | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **认证与 OAuth（auth）** | | | | | | | | |
| auth:manage_provider | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| auth:login | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| auth:callback | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| auth:refresh | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| auth:logout | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| auth:me | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| **超级通配** | | | | | | | | |
| * | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **Agent（agent）** | | | | | | | | |
| agent:provider:manage | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| agent:skill:read | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| agent:skill:manage | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| agent:skill:admin | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |

### 4.2 角色权限汇总（精简）

> 统计口径：以下权限点数按 `scripts/seed_data.json`（与数据库 `role_permissions` 一致）的显式行数统计，与 §4.1 矩阵逐项对应；旧版 92/49/31/10 等估算数字已废弃。

| 角色 | 权限点数 | 权限范围（实际库/种子） |
|---|---:|---|
| `admin` | 2（`*` 通配全部 134 点） | 显式持有 `*` 与 `agent:skill:admin`；经 `*` 拥有全部权限（含用户/角色/权限管理） |
| `tester` | 119 | 除 `*`、`agent:skill:admin`、`task:read_execute_view`、`user:*`、`role:*`、`permission:read`、`auth:manage_provider` 外持有其余 119 项：任务/用例/音频/被测设备/播放设备/SPL/数字域 SPL/API 配置/报告（含发布、删除、Report Studio）/Benchmark/评估/算法配置（含定义、分组、参数、用例参数）/分组/标签/日志/首页/实验室/系统选项/Agent 供应商与 Skill + 认证 |
| `test_manager` | 119 | 与 `tester` 权限集合完全一致（系统角色 id=6） |
| `algo_engineer` | 108 | 含 `task:execute`、任务/用例/音频/被测设备/SPL/数字域 SPL/API 配置写、算法配置全 5 码、报告发布/删除、评估执行、Benchmark、Agent 供应商与 Skill；另含 `task:read_execute_view`；不含 `home:refresh`、`lab:*`、`log:manage`、`option:write`、播放设备写（`playback:create/update/delete/control`）、`published_task:version/archive`、`user:*`、`role:*`、`permission:read`、`auth:manage_provider`、`*`、`agent:skill:admin`。**实际非只读观察，见 §4.1 口径说明** |
| `dev_manager` | 108 | 与 `algo_engineer` 权限集合完全一致（系统角色 id=8） |
| `device_admin` | 32 | 被测设备/播放设备/SPL/数字域 SPL/实验室（`lab:create/update/delete`）写 + `algorithm:read`（只读，无任何 `algorithm:*_manage`）+ 首页/状态/系统选项只读/SSE/认证；不含用例/任务/报告/用户角色管理 |
| `project_manager` | 30 | 只读：任务/已发布任务/用例/音频/被测设备/播放设备/SPL/数字域 SPL/API 配置/报告（含对比、下载日志）/Benchmark/评估/算法/分组/标签/日志（含 websocket）/首页/状态/系统选项/SSE + 认证；无任何写权限 |
| `guest` | 10 | 报告只读（`report:read`）+ 报告对比 + 首页统计 + 状态 + SSE + 认证；不可看日志、不可执行任何写操作 |


### 4.3 行级可见性（visibility 与 RBAC 正交叠加）

> 负责人裁定 2026-10-15（INT-423 数据可见性体系）：共享范围由 **RBAC 角色承载**，
> 不另建平行 teams/groups 机制；`visibility` 与 RBAC **正交叠加**。

| 口径 | 说明 |
|---|---|
| `visibility` 只回答 | 「owner 之外是否可见」，是 RBAC 权限点维度之上的**行级**再过滤 |
| `private` | 仅 **owner + admin（豁免）** 可访问；非 owner 拒绝（网关层 403/404） |
| `shared` | 回落 RBAC 权限点语义：`资源:read` 可见，行为与现状一致（默认） |
| 列表查询侧 | Repository/ReadModel 加 `WHERE visibility='shared' OR owner=me OR admin`
  （`shared/infrastructure/visibility_filter.py` `visible_condition`），不可见行不进结果集 |
| 详情/CRUD 命令侧 | Application 层 `check_visible` owner 校验，私有非 owner 一律拒绝 |
| 操作人来源 | `x-user-id` / `x-user-is-admin`（`shared/infrastructure/user_context.py`），禁止从业务表反查 |
| 改可见性 | `PATCH /{id}/visibility`，`require_permission('资源:share')` + owner 校验（admin 豁免），成功后写审计 |
| 审计 | admin 访问/修改私有资源落 `PRIVATE_RESOURCE_ACCESS` 审计事件（AuditEvent） |

> 各资源行级可见性的完整模型 / 引用连带 / 音频跟随用例 / 迁移口径见
> [数据可见性设计文档](../doc/功能设计文档/00_新功能总览/数据可见性设计文档.md)。

## 五、数据模型映射

### 5.1 表结构对应

RBAC 数据模型定义在 [user_models.py](../auth_service/infrastructure/persistence/models/user_models.py)：

```
users ──role_id──> roles ──< role_permissions >── permissions
  │                                                        ▲
  └──< user_permissions >──────────────────────────────────┘
        (granted=true: 授予 / granted=false: 撤销)
```

| 表 | 模型 | 用途 |
|---|---|---|
| `roles` | `Role` | 角色定义，`name` 唯一，`is_system` 标记内置角色 |
| `permissions` | `Permission` | 权限点定义，`name` 格式为 `资源:操作` |
| `role_permissions` | `RolePermission` | 角色-权限多对多映射 |
| `users` | `User` | 用户，`role_id` 关联角色 |
| `user_permissions` | `UserPermission` | 用户附加/撤销权限（`granted` 字段控制方向） |

### 5.2 权限校验逻辑

`User.has_permission(perm_name)` 已实现：

1. 先查角色权限：遍历 `self.role.permissions`，匹配 `name == perm_name` 或 `name == '*'`
2. 再查用户附加权限：`granted=true` 的授予，`granted=false` 的撤销
3. `*` 为超级通配权限，仅授予 `admin`

### 5.3 种子数据初始化

当前统一由 `scripts/seed.py`（rbac 段）+ `scripts/seed_data.json` 幂等写入（按自然键 upsert，不删除存量行）；下表为示例：

**权限表（节选示例）**：

```sql
INSERT INTO permissions (name, description) VALUES
('task:read', '查看任务'),
('task:create', '创建任务'),
('task:execute', '执行/控制任务'),
-- ... 全部 134 个权限点见第三节与 scripts/seed_data.json
('user:assign_role', '分配用户角色'),
('role:delete', '删除角色');
```

**角色表**：

```sql
INSERT INTO roles (name, description, is_system) VALUES
('admin', '超级管理员', true),
('tester', '测试工程师（含测试主管）', true),
('algo_engineer', '算法工程师（含质量负责人）', true),
('device_admin', '设备管理员', true),
('guest', '游客', true),
('test_manager', '测试经理（含测试团队管理）', true),
('project_manager', '项目经理（只读查看任务/报告/评估）', true),
('dev_manager', '开发经理（含算法与报告管理）', true);
```

**角色-权限映射**（实际行数与集合以 `scripts/seed_data.json` / 数据库 `role_permissions` 为准，见 §4.1）：

- `admin` → 显式关联 `*` 与 `agent:skill:admin`（`*` 通配全部权限点）
- `tester` → 关联第四节中 `tester = ✓` 的 119 个权限点
- `test_manager` → 与 `tester` 相同（119 个权限点）
- `algo_engineer` → 关联第四节中 `algo_engineer = ✓` 的 108 个权限点
- `dev_manager` → 与 `algo_engineer` 相同（108 个权限点）
- `device_admin` → 关联第四节中 `device_admin = ✓` 的 32 个权限点（含 `algorithm:read`）
- `project_manager` → 关联第四节中 `project_manager = ✓` 的 30 个权限点
- `guest` → 关联第四节中 `guest = ✓` 的 10 个权限点

## 六、落地实现要点

### 6.1 认证中间件（已实现）

[api_gateway/middleware.py](../api_gateway/middleware.py) 已包含 `AuthMiddleware`，从 JWT 中解析 `user_id` / `role_id` / `permissions` 注入 `request.state`，详见 [oauth.md](./oauth.md) 2.5 节。`AUTH_MODE` 支持 `off` / `dev` / `prod` 三模式。

### 6.2 路由层权限校验（可接入）

`api_gateway/application/services/auth/dependencies.py` 提供 `require_permission` 辅助函数：

```python
# 辅助函数
def require_permission(request: Request, perm: str):
    permissions = request.state.permissions or []
    if perm not in permissions and '*' not in permissions:
        raise HTTPException(403, f'缺少权限: {perm}')

# 路由示例
@router.post('')
def create_task(request: Request):
    require_permission(request, 'task:create')
    ...
```

### 6.3 白名单路由（无需鉴权）

以现行 [api_gateway/middleware.py](../api_gateway/middleware.py) `AuthMiddleware.PUBLIC_PATHS` 为准（2026-10-13 对齐，含 INT-51 / INT-147 / INT-179 / INT-180 演进）：

| 路由前缀 | 说明 |
|---|---|
| `/api/v1/auth/login` | 登录入口（前缀覆盖 `/auth/login/encryption-key` 公钥下发，INT-147） |
| `/api/v1/auth/callback` | OAuth 回调 |
| `/api/v1/auth/register` | 注册（仅 dev 模式） |
| `/api/v1/auth/encryption-key` | 登录密码 RSA 公钥下发旧库路径别名（INT-179，与 `/login/encryption-key` 同源——公钥用于加密登录密码，拿公钥本身不得先登录；INT-245 起响应含主/降级两套公钥，降级公钥供 http+IP 非安全上下文 jsencrypt PKCS1v15 用） |
| `/api/v1/auth/refresh` | token 刷新（路由自解析 Bearer 并自验签，过期 token 由路由返回刷新失败语义而非被网关先行拦截；INT-179） |
| `/api/v1/auth/mode` | 当前生效认证模式（INT-180 前端启动自检——登录前前端比对 `VITE_AUTH_MODE` 与后端 `AUTH_MODE`，错位即页面告警） |
| `/api/v1/auth/oauth` | OAuth 公开端点：提供方列表 / 授权跳转 / 授权回调（INT-51；绑定端点位于此前缀内、路由内自校验 Bearer） |
| `/docs`、`/openapi.json`、`/redoc` | API 文档 |
| `/health`、`/socket.io` | 健康检查 / WebSocket |
| `/api/v1/home/stats/summary` | 首页公开统计——**未启用**：现行 `PUBLIC_PATHS` 未放行，该端点仍需 `home:read` 权限（home_bp 路由级 `require_permission` 校验） |

匹配按**路径段边界**（`_is_public_path`：`path == p or path.startswith(p.rstrip('/') + '/')`），非裸 `startswith`——防止 `/api/v1/auth/oauth` 误伤 `/api/v1/auth/oauth-providers` 这类共享字符串前缀的管理端路径（oauth_bp 的 `/oauth-providers` 管理端点须鉴权）。

### 6.4 实施优先级

| 阶段 | 内容 |
|---|---|
| P1 | `AuthMiddleware` + `TokenService` + `auth_bp` 路由（登录/回调/刷新/登出/me） |
| P2 | 开发模式 `LocalOAuthProvider` + 种子数据初始化 |
| P3 | 路由层接入 `require_permission`（按业务模块逐步铺开） |
| P4 | 用户/角色/权限管理 API（`user_bp` / `role_bp`） |
| P5 | 华为云 OAuth Provider（生产模式） |
