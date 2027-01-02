<p align="center">
  <img src="web/src/assets/brand/logo-mark-circle.png" alt="BubuSentry Logo" width="96" />
</p>

<h1 align="center">BubuSentry · 布布哨兵</h1>

<p align="center">
  <strong>AI-Native 可私有化部署的多源告警治理、可控 SRE Agent 与 On-Call 故障响应平台</strong>
</p>

<p align="center">
  <a href="./README.md">English</a> · <strong>简体中文</strong>
</p>

<p align="center">
  <a href="https://bubusentry.com/?lang=zh">官方网站</a> ·
  <a href="https://bubusentry.com/docs/quickstart?lang=zh">操作文档</a> ·
  <a href="https://bubusentry.com/?lang=zh#demo-slot">在线体验 Demo</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/AI-SRE%20Agent%20%2B%20MCP%20Server-FF6B35?logo=openai&logoColor=white" alt="AI SRE Agent + MCP" />
  <img src="https://img.shields.io/badge/LLM-OpenAI%20%7C%20Claude%20%7C%20DeepSeek%20%7C%20Ollama-00B4D8" alt="Multi-LLM" />
  <img src="https://img.shields.io/badge/IM-企微%20%7C%20飞书%20%7C%20钉钉%20%7C%20Slack%20%7C%20短信语音-07C160" alt="Omnichannel IM" />
  <img src="https://img.shields.io/badge/Database-PostgreSQL%2015%20%7C%20MySQL%208%20%7C%20SQLite-336791" alt="PostgreSQL 15 / MySQL 8 / SQLite" />
  <img src="https://img.shields.io/badge/Stack-Django%204.2%20%2B%20Vue%203%20%2B%20Celery-092E20" alt="Django 4.2 + Vue 3 + Celery" />
</p>

**BubuSentry（布布哨兵）** 是一款可私有化部署、面向中大型研发与 SRE 团队的 **AI-Native 多源告警治理与 On-Call 故障响应平台**。从 Prometheus、Zabbix、公有云等海量告警风暴收敛出发，打通**降噪与可解释路由 → On-Call 值班强叫醒与国产 IM 作战室 → 可控 SRE Agent 证据研判与双向 MCP → 对外状态页通报 → 复盘督办与 SLA 治理**全闭环。

> [!TIP]
> **免部署在线体验：** 前往官网 [在线体验环境](https://bubusentry.com/?lang=zh#demo-slot) 一键复制当前体验账号密码并打开 `demo.bubusentry.com`（公开沙箱定时自动重置，请勿填入真实密钥或生产凭证）。

<p align="center">
  <img src="docs/images/zh/01-ai-triage.png" alt="BubuSentry AI SRE Agent 三段式证据研判与引用核验" width="100%" />
</p>

---

## ✨ 为什么选择 BubuSentry

- **🤖 可控 AI SRE Agent + 双向 MCP 生态**
  不止把告警扔给大模型聊天：支持多步只读 Tool Calling（直连外部 Prometheus / Loki / K8s / CMDB MCP）、**三段式证据报告 + 服务端防幻觉引用核验**、出站隐私脱敏与本地 Ollama / DeepSeek 私有化部署；同时自身暴露标准 **BubuSentry MCP Server**，供 Cursor / Claude Code / Antigravity 直接查故障、查值班、写时间线与认领处置。
- **🔇 全链路智能降噪、只读仿真 & 配置健康体检**
  前置丢弃、指纹去重、单次/周期/Cron 维护静默、根因抑制、心跳死信监控、抖动保护与轻量依赖拓扑聚合；内置 **6 阶段无副作用全链路仿真器**、**6 项配置健康体检**、**7 阶段决策链路追踪**、路由 **What-If 历史回放** 与**噪音一键转规则预填**，上线前即可预判每条告警的最终归属与触达结果。
- **📲 On-Call 强叫醒 & 四端 IM 富交互作战室**
  7×24 / 加权排班、替班、服务日历与固定时间可达性模拟；原生支持 **企业微信（自建应用 / 长连接 AI 机器人）、飞书 WebSocket、钉钉 Stream 互动卡片、Slack Socket Mode（Block Kit & 作战室）** 以及 **短信与语音 DTMF 按键认领**，支持卡片内直接处置、自动拉群作战室与 `@机器人` ChatOps；独有 **四态投递回执证据（外部已受理 / 确认送达 / 失败 / 结果未知）+ 人工核对台**，拒绝把笼统 `2xx` 伪装为送达。
- **📢 对外状态页 & 复盘督办闭环**
  支持公开 / 密码 / 登录三态访问的对外状态页与 90 天可用率色条、AI 一键脱敏对外公告；故障结束一键生成结构化复盘与建议改进项，并按 L1–L3 督办链定时催办收口。
- **🧩 零硬编码配置权 & 六大插件体系（私有化友好）**
  所有业务规则均可在控制台 CRUD + 双击编辑 + Dry-Run 试跑；接入源、通知渠道、出站连接器、AI 模型、组织目录、CMDB 全部插件化自治，**无需改动核心代码与前端页面**即可对接企业内部系统；PostgreSQL 15 / MySQL 8 双库实测，**未接入 AI/CMDB/拓扑时核心告警与值班链路 100% 独立可用**。

---

## 🛡️ 生产可用性与故障恢复实测（BubuSentry V1.1 · `5308e5a`）

> 单机容器隔离实测（PostgreSQL 15.20 `4C/4G` · Redis 7 `2C/1G` · 独立多进程 API 与 Celery Worker / Beat，故障注入与风暴压测均 `CELERY_TASK_ALWAYS_EAGER=False`）。完整复现步骤、容量选型与边界说明见 [生产可用性与故障恢复实测报告](docs/production-reliability-report-v1.1.md)。

| 核心可靠性维度 | 实机验证结果 | 验证条件与边界 |
| :--- | :--- | :--- |
| **三源万级风暴降噪与秒级触达** | 接入 **`4,016 EPS`**（P95 `126.8 ms`），**`3.6s`** 全部首波通知送达，降噪率 **`99.95%`** | **100 并发**混发 **20,000 条** `Prometheus Alertmanager + 阿里云 CMS + Zabbix` 异构告警（6,700 请求全 `202`）；首条通知 **`0.89s`** 到达，200 指纹精确去重、10 服务三源跨源归并、严格 10 条通知（0 漏报 / 0 重复 / 0 抢跑摘要），全量排空 **`130.2s`**（持续消费 **`9,215 alerts/min`**） |
| **Redis 突然断联与自动恢复** | **断联期 `0` 丢单**，重启后 **`61.2s`** 末条通知送达 | 运行中强停 Redis，10/10 告警落盘 PG Outbox（`202`），重启后由真实 Beat 自动消费闭环（0 丢失、0 重复） |
| **Worker 中途 `kill -9` 强杀** | **`117.9s`** 自动租约回收接管，**`0` 条永久卡死** | 在途 `SENDING` 执行 `SIGKILL`，默认 60s 租约到期后 Beat 自动重派成功；至少一次投递携带相同 `X-BubuSentry-Delivery` 键，具备下游幂等去重条件 |
| **超时防轰炸 & 跨空间不阻塞** | **`UNKNOWN` 零盲重 / 零阻塞**；重试 **100% 一致、0 额外重派** | 读超时/504 精准标 `UNKNOWN`，单空间 105 条待核对零拖慢其他空间 Beat 恢复（`25.6s`）；直派与升级路径人工重试在途持租约防 Beat 与并发重复，跨 Beat 周期零二次重派 |
| **在途升级竞态 & Beat 自主调度** | 真在途认领/解决 **`0` 误升级**；**6 条** Beat 恢复链全闭环 | L2 已领取 `RUNNING` 未外发时人工处置即刻拦截（`skipped`）；滞留接入/升级/出站/状态页/工作流/心跳由真实 Beat 自然周期自主完成 |
| **私有化双库兼容 & 备份还原** | PG15 **`419/419`** · MySQL 8.0 **`419/419`**；样本还原 **`0.66s`** | 空库 110 项迁移与双库全量自动化回归（Eager 模式）；零 `localhost` 硬编码，关闭 IP 属地查询登录 `189 ms`；真实 Chrome 巡检 33 路由零 404/Console/5xx |

<sub>注：测试运行于 Linux ARM64 隔离容器（宿主机 16C/64G，DB/Redis 受容器资源硬限额隔离）；实际吞吐与恢复耗时随服务器 IOPS、Worker 并发度及租约巡检周期变化，外部 IM/短信/大模型限流不在平台单侧承诺范围内。</sub>

---

## 🤖 AI 能力：可核验、可审计的 SRE 副驾驶

1. **可控只读 SRE Agent Harness**：有界多步调查循环（步数 / 超时 / Token 预算 / 只读白名单），可视化展示 **Step-by-Step 工具调用轨迹**，原生挂载外部 **MCP Server（SSE / Streamable HTTP）** 与自定义只读 HTTP 工具。
2. **三段式证据报告 & 防幻觉护栏**：强制拆分「① 事实证据（可点击引用）」「② 根因推断与建议」「③ 缺失与未验证项」；服务端按空间批量校验模型引用的告警/故障/变更/复盘 ID，**编造或跨空间 ID 自动拦截标记（`verified=False`）**。
3. **5 层现场上下文 & 全生命周期 AI 辅助**：自动汇聚原始报文、同域并发与拓扑波及、关联发布变更、相似历史复盘与 Runbook 知识库（出站前正则脱敏），同时赋能 **标准故障标题建议、状态页一键脱敏润色、复盘草稿与改进项提炼**，并提供 14 天分模型 **引用核验率 / 采纳率 / Token 评测看板**。
4. **原生 BubuSentry MCP Server**：直接在 Cursor / Claude Code / Antigravity 中配置接入（复用空间级 Scoped AK 权限与审计）：

```json
{
  "mcpServers": {
    "bubusentry": {
      "url": "https://your-bubusentry-domain/api/v1/openplatform/mcp/",
      "headers": {
        "X-BubuSentry-Api-Key": "bs_live_your_scoped_workspace_key"
      }
    }
  }
}
```

```mermaid
flowchart LR
    CTX["5 层上下文 + 出站脱敏\n(报文 / 拓扑 / 变更 / 复盘 / Runbook)"] --> LLM["多模型路由 & 主备降级\n(OpenAI / Claude / DeepSeek / Ollama)"]
    LLM <--> TOOLS["可控只读 SRE Agent\n(外部 MCP Server + HTTP 工具)"]
    TOOLS --> GUARD["服务端防幻觉引用核验\n(跨空间隔离校验 + 降级暴露)"]
    GUARD --> OUT["三段式证据卡 / 标题 / 复盘 / 状态页润色\n& 14 天核验率/采纳率评测"]
    MCP["Cursor / Claude Code / Antigravity\n(BubuSentry MCP Server)"] <--> OUT
```

---

## 🔌 开箱即用的集成生态

| 生态维度 | 内置开箱支持 | 扩展方式 |
|---|---|---|
| **监控告警源** | Prometheus / Alertmanager、Zabbix 5/6/7、阿里云（CMS 1.0 / 2.0 / SLS / ARMS）、腾讯云监控、通用 Webhook、心跳死信 | `bubusentry.inbound_adapters` + 目录投放 |
| **通知与 IM 协同** | 企业微信（群机器人 / 自建应用 / 长连接 AI 机器人）、飞书（群机器人 / WebSocket 双向卡片）、钉钉（群机器人 / Stream 动作与双向卡片）、Slack（Socket Mode Block Kit 与作战室）、短信与语音 DTMF（阿里云 / 腾讯云 / HTTP）、SMTP、Outbound Webhook | `bubusentry.channel_plugins` |
| **大模型与 Agent** | OpenAI 兼容（GPT / DeepSeek / 通义千问 / vLLM / Ollama）、Anthropic Claude、自定义 HTTP Agent、外部 MCP Server | `bubusentry.ai_plugins` |
| **组织架构与身份** | 企业微信、飞书、钉钉通讯录同步，LDAP / AD，通用 HTTP 目录；支持账号/手机/邮箱密码、OAuth2 扫码 SSO、免密验证码登录 | `bubusentry.identity_plugins` |
| **CMDB 资产富化** | 蓝鲸 CMDB、NetBox、VeOps、通用 HTTP CMDB（Celery 定时离线缓存，不阻塞告警入库） | `bubusentry.cmdb_plugins` |
| **ITSM / CI/CD & 开放** | Generic Webhook（HMAC-SHA256）、Jira（建单 + 评论双向联动）、Jenkins、GitLab Pipeline；OpenAPI 3.0、Scoped AK、BubuSentry MCP Server | `bubusentry.outbound_plugins` |

---

## 🚀 5 分钟快速启动

### 方式一：Docker Compose 一键部署（推荐）

内置 `backend`（Uvicorn ASGI）、`celery-worker`、`celery-beat`、`im-gateway`（IM 长连接守护）、`redis` 与 `web`（Nginx API/SSE 反代），一键切换 PostgreSQL 15 或 MySQL 8.0：

```bash
cp .env.example .env
# 按需修改 DJANGO_SECRET_KEY、数据库密码、BUBUSENTRY_WEB_BASE_URL 与 BUBUSENTRY_INGEST_BASE_URL

# 使用 PostgreSQL 15 启动（推荐）
docker compose --profile postgres up -d --build

# 或使用 MySQL 8.0 启动
docker compose --profile mysql up -d --build

# 首次启动幂等初始化菜单、默认角色与可选管理员账号
docker compose exec backend python manage.py bootstrap_bubusentry
```

<details>
<summary><b>方式二：本地开发环境启动（Python 3.11+ / Node.js 18+ / Redis 7+）</b></summary>

```bash
# 1. 初始化后端依赖与数据库（DATABASE_URL 留空默认使用 SQLite 零配置体验）
cp .env.example .env
cd backend && pip install -r requirements.txt
python manage.py migrate
python manage.py bootstrap_bubusentry

# 2. 分终端启动后端服务
uvicorn application.asgi:application --host 0.0.0.0 --port 8000 --reload
celery -A application worker -l info
celery -A application beat -l info
python manage.py run_im_gateway   # 可选：企微/飞书/钉钉长连接网关

# 3. 启动前端控制台
cd ../web && npm install && npm run dev
```

</details>

**常用访问端点**：
- Web 控制台：`http://localhost:8080`
- Swagger OpenAPI：`http://localhost:8000/api/docs/` · Schema：`http://localhost:8000/api/schema/`
- BubuSentry MCP Server：`http://localhost:8000/api/v1/openplatform/mcp/`
- 健康检查 & 监控：`/healthz` · `/readiness/` · `/metrics`（Prometheus）

---

## 🖼️ 界面预览

### 1. 实时告警台 & 多维标签分组
<img src="docs/images/zh/02-alerts.png" alt="实时告警台与多维标签统计" width="100%" />

### 2. 故障响应中心：拓扑根因、近期变更与 AI 研判时间线
<img src="docs/images/zh/03-incidents.png" alt="故障响应中心与拓扑变更关联" width="100%" />

### 3. On-Call 值班排班日历与超时升级
<img src="docs/images/zh/04-oncall.png" alt="On-Call 值班排班日历" width="100%" />

### 4. 多源告警接入插件目录与在线调试
<img src="docs/images/zh/05-integrations.png" alt="多源告警接入插件目录与实例列表" width="100%" />

### 5. 路由规则 What-If 历史回放对比（改规则前先看真实影响）
<img src="docs/images/zh/07-routing-replay.png" alt="路由规则变更历史回放对比" width="100%" />

### 6. 响应自动化：显式有序动作编排与多入口冲突检测
<img src="docs/images/zh/08-workflow-editor.png" alt="响应自动化有序步骤编排与冲突提醒" width="100%" />

### 7. 对外服务状态页：活跃通告、计划维护与 90 天可用率
<img src="docs/images/zh/06-status-page.png" alt="对外服务状态页与90天可用率" width="100%" />

---

## 🏗️ 端到端架构与扩展体系

```mermaid
flowchart LR
    subgraph Inbound["1. 多源接入与心跳监控（插件化）"]
        A1["Prometheus / Zabbix / 阿里云 / 腾讯云 / Webhook / 心跳"]
    end

    subgraph Pipeline["2. 异步标准化与降噪流水线 (Celery + Redis)"]
        P1["鉴权限流 · RawEvent"] --> P2["JMESPath/正则映射"] --> P3["CMDB/HTTP 富化"] --> P4["丢弃 · 抖动 · 静默 · 抑制"] --> P5["指纹去重 · 拓扑归并"]
    end

    subgraph Core["3. 响应、AI 研判与治理"]
        C1["实时告警台 & 7 阶段决策追踪"]
        C2["故障中心 · War Room · 响应自动化"]
        C3["AI SRE Agent · 防幻觉核验 · 评测看板"]
        C4["On-Call 排班 · 状态页 · 复盘督办 · SLA"]
    end

    subgraph Outbound["4. 全渠道触达与开放生态（插件化）"]
        O1["企微 / 飞书 / 钉钉 / 短信语音 / SMTP / Webhook\n(四态回执证据 + 人工核对)"]
        O2["Jira / Jenkins / GitLab / OpenAPI 3.0 / MCP Server"]
    end

    Inbound --> P1
    P5 --> C1 & C2 & C3
    C2 <--> C3
    C2 <--> C4
    C2 & C4 --> O1
    C2 & C3 --> O2
```

### 六大插件扩展入口

通过 Python `entry_points` 或挂载本地目录即可扩展，**重启 Web / Worker（及长连接网关）进程后生效**，详见 [部署运维手册](docs/deployment.md) 与 [入站适配器开发指南](backend/plugins/inbound_adapters/README.md)：

| 插件链路 | 基类 | `entry_points` Group | 离线目录 / 环境变量 |
|---|---|---|---|
| **AI 模型 / Agent** | `apps.aiops.plugins.base.BaseAiPlugin` | `bubusentry.ai_plugins` | `backend/plugins/ai_plugins/` · `BUBUSENTRY_AI_PLUGINS_DIR` |
| **入站告警适配器** | `apps.integrations.adapters.base.BaseAlertAdapter` | `bubusentry.inbound_adapters` | `backend/plugins/inbound_adapters/` · `BUBUSENTRY_ADAPTER_PLUGINS_DIR` |
| **通知渠道插件** | `apps.notifications.plugins.base.BaseChannelPlugin` | `bubusentry.channel_plugins` | `BUBUSENTRY_CHANNEL_PLUGINS_DIR` |
| **出站生态连接器** | `apps.openplatform.plugins.base.BaseOutboundPlugin` | `bubusentry.outbound_plugins` | `BUBUSENTRY_OUTBOUND_PLUGINS_DIR` |
| **组织与身份源** | `apps.identity.plugins.base.BaseIdentityPlugin` | `bubusentry.identity_plugins` | `backend/plugins/identity_plugins/` · `BUBUSENTRY_IDENTITY_PLUGINS_DIR` |
| **CMDB 资产同步** | `apps.enrichments.cmdb_plugins.base.BaseCmdbPlugin` | `bubusentry.cmdb_plugins` | `backend/plugins/cmdb_plugins/` · `BUBUSENTRY_CMDB_PLUGINS_DIR` |

<details>
<summary><b>展开查看：项目目录结构、核心环境变量与自动化测试命令</b></summary>

#### 项目结构

```text
bubusentry/
├── backend/
│   ├── application/          # Django 配置 (base/dev/prod/test)、Celery、ASGI、动态 URL
│   ├── core/                 # 控制面（用户/角色/部门/菜单/系统配置/审计日志，bubu_* 前缀）
│   ├── apps/
│   │   ├── aiops/            # AI 模型路由、可控只读 SRE Agent、MCP 客户端、引用核验与评测
│   │   ├── common/           # 公共底座（Fernet 加密脱敏、原子租约、HTTP 回执证据、插件加载器）
│   │   ├── workspace/        # 多协作空间、团队、RBAC 部门/角色自动授权
│   │   ├── integrations/     # 多源接入、插件注册表、JMESPath 映射、Dry-Run 调试
│   │   ├── enrichments/      # 标签管理、HTTP 富化、CMDB 资产同步插件与离线缓存
│   │   ├── alerts/           # 实时告警台、SSE、丢弃/静默/抑制/心跳/抖动、7 阶段决策追踪
│   │   ├── pipeline/         # 异步流水线、分布式指纹锁、限流、历史清理与重试
│   │   ├── incidents/        # 路由归并与 What-If 回放、拓扑策略、作战室、变更与复盘督办
│   │   ├── oncall/           # 排班替班、服务日历、升级策略与固定时间可达性模拟
│   │   ├── notifications/    # 11 类通知插件、权威外部身份、长连接网关、四态核对台
│   │   ├── workflows/        # 事件 → 条件 → 有序步骤响应自动化与冲突检测
│   │   ├── statuspage/       # 对外状态页、90 天可用率、AI 脱敏通报与订阅投递
│   │   ├── identity/         # 组织同步插件、多方式登录与 SSO 回调
│   │   ├── analytics/        # KPI 看板、SLA 达标度量与周期治理报告
│   │   └── openplatform/     # Scoped AK、出站连接器、四态核对与 BubuSentry MCP Server
│   └── plugins/              # 离线插件目录（ai / inbound / identity / cmdb）
├── web/src/                  # Vue 3 + TypeScript + Element Plus + ECharts 控制台
├── tests/                    # 420+ 后端 Pytest 回归用例 + 21 组前端行为守卫 + 17 项架构门禁
├── scripts/                  # Webhook 入站压测脚本
├── deploy/grafana/           # 平台自监控 Grafana Dashboard JSON
└── docs/                     # 架构蓝图、部署手册、生产可靠性实测报告与演进路线图
```

#### 核心环境变量（完整见 `.env.example`）

| 变量名 | 说明 | 默认值 |
|---|---|---|
| `DJANGO_ENV` / `DJANGO_SECRET_KEY` | 运行模式（`dev`/`prod`/`test`）与签名密钥 | `dev` |
| `DATABASE_URL` | `postgres://...` 或 `mysql://...`（留空回退 SQLite） | 空 |
| `REDIS_URL` / `CELERY_BROKER_URL` | Redis 缓存、SSE、限流、锁与 Celery Broker | `redis://127.0.0.1:6379/0` |
| `BUBUSENTRY_WEB_BASE_URL` / `BUBUSENTRY_INGEST_BASE_URL` | 对外 HTTPS 控制台与告警接入基地址（零硬编码） | 动态解析 |
| `BUBUSENTRY_SECRET_ENCRYPTION_KEY` | AI / IM / Webhook / CMDB / Identity 凭证 Fernet 加密密钥 | 派生自 `SECRET_KEY` |
| `BUBUSENTRY_METRICS_TOKEN` | 可选：保护 `/metrics` 的 Bearer Token | 空 |

#### 自动化回归与压测

```bash
pytest -q                                 # 后端全量回归（420+ 项，支持 SQLite / PG15 / MySQL 8.0）
node tests/test_frontend_r4_behavior.mjs  # 前端行为、i18n、响应式与插件契约守卫（21 组）
cd web && npm run build                   # 前端生产构建校验
python scripts/loadtest_ingest.py --help  # Webhook 高并发入站压测
```

</details>

---

## 📚 文档与许可

- **文档**：[核心设计规范](AGENTS.md) · [生产可用性与故障恢复实测报告](docs/production-reliability-report-v1.1.md) · [部署运维手册](docs/deployment.md) · [架构设计蓝图](docs/architecture_blueprint.md) · [迭代路线图](docs/sprint_roadmap.md) · [入站插件开发指南](backend/plugins/inbound_adapters/README.md)
- **许可协议**：详见 [LICENSE](LICENSE)。
