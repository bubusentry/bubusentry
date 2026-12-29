---
name: bubusentry-backend-architecture
description: Authoritative Django + DRF + Celery backend architecture, modularization, and safety playbook for BubuSentry. Use whenever adding or modifying backend models, views, serializers, domain commands, services, Celery tasks, migrations, permissions, secret handling, or external HTTP/IM/AI integrations in BubuSentry. Enforces thin views/tasks, single-owner domain commands, transaction/on_commit/lock hygiene, PG+MySQL compatibility, and Gate 1-11 CI guardrails.
---

# BubuSentry 后端架构与 Django/Celery 工程规范

本 Skill 落地 `AGENTS.md` 铁律第 6–11、14 条，与 `tests/test_architecture_guardrails.py`（Gate 1–11）及 `.github/workflows/ci.yml`（SQLite + PostgreSQL 15 + MySQL 8.0 三库矩阵）配套执行。

## 1. 后端分层与复杂度红线（瘦入口、厚领域）

### 四层职责边界
1. **入口壳（`views.py` / `serializers.py` / `tasks.py` / `mcp_server.py` / IM 回调）**
   - `views.py` / `serializers.py`：只做认证鉴权、参数与外键归属校验、序列化与分发，不写复杂状态机。
   - `tasks.py`（Celery 异步薄壳）：**Celery Task 只是调度入口，不是业务逻辑之家**。只传主键 ID（禁止传 ORM 实例），只负责领取/租约/重试编排并立即委派给领域服务（参考 `apps/pipeline/tasks.py` ≤ 250 行）。这样核心逻辑可无 Broker 同步单测。
2. **查询层（`selectors.py` 或轻量只读 Service）**
   - 专注查询、`select_related` / `prefetch_related`、列表剥离大 `payload`/大文本字段、聚合统计；绝不改库。
3. **写命令层（`commands.py` / 领域 `*_service.py`）**
   - **同一业务写动作只有唯一领域入口**。HTTP View、Celery Task、MCP Server、IM 战情室/回调、Workflow Action 必须复用同一个 Command（如 `apps/alerts/commands.py`、`apps/incidents/commands.py`），确保权限、状态流转、审计、去重、抑制联动与 SSE 广播只写一次。
   - 受 Gate 9 AST 门禁强守护：禁止在 View / Engine / MCP / WarRoom 中绕过 Command 直接改写 `alert.handling_status/severity/labels_json` 或 `incident.status/severity/labels_json/assignee/team`。
4. **插件自治层（`plugins/` / `adapters/`）**
   - 第三方协议、认证、重试回执与能力声明完全封装在插件内；业务层只依赖统一领域契约与能力声明，禁止按厂商名堆叠 `if/elif`。

### 复杂度红线（Rule 14 + Gate 11）
- 新增运行时 `.py` 文件默认上限 **1,000 行**；单文件超过 **800 行**（或已列入 `LEGACY_PY_LINE_BASELINE`）再加新功能时，**先抽离本次涉及的领域服务/查询/命令，再叠加新能力**。
- 每次把存量超线文件拆短后，顺手把 `tests/test_architecture_guardrails.py` 的 `LEGACY_PY_LINE_BASELINE` 往下调紧（只减不增）。

---

## 2. Django + Celery 五大高危坑（过往 P1/P2 复盘沉淀）

### 坑 1：事务边界与异步/缓存交接（`on_commit` 铁律）
- **严禁在 `with transaction.atomic():` 内直接调用 `.delay()`、刷新 Redis 缓存或发 SSE 广播**——事务未提交时 Worker 先读库会 `DoesNotExist` 或读到旧值，事务回滚更会造成幽灵任务/脏缓存。一律用 `transaction.on_commit(...)` 或事务发件箱（Outbox）表。
- **严禁在 `with transaction.atomic():` 内 `return Response(..., 400)`**——Django 只在抛异常时回滚，提前 `return` 会静默部分提交！参数与业务规则校验必须前置到 `Serializer.validate()` 或 `atomic()` 之前。

### 坑 2：持锁期外部 I/O 与过期写回（短锁 + 租约 + 条件写回）
- **严禁在 `select_for_update()` 行锁内执行任何外部 HTTP / IM / SMTP / LDAP / AI / MCP 调用**。
- 标准三段式：
  1. **短事务原子领取**：锁行检查前置状态 → 标记 `PROCESSING` + `lease_expires_at` → 提交释放锁；
  2. **锁外外部调用**：所有 `requests` / `httpx` / SDK 调用必须显式传 `timeout=(connect, read)`（受 Gate 5 强制守护），捕获第三方异常并区分「可重试故障 / 结果未知 / 永久失败」；
  3. **短事务条件写回**：再次核对状态/代次/租约后再写终态，严禁旧重试覆盖已终态记录。

### 坑 3：应用层查重并发穿透 & ORM QuerySet 缓存冻结
- **并发唯一性**：凡「同域不可重键/重名」约束，不能只靠 `if Model.objects.filter(...).exists()`，必须落数据库级 `UniqueConstraint`（并捕获 `IntegrityError` 转为可控 `400`）。
- **QuerySet 复用防冻结**：在批量导入/循环构造校验器或 DRF Serializer 复用基类 QuerySet 时，务必通过 `.all()` 克隆，防止旧结果集缓存冻结导致新建/停用记录不可见。
- **反 N+1**：凡 Serializer 访问外键或 M2M 字段，ViewSet 必须配齐 `select_related` / `prefetch_related` 并在读取时走预取结果（不要 `.filter(...)` 穿透预取缓存）。

### 坑 4：严禁宽泛 `except Exception: pass` 静默吞异常
- 受 Gate 7 棘轮守护，禁止新增任何静默 `except ...: pass`。
- 面向用户的调试/测试/回调接口必须捕获外部异常转为可控语义响应（`400/502` 或 `{ok: false, error: ...}`），绝不裸抛 `500`；非阻断旁路记录 `logger.warning(..., exc_info=True)` 留痕。

### 坑 5：双库兼容（PostgreSQL 15 + MySQL 8.0）与零硬编码域名
- CI 在 SQLite、PostgreSQL 15、MySQL 8.0 三套库上跑全量回归：注意 `UniqueConstraint` 对 `NULL` 的语义差异（如需要根级唯一约束，显式维护规范化列如 `root_key`）、`select_for_update` 兼容性与 `utf8mb4` 长度限制。
- 严禁在运行时业务代码中出现硬编码域名、`localhost`、`127.0.0.1`（受 Gate 6 守护），对外地址一律走配置/环境变量或当前请求动态 Origin。

### 坑 6：View 手写 `bool()` / `int()` 入参转换与双入口校验分叉
- **严禁在 View / `@action` 中对 `request.data` 手写 `bool(...)` 或 `int(...)` 做业务参数解析**：Python 中 `bool("false") == True`（multipart/表单字符串误触发）、`int(1.5) == 1`（小数被静默截断）、`isinstance(True, int) == True`（布尔被当成整数 `1`）都是高频线上陷阱。
- **唯一做法**：所有非空写操作或被 `>= 2` 个入口共用的动作，一律收口到一个共享 DRF Input `Serializer`（使用 `BooleanField` 与严格正整数校验，拒绝布尔、小数、非正整数及超数据库整型范围的值，明确区分「未传」与「非法值」），View 只负责调用 `ser.is_valid(raise_exception=True)` 后把强类型参数交给领域服务。

### 坑 7：行锁重读目标消失的 500 / 假成功与无目标 ID 误刷新
- 在 `transaction.atomic()` 内通过 `select_for_update()` 重读目标记录时，**严禁裸用 `.get()`**（并发删除时裸抛 `DoesNotExist` 变 500），也**严禁在 `locked is None` 时回退返回内存旧实例**（制造 200 假成功）。必须使用 `.first()` 并在目标消失时统一抛出 DRF `NotFound`（404）或显式 `409`。
- 针对**已打开/已存在的对象**发起刷新或局部更新时，请求必须显式携带目标主键 ID 并在服务端按 `(workspace_id, parent_id, pk)` 校验与加锁，严禁仅凭父对象查询去改写或重建已被删除/替换的其他记录。

---

## 3. BubuSentry 公共原语唯一归属速查表（禁止另起炉灶）

新增任何权限、多租户、组织解析、凭证或写操作时，**先查此表直接复用**：

| 业务决定 / 机制 | 唯一权威入口 | 对应门禁 / 约束 |
| --- | --- | --- |
| 平台超管判断（自动排除 Workspace API Key） | `apps.workspace.permissions.is_effective_superuser(user)` | **Gate 1** 禁止手写 `.is_superuser` |
| 末位启用超管不可停用/删除/登录锁定 | `core.system.views.user.ensure_active_superusers_preserved(...)` | **Gate 2** 禁止绕过直接设 `is_active = False` |
| 协作空间角色判定与批量解析 | `apps.workspace.permissions.has_workspace_role` / `get_user_workspace_role` / `apps.workspace.grants.resolve_user_workspace_role(s_map)` | **Gate 3** 禁止手写 `role == "owner"` |
| 启用态组织角色/部门解析 | `apps.workspace.org_resolver.get_user_active_roles*` / `get_user_active_dept_context` / `expand_dept_ids` | **Gate 3** 禁止手写 `[r for r in u.role.all() if r.status]` |
| 跨空间外键与 ID 列表零信任校验 | `apps.workspace.mixins.validate_workspace_fk_fields` / `validate_workspace_id_list_fields` | Rule 7 租户隔离 |
| 告警处置/批量关闭评论策略校验 | `apps.workspace.policy.validate_alert_action_comment` | **Gate 4** 单一校验入口 |
| 告警状态/严重级/标签写操作 | `apps.alerts.commands.{handle_alerts, handle_alert, batch_handle_alerts, batch_close_alerts, set_alert_severity, add_alert_labels, remove_alert_labels}` | **Gate 9** 单一写命令层 |
| 故障单全生命周期写操作 | `apps.incidents.commands.{ack_incident, unack_incident, reassign_incident, resolve_incident, reopen_incident, snooze_incident, wake_incident, add_incident_comment, update_incident_details, set_incident_labels, create_manual_incident, merge_incidents, attach_alerts_to_incident, batch_execute_incident_action}` | **Gate 9** 单一写命令层 |
| 敏感凭证 Fernet 加密、脱敏、留空保活与显式清空 | `apps.common.secrets.{encrypt_config_dict, decrypt_config_dict, mask_config_dict, preserve_or_encrypt_secret, encrypt_system_config_value, mask_system_config_value, sanitize_secret_text}` | Rule 8 凭证生命周期安全 |

---

## 4. 后端改动强制验证闭环

完成任何后端改动后，依次跑通以下检查（全部绿色才可提交）：

```bash
# 1. Django 系统检查与迁移一致性（绝不遗漏迁移文件）
python3 backend/manage.py check --settings=application.settings.test
python3 backend/manage.py makemigrations --check --dry-run --settings=application.settings.test

# 2. 11 道可执行架构门禁（权限/超管/超时/域名/吞异常/命令边界/行数棘轮）
pytest -q tests/test_architecture_guardrails.py

# 3. 相关业务回归 + 全量测试（以及无空白/冲突标记）
pytest -q
git diff --check
```

- 涉及权限、并发、迁移或锁机制的修复，**必须补一条「回滚该修复必然变红」的自动化回归用例**。
- 涉及数据库唯一约束或复杂 SQL 的改动，推送后核对 `.github/workflows/ci.yml` 中 `backend-postgres` 与 `backend-mysql` 两路真库结果。
