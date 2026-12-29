# BubuSentry（布布哨兵）V1.1 生产可用性与故障恢复实测报告

> **面向读者**：企业技术负责人（CTO）、运维与 SRE 负责人、私有化交付工程师
>
> **测试基线**：`main @ 5308e5a`（基础故障注入与浏览器轮次采集自 `6b34236`，重试防重复验于 `3d2db14`，20,000 条三源混合风暴、跨空间 `UNKNOWN` 非阻塞、人工重试在途租约互斥、归并摘要诚实审计及双库 `419/419` 终验于 `5308e5a`）· **实测日期**：`2026-12-27 ~ 2026-12-28`
>
> **核心口径声明**：本报告严格区分两类证据——① **真实多进程异步实机验证**（全新空库冷启动 PostgreSQL 15.20、真实 Redis 7、独立 Uvicorn / Celery Worker / Celery Beat 进程、`CELERY_TASK_ALWAYS_EAGER=False`、真实 Nginx 反代、真实 Google Chrome CDP 与本地只追加受控 HTTP 接收端）；② **离线双库自动化回归**（`application/settings/test.py` 启用 `CELERY_TASK_ALWAYS_EAGER=True`，在真实 PostgreSQL 15.20 与 MySQL 8.0.46 上分别执行全量 `pytest`）。两类结果分栏列示，互不混写。

---

## 一、实测环境规格与部署拓扑

### 1.1 硬件与运行环境
| 维度 | 实测规格 |
| :--- | :--- |
| **代码版本** | `git commit 5308e5a`（含 `6b34236` / `3d2db14` 交付基线及跨空间 `UNKNOWN` 独立状态、人工重试租约互斥与摘要审计修复） |
| **容器资源配额（单机标准档）** | 主数据库 PostgreSQL `15.20` 隔离容器（`4C / 4GB`，`max_connections=300`，`shared_buffers=512MB`）；Redis `7` 隔离容器（`2C / 1GB`，`appendonly yes`）；兼容验证库 MySQL `8.0.46` 容器（`2C / 2GB`，`utf8mb4_unicode_ci`） |
| **后端 API 与异步引擎** | • **高并发风暴接入档（S2.1）**：内置 `Gunicorn WSGI`（`4 workers × 8 threads = 32` 有界长连接，`DB_CONN_MAX_AGE=60`）+ `4` 个独立 Celery Worker 进程（`4 × 4 = 16` 并发，零 Eager）+ 独立 Celery Beat<br>• **标准全栈与故障注入档（S2.2–S2.9）**：`Nginx` 反向代理（无缓冲 SSE，自定义非 `localhost` 域名）+ `Uvicorn ASGI`（`--workers 2`，`DJANGO_ENV=prod`，`DEBUG=False`）+ 独立 Celery Worker（`4 threads`，`CELERY_TASK_ALWAYS_EAGER=False`）+ 独立 Celery Beat |
| **宿主机环境（脚注说明）** | 标准 Linux ARM64 OCI 隔离容器（Apple `container` 运行时，宿主机 16 核 / 64 GB RAM；后端应用与压测客户端运行于本机进程，数据库与 Redis 受容器 CPU/内存硬限额隔离） |
| **受控外部接收端** | 本地只追加（Append-Only）脱敏 HTTP 接收端（支持 `200 OK`、注入 `500/504`、先落盘后延迟 4s/12s、完整记录 `X-BubuSentry-*` 投递头与 JSON 报文） |

### 1.2 实测运行拓扑
```text
Browser / Monitoring Webhook
        │  Custom Non-localhost Origin
        ▼
┌─────────────────────────────────────────┐
│ Nginx Reverse Proxy (nginx:alpine)      │
│ • Vue 3 生产静态资源 (web/dist)          │
│ • /api/v1/alerts/stream/ (无缓冲 SSE)   │
└───────────────────┬─────────────────────┘
                    ▼
┌─────────────────────────────────────────┐
│ BubuSentry Backend (Uvicorn · 2 workers)│
└─────────┬───────────────────────┬───────┘
          ▼                       ▼
┌───────────────────┐   ┌────────────────────┐
│ PostgreSQL 15.20  │   │ Redis 7 (AOF)      │
│ (MySQL 8.0.46 双验)│   │ Broker/Cache/SSE   │
└─────────▲─────────┘   └───────▲──────▲─────┘
          │                     │      │
    ┌─────┴──────────┬──────────┴┐   ┌─┴───────────────────┐
    │ Celery Worker  │ Celery    │   │ 只追加受控接收端      │
    │ (4 threads)    │ Beat      │   │ (超时/500/幂等键审计) │
    └────────────────┴───────────┘   └─────────────────────┘
```

---

## 二、阶段 1 · 私有化冷启动与双库自动化基线

### 2.1 全新空库初始化与双库自动化回归（QA-05 分栏列示）
- **空库初始化**：在全新空库分别执行 `python backend/manage.py migrate --noinput` 与连续两次 `python backend/manage.py bootstrap_bubusentry`，校验表前缀、历史表清理及二次幂等性。
- **双库离线回归**：使用 `application/settings/test.py`（`CELERY_TASK_ALWAYS_EAGER=True`，验证业务规则、权限边界、状态机与双库 ORM 兼容；真实异步行为由第三、四节独立 Worker/Beat 实机验证覆盖）。

| 数据库引擎 | 版本 | 全量迁移 / 耗时 | 幂等初始化耗时 | 表总数 / `bubu_*` | 旧权限与历史框架表残留 | 离线全量回归 (`pytest -q`, Eager 模式) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **PostgreSQL 15**（推荐） | `15.20` | 110 项（冷启 `13.15s` 基线 + `5308e5a` 复验通过） | `0.98s`（幂等通过） | 95 张 / 11 张 | **0** | **419 / 419 通过**（`171.19s`，`5308e5a`） |
| **MySQL 8.0** | `8.0.46` | 110 项（冷启 `19.42s` 基线 + `5308e5a` 复验通过） | `0.93s`（幂等通过） | 95 张 / 11 张 | **0** | **419 / 419 通过**（`101.81s`，`5308e5a`）\* |

> \* **说明**：`5308e5a` 已正式合入 `incidents.0018_escalation_execution_unknown_status` 迁移、MySQL 测试脚本兼容修正及 5 项新回归用例，在全新空库 PostgreSQL 15.20 与 MySQL 8.0.46 上分别通过 110 项迁移、二次幂等初始化及全量 **`419 / 419`** 回归。

### 2.2 预备环境脚本闭环与关闭外网 IP 查询登录（QA-06 收窄口径）
- **测试条件**：关闭外网 IP 归属查询（`BUBUSENTRY_IP_ANALYSIS_URL=""`，未做宿主机防火墙级断网审计），经 Nginx 反向代理携带自定义域名 `Host: alerts.bubusentry.test:18880` 完成图形验证码登录，并通过脚本走完「新建空间 → 接入源 → 通知通道 → 路由规则 → 公开状态页 → 推送 2 条同服务告警 → 归并建单 → SSE 推送 → 通知外发 → 认领 → 解决 → 复盘 → 状态页通告 → 匿名访问公开状态页与 RSS」。
- **实测结果**：
  - **关闭外网 IP 查询后的登录样本耗时**：**`189.0 ms`**；
  - **预备环境内脚本闭环总耗时**：**约 `20.1s`**（空库迁移 `13.15s` + 幂等初始化 `0.98s` + 服务就绪估算段 `~4s` + 配置与首条全链路闭环 `2.00s`）；
  - **域名与脱敏核验**：2 条告警精准归并为 1 张故障单（`0.362s` 发出 1 条通知）；Nginx 反代下捕获 `connected / heartbeat / alert.created / incident.created` 四类 SSE 事件；接入地址、通知外链与 RSS 均解析为自定义域名，**零 `localhost` / `127.0.0.1` 硬编码**；公开状态页匿名访问零内部单号与内网主机泄露。

---

## 三、阶段 2 · 核心可靠性、故障注入与真实异步调度实测（零 Eager）

> 本节全部数据采集自独立隔离的 PostgreSQL 15.20 + Redis 7 + 独立 Uvicorn + 独立 Celery Worker（4 threads）+ 独立 Celery Beat（`CELERY_TASK_ALWAYS_EAGER=False`）+ 只追加脱敏 HTTP 接收端。

### 3.1 核心可靠性场景总览

| 编号 | 实测场景 | 基线 | 核心注入 / 压测条件 | 关键实测指标（按口径拆分） | 丢单数 | 重复 / 误升级 / 卡死 | 结果 |
| :---: | :--- | :---: | :--- | :--- | :---: | :---: | :---: |
| **S2.1** | **三源万级告警风暴压测**（`Alertmanager + Aliyun CMS + Zabbix`） | `5308e5a` | **100 并发**混发 **6,700 次请求 / 20,000 条异构告警**（Alertmanager 700 批×20=14,000 + 阿里云 CMS 3,000 + Zabbix 3,000；200 指纹×100 次，跨 10 服务统一按 `service` 跨源归并；`group_wait=0`，`group_interval=600`） | HTTP 接入 `4.98s`：**`1,345.4 QPS / 4,016.1 EPS`**（`6,700/6,700` 全 `202`，`P50 69.7ms` / **`P95 126.8ms`** / `P99 163.1ms`）；**首条故障通知 `0.889s` 到达，全部 10/10 跨源故障通知 `3.583s` 送达**；全量 20,000 条后台精确去重排空 **`130.22s`**（持续消费 **`9,215 alerts/min`** / `153.6 EPS`）；200/200 指纹计数严格 `100`、10/10 故障单均聚合三厂商告警、严格 10 条 `incident.triggered`（**降噪比 `99.95%`**，0 抢跑摘要、0 报错） | **0** | **0 重复 / 0 漏报** | **通过** |
| **S2.2** | **Redis 突然断联与恢复**（QA-02） | `6b34236` | 运行中强停 Redis 容器 → 断联期接入 10 条独立服务告警 → 重启 Redis 等待真实 Beat 自主恢复 | 断联期 `/healthz` 返回 `HTTP 503 degraded`；10/10 落盘 PG `PENDING`（`202`）；Redis 健康恢复 `0.67s`；**重启至 10 条 `RawEvent` 排空 `61.54s`**；**重启至接收端末条通知到达 `61.17s`**；10 单 10 回调 1:1 匹配 | **0** | **0 重复** | **通过** |
| **S2.3** | **Celery Worker 中途 `kill -9`**（QA-02） | `6b34236` | 出站投递进入 `SENDING (attempt=1)` 且接收端已落盘收包后，对 Worker PID 执行真实 `SIGKILL (137)` → 启动替代 Worker | 默认 60s 租约到期后由真实 Beat 回收并完成 `attempt=2`（DB `success`），恢复耗时 **`117.89s`**；**永久卡死 `SENDING/PROCESSING` = `0`**；**至少一次（At-Least-Once）投递**：外部 HTTP 实收 `2` 次，两次携带完全一致的 `X-BubuSentry-Delivery` 投递键，**具备下游幂等去重条件** | **0** | **0 卡死**（至少一次语义，具幂等键） | **通过** |
| **S2.4** | **外部已受理但响应超时** | `6b34236` | 接收端先持久化收包再延迟 12s 触发真实读超时（通知渠道与出站连接器双测） | 通知与出站均落为 **`UNKNOWN`（结果未知待核对）**；无自动盲重发；未显式 `force` 的手动重发被 `HTTP 400` 拦截；人工核对闭环为 `SUCCESS` 后外部实收严格为 **1 次** | **0** | **0 重复** | **通过** |
| **S2.5** | **值班交接边界触发故障** | `6b34236` | 交接 `23:59:59 → 00:00:00` + 临时替班 + 节假日例外 + 夜间免打扰（P0 穿透 / P2 静默）+ 实时墙钟跨班次注入 | 5 组定点边界模拟 + 2 组实时墙钟跨交接点告警（交班前派 A，交班后派 B），样本命中 **`7 / 7`**（注：受控 HTTP 接收端验证，非真实 IM 终端） | **0** | **0 错派** | **通过** |
| **S2.6** | **在途认领/解决与升级并发竞态**（QA-01） | `6b34236` | L2 任务已被 Worker 领取落盘 `RUNNING`（持租约、未外发）时经真实 REST API 提交认领与解决；另含 2 组迟到对照与 1 组真实 Beat 正例 | 2 组真在途竞态严格满足 `t_claimed < t_human_commit < t_recheck`，原版复核均返回 `incident_handled`、`exec=skipped`、外部 L2 实收 **`0`**；2 组迟到对照返回 `already_handled`（L2=`0`）；1 组未处置正例由真实 Beat 自主完成 L2（`succeeded`，L2=`1`） | **0** | **0 误升级** | **通过** |
| **S2.7** | **首发 500 → 重试保真与防重复重派**（QA-04） | `3d2db14` | 正常 HTTP 接入触发首发 500 → 分别执行异步重试、人工 API 重试、人工核对 `delivered` → **强制静置 42s 跨过 ≥1 个 30s Beat 周期** | 3 路径均即时将 `IncidentEscalationExecution` 从 `failed` 同步为 `succeeded`；跨 42s Beat 周期后实收严格为 **`2/2`（500+200）、`2/2`（500+200）、`1/1`（500）**，**0 额外 Beat 重派**；异步（`557==557`B）与人工（`562==562`B）重试报文与首发 JSON 逐字段 100% 一致 | **0** | **0 额外重派** | **通过** |
| **S2.8** | **真实 Celery Beat 自主派发闭环**（QA-03） | `6b34236` | 在 PG15 预置 6 类滞留/到期样本，全程零手动 `send_task`，等待真实 Beat 自然周期自主派发 | `25.48s` 内真实 Beat 自主完成全部 **6 条恢复/巡检链**（滞留 `RawEvent`、到期升级、待发出站、待发状态页订阅、待执行工作流、失联心跳），DB 终态与 5 路 HTTP 200 1:1 对账且与 `beat.log`/`worker.log` 6/6 互证 | **0** | **0 遗漏** | **通过** |
| **S2.9** | **跨空间 `UNKNOWN` 非阻塞、在途重试租约互斥与摘要 `504` 审计** | `5308e5a` | ① 空间 A 预置 105 条更早 `UNKNOWN` + 空间 B 真实接入首发 `500`（零 `send_task` 等真实 Beat）；② 直派 `step_order=0` 与升级 `step_order=1` 人工重试 4s 在途期叠加实时 Worker 恢复扫描与并发重复点击 `/retry/`，完成后静置 36s 跨真实 Beat 周期；③ 真实 Worker 执行归并摘要单渠道 `504` 及 `200/504/500` 混合发送 | ① 空间 B 由真实 Beat 于 **`25.556s`** 自动恢复（`[500, 200]`、`retried=1`），空间 A 105/105 `UNKNOWN` **0 次盲重发**；② 两路径在途均持 `RUNNING + lease_token`、Worker 扫描 `retried=0`、并发重复点击 `HTTP 400`，跨 36s Beat 静置后实收严格 **`[500, 200]`**；③ 单 `504` 记 `sent=0/unknown=1` 且时间线如实标注「投递结果未知」，混合渠道 `sent=1/unknown=1/failed=1` 完全一致 | **0** | **0 阻塞 / 0 重复 / 0 虚报** | **通过** |

> **S2.8 周期任务覆盖分层说明（QA-03）**：除上述 6 项经真实 Beat 自然周期自主闭环外，另有 5 项维护任务（`auto_resolve_stale_alerts`、`wake_expired_snoozed_incidents`、`sync_expired_silences`、`sync_expired_inhibits`、`clear_expired_flapping`）通过真实 Worker 实测状态落库；其余 8 项低频/外部依赖任务（历史清理、治理周报、复盘行动项提醒、外部身份/CMDB 定时同步、AI 异步诊断、分组摘要）归类为注册与安全分支冒烟，不与 Beat 端到端闭环混计。

### 3.2 关键故障恢复时间线实录

#### 场景 S2.2 · Redis 断联与 Beat Outbox 自动恢复时间线
```text
T+0.00s   强停 Redis 容器 -> GET /healthz 返回 HTTP 503 degraded (database.ok=true, redis.ok=false)
断联期     连续推送 10 条独立服务告警 -> 全部原子落盘 PostgreSQL raw_events (PENDING)，10/10 返回 HTTP 202
重启起点   重新启动 Redis 容器
+0.67s    /healthz 恢复 status=ok (redis.ok=true)
+61.17s   真实 Celery Beat (recover_stalled_raw_events) 捞起全部 10 条 PENDING，接收端收到第 10 条预期通知
+61.54s   全量 10 条 RawEvent 在轮询视角确认 done -> 10 张故障单、10 条独立通知回调，0 丢失、0 重复
```

#### 场景 S2.3 · Celery Worker 进程 `kill -9` 与租约自动回收时间线
```text
T+0.00s   触发 OutboundDelivery (event_id=evt_dd29d745ae3c4413)，Worker 领取置为 SENDING (attempt=1，默认租约 60s)
          且确认接收端 seq=71 已落盘收包（模拟在途已达但未回写）
T+0.18s   对 Worker PID 执行真实 SIGKILL (137)，进程立即终止，DB 记录停留在 SENDING (attempt=1)
T+1.19s   启动替代 Worker 进程（无任何人工 SQL 干预）
T+60s+    默认 60s 租约自然过期
+117.89s  真实 Celery Beat 巡检回收过期租约并重派，替代 Worker 完成第 2 次投递 (seq=72，attempt=2，status=success)
          永久卡死 SENDING = 0；两次请求携带相同 X-BubuSentry-Delivery 键，具备下游幂等去重条件
```

---

## 四、阶段 3 · 真实浏览器 E2E 与两层权限实测（QA-07 / QA-08 收窄口径）

- **验证方式**：使用真实无头 Google Chrome（CDP）加载生产构建与本地 Vite 前端，覆盖全站路由巡检、核心交互及多角色会话隔离验证；后端 API 覆盖两层权限矩阵实测。

| 验证维度 | 实测已断言范围 | 实测结论 |
| :--- | :--- | :--- |
| **全站 33 路由与响应台交互** | 27 个业务页面 + 6 大原生系统管理页（`/#/user`、`/#/dept`、`/#/role`、`/#/config`、`/#/loginLog`、`/#/operationLog`）巡检；告警台/故障台行点击滑出 `<FocusDetailDrawer />`、键盘 `↓`/`↑` 连续切单（`1/25 → 2/25 → 1/25`）、SSE 长连接；用户表双击打开 `UserFormDialog`、角色页打开 `RoleMembersDrawer`；整页刷新未掉线或弹回登录页 | **通过**（**0 个 404、0 处 FastCrud 残留、0 条 Console 报错、0 条未捕获 JS 异常、0 次 HTTP 5xx**）\* |
| **前端多角色路由拦截** | 平台超管可见全部系统管理页；非超管空间 `ADMIN` 侧栏隐藏全部系统管理项且直达 `/#/user`、`/#/config`、`/#/role` 3 路均被拦截；空间 `VIEWER` 侧栏隐藏系统管理且直达 `/#/user` 被拦截 | **通过** |
| **关键配置与防错门控** | 路由 Dry-Run 预览与历史回放；状态页草稿发布门控（空正文 `400`）+ 并发冲突（`409`）+ 撤回/删除重算；复盘批量建行动项跨空间团队拦截（`400`）；心跳 Token 轮换；敏感 `SystemConfig` `enc::` 加密、空值/`****` 保活、`clear_value=True` 清空与 `OperationLog` 零明文泄露 | **通过** |
| **两层权限与身份服务** | **4 种人工角色（`OWNER/ADMIN/MEMBER/VIEWER`）各测 7 个平台级管理接口**全部拒绝；**Workspace API Key 实测 2 个平台级接口（`/api/system/user/`、`/api/v1/identity/providers/`）**全部拒绝；`ADMIN` 不可改/授 `OWNER`（`403`）；`MEMBER` 禁建标签规则（`403`）、`ADMIN` 可建（`201`）；`update_user_info` 实测 `is_superuser/is_staff` 未被提权；`VIEWER` 经 REST 与 MCP 写告警均未产生状态副作用；SSO 服务层 `resolve_or_provision_sso_user` 实测 JIT 拦截/建档/二次匹配回填/停用拦截 | **通过** |

> \* **QA-07 诚实边界说明**：上述浏览器自动化断言覆盖了 33 路由渲染与零报错、`↑/↓` 切单、双击表单/抽屉与双角色直达拦截；`Esc` 关闭、深浅主题交互点击、英文界面切换、刷新中间帧零闪烁及浏览器内首次登录强制改密提交表单尚未纳入独立硬断言，故不作超边界宣称。

---

## 五、阶段 4 · 样本库备份还原与无可选依赖降级（QA-06 收窄口径）

### 5.1 PostgreSQL 样本库备份 → 空库还原演练
- **复现方法**：对运行中的 PostgreSQL 15 实例执行 `pg_dump -U bubusentry -Fc bubusentry`，新建空库执行 `pg_restore --no-owner --no-privileges`，随后比对 6 类核心表行数并校验 1 项加密通知渠道凭证可解密。
- **实测结果**：
  - **样本备份体积 / 耗时**：`671,488 bytes`（`655.8 KB`） / **`0.241s`**；
  - **样本库 `pg_restore` 还原耗时**：**`0.663s`**（仅计数据库还原步骤，不含应用服务启动、流量切换与还原后首条告警闭环）；
  - **还原一致性**：告警（75）、故障（31）、路由规则（6）、排班表（6）、升级策略（6）、通知渠道（7）行数 100% 一致，加密凭证主密钥解验通过。

### 5.2 无可选依赖纯净运行与 AI 异常降级
- **测试条件**：在 **0 个 AI 模型、0 个 CMDB 同步源、0 张拓扑图** 配置下验证核心链路，并挂载不可达模型端点验证降级行为。
- **实测结果**：
  - `/api/v1/aiops/runs/readiness/` 返回 `no_provider`，纯净核心告警闭环耗时 **`0.446s`**；
  - 未配置模型触发研判返回 `HTTP 400 (ai_configured=false)`，不可达模型触发研判平稳落入 `failed` 且显式标记 **`core_chain_affected=false`**，主响应链路零阻塞。

---

## 六、已知边界与诚实声明

为帮助企业客户准确评估生产预期，以下边界一并公开声明：
1. **单机容量基线与部署调优边界**：S2.1 的 **`4,016.1 EPS`** 接入峰值（`P95 126.8ms`）、**`3.583s`** 全量首波通知到达与 **`9,215 alerts/min`** 持续全链路排空速率采集自单机容器隔离规格（`PG15 4C/4G`、`Redis 7 2C/1G`、`Gunicorn 4w×8t` + `4` 进程 Celery Worker，共 16 并发）；生产集群横向扩容 Worker 副本与数据库 IOPS 可线性提升吞吐。另实测确认：**Django 4.2 ASGI（`Uvicorn`）直连 PostgreSQL 时应保持 `DB_CONN_MAX_AGE=0`**（避免协程上下文长连接打满连接池）；高并发入站场景建议使用内置 **`Gunicorn WSGI`（有界线程数 + `DB_CONN_MAX_AGE=60`）** 或在 PostgreSQL 前端部署 **`PgBouncer`** 连接池。
2. **Redis 断联期接入延迟**：当 Redis 不可用时，告警入站接口坚持先事务落盘 PostgreSQL 保证 0 丢单，但入队阶段会经历 Broker 重连超时后再返回 `202 Accepted`；建议上游监控源保留 `≥ 10s` Webhook 超时并配置合理 `rate_limit_rpm`。
3. **At-Least-Once 投递语义**：当 Worker 在外部接收端已落盘但尚未写回本地数据库前遭遇 `SIGKILL`/断电时，租约回收会执行标准至少一次重投，并携带相同 `X-BubuSentry-Delivery` 投递键供下游接收端实现幂等去重；若仅响应超时而进程未崩溃，则由 `UNKNOWN` 状态机阻止自动盲目重发。
4. **外部第三方平台限制**：本报告中的通知送达、重试保真与超时防重验证均基于本地受控 HTTP 接收端排除公网干扰；真实企业微信、飞书、钉钉、短信/语音网关及公有云大模型自身的限流、网络抖动或审核策略不在平台单侧承诺范围内。

---

## 七、复现方法与内部证据留存

- **离线双库全量回归复现命令**：
  - PostgreSQL 15：`TEST_DB_ENGINE=postgresql TEST_DB_HOST=127.0.0.1 TEST_DB_PORT=5432 TEST_DB_NAME=<db> TEST_DB_USER=<user> TEST_DB_PASSWORD=<pwd> pytest tests/ -q`
  - MySQL 8.0：`TEST_DB_ENGINE=mysql TEST_DB_HOST=127.0.0.1 TEST_DB_PORT=3306 TEST_DB_NAME=<db> TEST_DB_USER=<user> TEST_DB_PASSWORD=<pwd> pytest tests/ -q`
- **真实异步故障注入与复验参数**：使用全新隔离 PostgreSQL 15 + Redis 7 + 独立 Uvicorn（2 workers）+ 独立 Celery Worker（`-P threads --concurrency=4 -Q bubusentry.ingest,bubusentry.default`，`CELERY_TASK_ALWAYS_EAGER=False`）+ 独立 Celery Beat + 只追加受控 HTTP 接收端，按第三节参数逐项注入并基于接收端 JSONL 与数据库终态对账。
- **原始证据留存**：各轮完整脱敏 JSON 证据、接收端 JSONL、Beat/Worker 日志与自动化脚本已归档于团队内部 QA 隔离留存目录（未纳入对外发布包，不含生产凭证）。
