# 多源统一告警收敛与事件响应平台（BubuSentry）架构设计蓝图

> [!NOTE]
> 本文档记录 BubuSentry 的核心架构设计与模块边界：控制面（用户、角色、菜单、系统配置、审计日志）与高频告警业务域（`backend/apps/`）彻底解耦，面向可私有化部署的多源告警治理与 On-Call 故障响应场景。

---

## 1. 技术选型定案总览

| 维度 | 选定方案 | 关键设计约束 |
| :--- | :--- | :--- |
| **控制面底座** | `backend/core` + Vue 3 控制台（Apache-2.0） | 承担基础控制面（JWT、用户/角色/菜单/按钮权限、审计日志、主题框架）；核心高频告警链路完全绕过重中间件 |
| **后端技术栈** | Python 3.11+ / Django 4.2 LTS / DRF 3.15 / Celery 5.4 / `drf-spectacular` | 全标准 OpenAPI 3.0 文档；配置严格走环境变量（`django-environ`），禁止任何硬编码凭据 |
| **前端技术栈** | Vue 3 / TypeScript / Vite / Pinia / Element Plus | 常规配置表使用内置 `FastCrud` 提效；核心业务台（告警台、映射调试器、排班日历、看板）纯 Vue 3 定制开发 |
| **数据库** | **同时兼容 PostgreSQL 15+ 与 MySQL 8.0** | 仅用标准 Django ORM 与 `models.JSONField`；**禁止使用 PG 专属 `GinIndex`/`ArrayField`**；标签检索通过独立关系索引表保证双库高性能 |
| **缓存与队列** | **Redis 7 一体化** | 统一承担 Celery Broker、去重分布式锁、Webhook 限流、规则热更新 Pub/Sub、CMDB 富化缓存 |
| **隔离模型** | **Workspace（协作空间）+ Team（值班团队）两级隔离** | 所有业务表带 `workspace_id`；用户可跨多个 Workspace 与多个 Team |
| **告警接入源** | Zabbix / Prometheus / 阿里云 / 腾讯云 / 通用 Webhook | 插件化 Adapter + 界面可配置 JMESPath/正则字段映射 + 样本在线试跑测试 |
| **外部富化** | 静态字典映射表 + 通用 HTTP 富化器 | 不硬编码任何私有 CMDB，支持客户零代码对接外部资产接口（带缓存与超时降级） |
| **通知渠道** | 企微群机器人 / 企微自建应用（个人+交互卡片）/ 钉钉 / 飞书 / SMTP 邮件 / 通用 Outbound Webhook | 统一 `BaseNotifier` 抽象 + Jinja2 模板 + 发送日志与指数退避重试 |

---

## 2. `bubusentry` 底座裁剪与工程目录规划

### 2.1 复用、裁剪与隔离边界

| 策略 | 模块范围 | 说明 |
| :--- | :--- | :--- |
| **直接复用** | `core.system`（用户、角色、菜单、按钮权限、登录日志、操作审计日志、系统参数） | 承担全局管理面与菜单/按钮级 RBAC |
| **建议裁剪** | 省市区地址表、通用文件附件演示模块、无用示例 CRUD | 初始化仓库后直接移除，精简表结构、降低安全暴露面 |
| **绝不耦合** | 高频 Webhook 接入接口、`RawEvent` / `Alert` / `Incident` 核心大表 | **不继承** `bubusentry` 的 `CoreModel`（避免冗余外键和慢审计），**不走** `CustomModelViewSet` 与全局操作日志中间件 |
| **权限增强** | Workspace + Team 数据隔离层（`drf-access-policy` + `WorkspaceScopedMixin`） | 替代 `bubusentry` 单部门 `dept_belong_id` 数据范围，支持一人多空间/多团队 |

### 2.2 推荐项目目录结构

```text
bubusentry/
├── backend/
│   ├── application/                 # bubusentry 入口配置（改造为 settings/base.py, dev.py, prod.py）
│   ├── bubusentry/                     # 裁剪后的 bubusentry 控制面内核（IAM基础/菜单/审计）
│   └── apps/                        # 独立商业业务域（完全可独立演进或拆服务）
│       ├── workspace/               # Workspace 协作空间、Team 团队、成员与空间级 RBAC 策略
│       ├── integrations/            # 接入源配置、5 大内置 Adapter、JMESPath 映射引擎、在线调试 API
│       ├── enrichments/             # Key:Value 标签规则引擎、静态字典表、通用 HTTP CMDB 富化器
│       ├── pipeline/                # Celery 流水线任务：去重、静默、聚合、路由、升级调度
│       ├── alerts/                  # RawEvent、Alert、AlertLabel 模型与检索接口
│       ├── incidents/               # Incident 故障派单、状态机、认领/转派/解决、Timeline 审计
│       ├── oncall/                  # 值班排班表、轮值计算引擎、临时换班、多级升级策略
│       ├── notifications/           # 全渠道 Notifier、Jinja2 模板、企微卡片回调、发送日志与重试
│       └── analytics/               # MTTA/MTTR、降噪比、高频噪声 TopN、团队响应大盘
├── web/                             # bubusentry Vue3 前端（内置管理台 + 独立业务视图）
├── docker/                          # Dockerfile, docker-compose.yml (App + Worker + Beat + Redis + DB + Nginx)
└── tests/                           # pytest + pytest-django 单元测试与集成测试
```

---

## 3. 核心架构与数据流设计

### 3.1 端到端告警处理流水线

```mermaid
flowchart LR
    subgraph Sources["多源监控系统"]
        S1["Zabbix"]
        S2["Prometheus"]
        S3["阿里云 CMS"]
        S4["腾讯云监控"]
        S5["通用 Webhook / Splunk"]
    end

    subgraph Ingest["轻量接入网关 (无重中间件)"]
        G1["Token / HMAC 鉴权 + 限流"]
        G2["写入 RawEvent + 投递 Redis"]
    end

    subgraph Pipeline["Celery 异步处理流水线"]
        P1["1. Adapter 拆包"]
        P2["2. 字段映射 (JMESPath/Regex)"]
        P3["3. 富化 (静态表 / HTTP CMDB / 标签规则)"]
        P4["4. 指纹去重 (Redis锁 + Upsert Alert)"]
        P5["5. 静默屏蔽 (一次性 / Crontab / 永久)"]
        P6["6. 聚合分组 (Grouping Window)"]
        P7["7. 路由派单 (查值班表 -> 生成 Incident)"]
    end

    subgraph Dispatch["通知与响应闭环"]
        D1["多级升级调度 (L1 -> L2 -> L3)"]
        D2["全渠道 Notifier (企微/钉钉/飞书/邮件/Webhook)"]
        D3["企微交互卡片回调 / Web 控制台"]
    end

    S1 & S2 & S3 & S4 & S5 --> G1 --> G2 --> P1 --> P2 --> P3 --> P4 --> P5 --> P6 --> P7
    P7 --> D1 --> D2
    D2 <--> D3
    D3 -.->|"认领 / 转派 / 解决 (取消后续升级)"| D1
```

### 3.2 Incident（故障派单）生命周期状态机

```mermaid
stateDiagram-v2
    [*] --> Triggered: 路由命中创建故障单 / 派给值班人
    Triggered --> Triggered: 超时未认领触发升级 (L1 -> L2 -> L3)
    Triggered --> Acknowledged: 人员认领 (Web / 企微卡片)
    Triggered --> Resolved: 关联告警全部自动恢复 (可配置开关)
    Acknowledged --> Acknowledged: 转派他人或团队 / 补充处理备注
    Acknowledged --> Resolved: 人工标记解决 或 告警全恢复
    Resolved --> Triggered: 同指纹告警在重开窗口内再次触发 (Reopen)
    Resolved --> [*]: 归档并计入 MTTA / MTTR 统计
```

---

## 4. 核心数据库模型设计（MySQL 8.0 & PostgreSQL 15 双库兼容）

> [!IMPORTANT]
> **双库高性能标签查询方案**：为同时兼容 MySQL 8.0 和 PostgreSQL 15+，告警和故障单除了在主表保存一份冗余 `labels_json`（用于详情快速展示）外，同步维护轻量的关系型倒排表 `alert_labels` / `incident_labels`，建立联合索引 `(workspace_id, label_key, label_value)`。无论底层是 MySQL 还是 PG，按任意多个 `Key:Value` 组合筛选均走 B-Tree 索引，避免 JSON 函数全表扫描。

### 4.1 核心实体关系图（ER）

```mermaid
erDiagram
    WORKSPACE ||--o{ TEAM : contains
    WORKSPACE ||--o{ INTEGRATION : owns
    WORKSPACE ||--o{ ALERT : scopes
    WORKSPACE ||--o{ INCIDENT : scopes
    INTEGRATION ||--o{ RAW_EVENT : receives
    INTEGRATION ||--o{ ALERT : produces
    INCIDENT ||--o{ ALERT : groups
    ALERT ||--o{ ALERT_LABEL : indexed_by
    INCIDENT ||--o{ INCIDENT_LABEL : indexed_by
    INCIDENT ||--o{ INCIDENT_TIMELINE : records
    TEAM ||--o{ ONCALL_SCHEDULE : schedules
    TEAM ||--o{ ESCALATION_POLICY : defines
    WORKSPACE ||--o{ ROUTING_RULE : routes
    ROUTING_RULE }o--|| ESCALATION_POLICY : targets
    WORKSPACE ||--o{ NOTIFICATION_CHANNEL : configures
    INCIDENT ||--o{ NOTIFICATION_LOG : dispatches
```

### 4.2 核心 16 张业务表清单与关键字段

#### A. 组织与多空间隔离（`apps/workspace`）
1. **`workspaces`**：`id`, `name`, `slug(UNIQUE)`, `status`, `settings(JSON)`, `created_at`
2. **`workspace_members`**：`id`, `workspace_id`, `user_id`, `role_code(owner/admin/member/viewer)`, `UNIQUE(workspace_id, user_id)`
3. **`teams` & `team_members`**：`id`, `workspace_id`, `name`, `description`；成员表 `team_id`, `user_id`, `is_leader`, `UNIQUE(team_id, user_id)`

#### B. 接入与可配置富化（`apps/integrations` & `apps/enrichments`）
4. **`integrations`（接入源实例）**：
   - `id`, `workspace_id`, `name`, `adapter_type(zabbix/prometheus/aliyun/tencent/webhook)`
   - `integration_key(UUID, UNIQUE)`（拼入 Webhook URL）
   - `secret_hash` / `auth_mode(token_header/token_query/hmac_sha256)`
   - `mapping_config(JSON)`（字段映射、级别映射、恢复判定、去重键、标签提取）
   - `auto_resolve_minutes(INT, default=0)`（0 表示不自动超时恢复，适合无恢复回调的日志告警）
   - `is_active`, `rate_limit_rpm`
5. **`enrichment_sources`（外部资产富化源）**：
   - `id`, `workspace_id`, `name`, `source_type(static_table / http_api)`
   - `match_label_key`（如 `host_ip` 或 `instance_id`）
   - `config(JSON)`（HTTP 类型的 URL、Method、Headers、Timeout、CacheTTL、返回值 JMESPath 映射）
   - `is_active`
6. **`static_enrichment_entries`（静态字典映射条目）**：
   - `id`, `source_id`, `lookup_key(INDEX)`, `extra_labels(JSON)`（如 `10.182.32.10` → `{"app": "posp", "owner": "zhangsan", "env": "prod"}`）
7. **`tag_rules`（动态标签规则）**：
   - `id`, `workspace_id`, `name`, `priority(INT)`, `matchers(JSON)`（支持 `=`, `!=`, `=~` 正则, `in`, `contains`）, `add_labels(JSON)`, `stop_on_match(BOOL)`, `is_active`

#### C. 原始事件、去重告警与标签索引（`apps/alerts`）
8. **`raw_events`（原始事件流水，定期清理/归档）**：
   - `id(BIGINT)`, `workspace_id`, `integration_id`, `payload(JSON)`, `headers(JSON)`, `process_status(pending/done/failed)`, `error_msg`, `received_at(INDEX)`
9. **`alerts`（标准化去重告警）**：
   - `id(BIGINT)`, `workspace_id`, `integration_id`, `incident_id(NULLABLE, FK)`
   - `fingerprint(CHAR(64))`（`SHA256(workspace_id + dedup_key)`）
   - `title(VARCHAR(512))`, `description(TEXT)`, `severity(P0/P1/P2/P3/P4)`, `host(VARCHAR(128))`, `external_url`
   - `status(firing/resolved)`, `is_silenced(BOOL)`, `silenced_by_rule_id`
   - `labels_json(JSON)`, `trigger_count(INT, default=1)`
   - `first_fired_at`, `last_fired_at`, `resolved_at`
   - **关键索引**：`(workspace_id, fingerprint, status)`、`(workspace_id, status, last_fired_at)`、`(incident_id)`
10. **`alert_labels`（双库通用标签检索索引表）**：
    - `id(BIGINT)`, `workspace_id`, `alert_id(FK, CASCADE)`, `label_key(VARCHAR(64))`, `label_value(VARCHAR(255))`
    - **关键索引**：`(workspace_id, label_key, label_value)`

#### D. 降噪、路由与故障派单（`apps/incidents` & `apps/pipeline`）
11. **`silence_rules`（静默屏蔽规则）**：
    - `id`, `workspace_id`, `name`, `matchers(JSON)`, `mode(once/cron/eternal)`, `starts_at`, `ends_at`, `cron_expr`, `cron_duration_minutes`, `reason`, `creator_id`, `is_active`
12. **`routing_rules`（聚合与路由分派规则）**：
    - `id`, `workspace_id`, `name`, `priority(INT)`, `matchers(JSON)`
    - `group_by_keys(JSON)`（如 `["service", "env"]`，空则每条告警独立建单）
    - `group_wait_seconds(INT, default=30)`, `group_interval_seconds(INT, default=300)`
    - `target_type(escalation_policy / team / users)`, `target_id` / `target_user_ids(JSON)`
    - `notify_channel_ids(JSON)`（附加抄送群机器人/Webhook）
    - `is_default(BOOL)`（兜底路由）, `is_active`
13. **`incidents`（面向人的故障派单）**：
    - `id(BIGINT)`, `workspace_id`, `incident_no(VARCHAR(32), UNIQUE)`（如 `INC-20261126-0001`）
    - `group_key(CHAR(64), INDEX)`（用于聚合窗口内复用未关闭的 Incident）
    - `title`, `severity(P0~P4)`, `status(triggered/acknowledged/resolved)`
    - `team_id`, `assignee_id`, `escalation_policy_id`, `current_escalation_level(INT)`
    - `labels_json(JSON)`, `alert_count(INT)`
    - `triggered_at`, `acknowledged_at`, `resolved_at`, `mtta_seconds`, `mttr_seconds`
    - 配套 **`incident_labels`** 表结构同 `alert_labels`
14. **`incident_timelines`（全过程审计时间线）**：
    - `id(BIGINT)`, `incident_id`, `actor_type(system/user)`, `actor_id`, `event_type(created/grouped/notified/escalated/acked/reassigned/commented/resolved/reopened)`, `content(TEXT)`, `meta(JSON)`, `created_at`

#### E. 值班排班、升级策略与通知（`apps/oncall` & `apps/notifications`）
15. **`oncall_schedules` / `oncall_layers` / `oncall_overrides` & `escalation_policies` / `escalation_steps`**：
    - 排班支持多层级（主值班/备值班）、按天/按周轮换、按生效时间段生效、临时换班（Override 优先级最高）。
    - 升级策略包含多阶梯 `step_order`、`delay_minutes`（如 0 / 10 / 20）、目标（指定排班表 / 指定人）、通知渠道（企微应用 / 短信 / 邮件 / 群机器人）。
16. **`notification_channels` & `notification_logs`**：
    - `notification_channels`：`id`, `workspace_id`, `name`, `channel_type(wecom_bot/wecom_app/dingtalk/feishu/email/webhook)`, `config(JSON, 敏感字段 AES 加密存库)`, `template_override(TEXT)`, `is_active`。
    - `notification_logs`：`id(BIGINT)`, `workspace_id`, `incident_id`, `channel_id`, `recipient`, `status(pending/success/failed)`, `payload(JSON)`, `response_body(TEXT)`, `retry_count`, `next_retry_at`, `created_at`。

---

## 5. 五大关键引擎技术细节

### 5.1 插件化 Adapter + 可配置映射引擎
- 所有 Adapter 实现统一抽象类 `BaseAlertAdapter`：
  - `split_events(payload, headers) -> list[dict]`（将批量推送拆分为单事件列表）
  - `default_mapping() -> dict`（提供开箱即用的默认映射模板）
  - `verify_signature(request, integration) -> bool`（校验各厂商或通用 HMAC 签名）
- **映射执行器**：使用 `jmespath` 提取字段 + `re` 正则提取标签，所有表达式在保存配置时做**语法静态校验**，杜绝坏规则上线。
- **在线试跑 API（商业化亮点）**：`POST /api/v1/integrations/{id}/dry-run/` —— 前端贴入一条真实告警 JSON，后端直接跑完「Adapter 拆包 → 字段映射 → 富化 → 标签规则 → 静默/路由命中预测」，**不落库、不发通知**，实时返回每一步的输入输出。

### 5.2 外部资产富化（CMDB 解耦设计）
- **静态表富化**：查 `static_enrichment_entries`，支持 Excel/CSV 批量导入与页面维护。
- **通用 HTTP 富化器**：当告警包含 `match_label_key`（如 `host_ip`）时：
  1. 先查 Redis 缓存（`enrich:{source_id}:{lookup_key}`，默认 TTL 10 分钟，空结果也短缓存 60 秒防穿透）；
  2. 未命中则带严格超时（`connect=1s, read=2s`）请求客户配置的外部 HTTP 接口；
  3. 按配置的 JMESPath 把返回的 JSON 字段写入告警 `labels`；
  4. **熔断与降级**：外部 CMDB 超时或 5xx 时直接跳过富化并打告警指标，**绝不阻塞主告警链路**。

### 5.3 高并发去重与聚合竞态控制
- **指纹去重**：在 Celery Worker 中针对 `lock:fp:{workspace_id}:{fingerprint}` 加 Redis 分布式锁（TTL 10s），事务内完成 `Alert` 查询与创建/原子自增（`F('trigger_count') + 1`），彻底消除老系统并发写重与丢失计数问题。
- **聚合分组（Grouping）**：
  - 路由命中后计算 `group_key = sha256(workspace_id + routing_rule_id + sorted(group_by_values))`；
  - 若当前存在同 `group_key` 且未 `resolved` 的 `Incident`，直接把新 `Alert` 挂到该 `Incident` 下（更新 `alert_count`、在时间线记一条归并记录，按 `group_interval` 节流发送增量摘要）；
  - 若不存在，则新建 `Incident`，等待 `group_wait_seconds`（如 30s，收集首波关联告警）后统一触发首次派单通知。
- **事务提交后投递**：使用 `transaction.on_commit(lambda: dispatch_incident.delay(incident.id))`，**从机制上根除老系统“数据库还没提交完、Celery 就读到旧数据发出去了”的竞态 Bug**。

### 5.4 值班轮值计算与多级升级调度
- **当前值班人计算**：纯函数 `resolve_oncall_user(schedule_id, at_time)`：
  1. 先查 `oncall_overrides` 是否存在覆盖 `at_time` 的临时换班记录；
  2. 否则按各 `oncall_layer` 的 `start_time`、`rotation_type`（天/周）和成员顺序取模计算，支持提前预览未来 30 天的排班日历。
- **多级升级调度（幂等防重）**：
  - 新建 `Incident` 后，立即执行 Step 1 通知，同时将后续升级步骤写入 Redis ZSET（score 为触发时间戳）或 Celery `apply_async(countdown=delay)`；
  - 到期执行前**二次校验数据库**：仅当 `incident.status == 'triggered'` 且 `current_escalation_level < step.order` 时才发送升级通知；一旦值班人认领或解决，后续升级自动失效。

### 5.5 企业微信自建应用与交互卡片闭环
- 推送给企微自建应用的消息使用**企业微信模板卡片（按钮交互型 `button_interaction`）**，卡片内置按钮：
  - `[认领接手]`（`key="ack:{incident_id}"`）
  - `[标记解决]`（`key="resolve:{incident_id}"`）
  - `[查看详情]`（跳转 Web 故障单详情页）
- 回调接口 `POST /api/v1/callbacks/wecom/{channel_id}/`：
  - 严格校验企微 `msg_signature` + AES 解密；
  - 通过企微 `UserID` 映射系统用户，校验 Workspace 权限后执行状态流转；
  - 写入 `incident_timelines`，并同步更新企微卡片为「已由 XXX 认领」置灰状态，避免重复操作。

---

## 6. 核心 API 接口清单规划

| 分组 | 关键端点 | 鉴权方式 |
| :--- | :--- | :--- |
| **告警接入网关** | `POST /api/v1/ingest/{integration_key}/` | Integration Token / HMAC（绕过 bubusentry RBAC） |
| **交互回调入口** | `GET/POST /api/v1/callbacks/wecom/{channel_id}/` | 企微官方签名校验 |
| **空间与团队** | `CRUD /api/v1/workspaces/`、`/members/`、`/teams/`、`GET /my-permissions/` | JWT + Workspace RBAC |
| **接入源与映射** | `CRUD /api/v1/integrations/`、`POST /{id}/rotate-secret/`、`POST /{id}/dry-run/` | JWT + Workspace Admin |
| **富化与规则** | `CRUD /api/v1/enrichments/`、`/tag-rules/`、`/silence-rules/`、`/routing-rules/` | JWT + Workspace RBAC |
| **告警检索** | `GET /api/v1/alerts/`（支持多 `label=k:v` 筛选）、`GET /alerts/{id}/raw-events/` | JWT + Workspace Member |
| **故障派单操作** | `GET /api/v1/incidents/`、`POST /{id}/ack/`、`POST /{id}/reassign/`、`POST /{id}/resolve/`、`POST /{id}/comments/`、`POST /batch-action/` | JWT + Responder+ |
| **排班与升级** | `CRUD /api/v1/oncall/schedules/`、`GET /{id}/calendar/`、`CRUD /{id}/overrides/`、`CRUD /oncall/escalation-policies/` | JWT + Team Manager+ |
| **通知与日志** | `CRUD /api/v1/notifications/channels/`、`POST /{id}/test/`、`GET /notifications/logs/`、`POST /logs/{id}/retry/` | JWT + Workspace Admin |
| **度量看板** | `GET /api/v1/analytics/overview/`（MTTA/MTTR/降噪比）、`/trend/`、`/top-noise/` | JWT + Viewer+ |

---

## 7. 迭代实施路线图（4 个 Sprint，8 周可交付完整商业 V1.0）

| Sprint | 周期 | 交付内容与验收标准 |
| :--- | :---: | :--- |
| **Sprint 1：底座裁剪与接入引擎** | 2 周 | 拉取并裁剪 `bubusentry`；改造双库配置与 Docker Compose；完成 Workspace/Team 两级隔离；实现 5 大 Adapter + JMESPath 字段映射引擎 + 在线试跑调试器 + Redis 队列削峰。 |
| **Sprint 2：收敛、标签、富化与 SSE 实时告警台** | 2 周 | 完成分布式锁指纹去重 + 双库 `alert_labels` 索引表 + 人工处置状态机（未处理/处理中/观察中/已关闭/操作记录/批量关闭）；实现 `Key:Value` 标签规则引擎、静默屏蔽（一次性/`croniter`/永久）、静态字典表 + 通用 HTTP CMDB 富化器（带缓存降级）；升级 Dry-Run 全链路预览；用 **ASGI SSE + Redis Pub/Sub** 彻底替换旧前端定时器轮询，交付三栏实时值班告警台。 |
| **Sprint 3：聚合派单、排班与全渠道** | 2 周 | 完成 Grouping 告警聚合、路由分派、Incident 状态机（认领/转派/解决/时间线）；实现值班排班日历 + 临时换班 + 多级超时升级；打通企微群/企微自建应用交互卡片、钉钉、飞书、邮件、Outbound Webhook。 |
| **Sprint 4：运营看板、压力测试与交付包** | 2 周 | 完成 MTTA/MTTR 与降噪大盘、自动数据清理任务（分批无锁删除，兼容 MySQL/PG）、单测覆盖核心流水线、告警风暴压测（验证 500+ TPS 稳定不丢单）、输出一键私有化部署包与接口文档。 |

---

## 8. 参考文档

- 核心设计规范与架构红线：[AGENTS.md](../AGENTS.md)
- 部署与运维手册：[docs/deployment.md](deployment.md)
- 生产可靠性与故障恢复压测报告：[docs/production-reliability-report-v1.1.md](production-reliability-report-v1.1.md)
- 迭代路线图与验收记录：[docs/sprint_roadmap.md](sprint_roadmap.md)
