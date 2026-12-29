# BubuSentry 企业级私有化部署与运维手册

本手册面向企业运维与交付工程师，涵盖 **PostgreSQL 15 / MySQL 8.0 双数据库生产部署**、**容器编排与服务配置**、**Nginx SSE 调优**、**6 类插件外挂加载与重启生效规范**、**自监控 `/healthz` 与 `/metrics`** 以及 **高并发写入压测**。

---

## 1. 生产架构拓扑

```text
                ┌─────────────────────────────────────────────┐
  Browser/IM ─► │  Nginx (web:8080)                           │
  Webhook    ─► │  • Vue 3 静态资源                            │
  Prometheus ─► │  • /api/v1/alerts/stream/ (SSE 无缓冲长连接)  │
                │  • /api/v1/{aiops,identity,cmdb}/ (180s超时) │
                └────────────────────┬────────────────────────┘
                                     ▼
                ┌─────────────────────────────────────────────┐
                │  Backend API (Uvicorn ASGI · 4 workers)     │
                │  • /api/v1/* · /healthz · /metrics          │
                └──────┬─────────────────────────────┬────────┘
                       │                             │
         ┌─────────────▼──────────────┐  ┌──────────▼──────────────────┐
         │ PostgreSQL 15 或 MySQL 8.0 │  │ Redis 7 (Broker/Lock/SSE)   │
         └─────────────▲──────────────┘  └──────▲──────────────▲───────┘
                       │                        │              │
       ┌───────────────┴──────────────┬─────────┴──────┬───────┴────────┐
       │                              │                │                │
 ┌─────┴──────────┐          ┌────────┴───────┐  ┌─────┴───────┐  ┌────┴────────┐
 │ celery-worker  │          │  celery-beat   │  │ im-gateway  │  │ 6 类插件卷  │
 │ 告警/通知/AI/  │          │ 定时同步/升级/ │  │ 企微智能    │  │ ./backend/  │
 │ CMDB/组织同步  │          │ 清理/静默解封  │  │ 机器人长连  │  │ plugins/    │
 └────────────────┘          └────────────────┘  └─────────────┘  └─────────────┘
```

---

## 2. 环境变量准备（零硬编码域名与凭证）

复制模板并填写真实生产配置：

```bash
cp .env.example .env
```

必须重点核对以下参数（严格遵守 `AGENTS.md` 第 6、8 条规范）：

| 环境变量 | 说明 | 生产示例 |
| :--- | :--- | :--- |
| `DJANGO_ENV` / `DEBUG` | 生产环境必须关闭 DEBUG | `prod` / `False` |
| `DJANGO_SECRET_KEY` | Django 签名密钥（建议 ≥ 64 位随机串） | `openssl rand -hex 32` |
| `BUBUSENTRY_SECRET_ENCRYPTION_KEY` | 独立 Fernet 加密主密钥（落库加密所有 Webhook/IM/AI/CMDB/身份源凭证） | `openssl rand -hex 32` |
| `ALLOWED_HOSTS` | 允许访问的域名列表 | `alerts.corp.com,127.0.0.1` |
| `BUBUSENTRY_WEB_BASE_URL` | 对外 Web 控制台基地址（通知卡片链接、复盘跳转、SSO 回调基地址） | `https://alerts.corp.com` |
| `BUBUSENTRY_INGEST_BASE_URL` | 对外 Webhook 接入基地址 | `https://alerts.corp.com` |
| `BUBUSENTRY_METRICS_TOKEN` | 可选：保护 `/metrics` 端点的 Bearer Token | 留空（内网直采）或随机 Token |
| `BUBUSENTRY_INIT_SUPERUSER` / `BUBUSENTRY_INIT_SUPERUSER_PASSWORD` | 首次启动自动创建的初始超管（幂等，已存在时不覆盖） | `admin` / 强密码 |

---

## 3. Docker Compose 一键启动（支持 PG 15 与 MySQL 8.0 双库）

### 方案 A：PostgreSQL 15（生产首选推荐）

确认 `.env` 中启用：
```ini
DATABASE_URL=postgres://bubusentry:<POSTGRES_PASSWORD>@postgres:5432/bubusentry
```

启动全套服务（自动执行 `migrate` + `bootstrap_bubusentry`）：
```bash
docker compose --profile postgres up -d --build
```

### 方案 B：MySQL 8.0

确认 `.env` 中启用：
```ini
DATABASE_URL=mysql://bubusentry:<MYSQL_PASSWORD>@mysql:3306/bubusentry
```

启动全套服务：
```bash
docker compose --profile mysql up -d --build
```

### 核验服务健康状态

```bash
curl -s http://127.0.0.1:8080/healthz | python3 -m json.tool
```
预期返回 HTTP `200`：
```json
{
  "status": "ok",
  "service": "bubusentry",
  "database": { "ok": true, "vendor": "postgresql", "latency_ms": 1.2 },
  "redis": { "ok": true, "configured": true, "latency_ms": 0.6 }
}
```

---

## 4. 本地开发告别 SQLite：一键切换 PostgreSQL 15 / MySQL 8.0

本地开发如需切到真实 PostgreSQL 15 或 MySQL 8.0（不再使用 `db.sqlite3`）：

```bash
# 1. 启动数据库（以 PostgreSQL 15 为例）
docker compose --profile postgres up -d postgres redis

# 2. 在 .env 中设置
# DATABASE_URL=postgres://bubusentry:change_me_pg@127.0.0.1:5432/bubusentry
# REDIS_URL=redis://:change_me_redis@127.0.0.1:6379/0

# 3. 执行迁移与幂等初始化
python backend/manage.py migrate
python backend/manage.py bootstrap_bubusentry --superuser=admin --password=<强密码>
```

### 双库自动化回归测试命令

BubuSentry 测试配置（`backend/application/settings/test.py`）原生支持 SQLite / PostgreSQL 15 / MySQL 8.0 三引擎运行全套 `pytest`：

```bash
# 默认快速 SQLite 内存库
pytest tests -q

# 真实 PostgreSQL 15 全量回归
TEST_DB_ENGINE=postgresql TEST_DB_HOST=127.0.0.1 TEST_DB_PORT=5432 \
  TEST_DB_USER=bubusentry TEST_DB_PASSWORD=<pass> pytest tests -q

# 真实 MySQL 8.0 全量回归
TEST_DB_ENGINE=mysql TEST_DB_HOST=127.0.0.1 TEST_DB_PORT=3306 \
  TEST_DB_USER=root TEST_DB_PASSWORD=<root_pass> pytest tests -q
```

---

## 5. 6 类插件目录挂载与生效说明

容器部署默认将宿主机 `./backend/plugins` 挂载至所有后端容器的 `/app/plugins`（也可通过对应 `BUBUSENTRY_*_PLUGINS_DIR` 环境变量指定目录，或安装带 `entry_points` 的 Python Wheel 包），支持单 `.py` 文件与多文件目录包（含包内相对导入）。

> **生效与多进程一致性要求（无跨进程热更新）**
> 1. 插件在进程启动时扫描加载，**新增、修改或删除插件文件后不会跨进程自动热更新**，必须重启对应服务进程后生效。
> 2. **Web API（`backend`）与 Celery Worker（`celery-worker`）必须挂载同一份插件目录并安装相同的插件 Wheel 包**：对于告警接入源插件，Web API 执行入站验签与在线 Dry-Run，Celery Worker 执行异步拆包与字段映射，二者插件集合不一致将导致接收成功但异步消费失败。
> 3. 涉及通知长连接或定时同步的插件，需同时重启 `backend`、`celery-worker`、`celery-beat` 与 `im-gateway`。

| 插件目录 | 插件体系 | 控制台位置 |
| :--- | :--- | :--- |
| `backend/plugins/inbound_adapters/` | 告警接入适配器（`BUBUSENTRY_ADAPTER_PLUGINS_DIR`） | 集成中心 → 告警接入源 |
| `backend/plugins/channel_plugins/` | 通知渠道插件 | 集成中心 → 通知通道与模板 |
| `backend/plugins/cmdb_plugins/` | CMDB 资产同步插件（`BUBUSENTRY_CMDB_PLUGINS_DIR`） | 集成中心 → CMDB 资产同步 |
| `backend/plugins/outbound_plugins/` | 出站工单/自动化插件 | 集成中心 → 工单与自动化出站 |
| `backend/plugins/ai_plugins/` | AI 模型 / Agent 插件（`BUBUSENTRY_AI_PLUGINS_DIR`） | 集成中心 → AI 模型与 MCP 工具 |
| `backend/plugins/identity_plugins/` | 企业组织与身份源插件（`BUBUSENTRY_IDENTITY_PLUGINS_DIR`） | 系统管理 → 组织与身份源 |

---

## 6. 平台自监控（Prometheus + Grafana）

BubuSentry 原生暴露 `/metrics`（支持在 `.env` 配置 `BUBUSENTRY_METRICS_TOKEN` 进行 Bearer Token 鉴权）。

Prometheus 抓取示例（`prometheus.yml`）：
```yaml
scrape_configs:
  - job_name: bubusentry
    metrics_path: /metrics
    # 若配置了 BUBUSENTRY_METRICS_TOKEN，取消下行注释：
    # authorization:
    #   credentials: "<your-metrics-token>"
    static_configs:
      - targets: ["bubusentry-backend:8000"]
```

直接导入内置 Grafana 看板模板：`deploy/grafana/bubusentry-overview.json`。

---

## 7. Webhook 高并发写入压测

使用内置零依赖压测脚本验证接入网关与数据库吞吐（确保目标接入源的 `rate_limit_rpm` 已按压测目标调大或设为 `0` 关闭限流）：

```bash
python3 scripts/loadtest_ingest.py \
  --url https://alerts.corp.com/api/v1/ingest/<integration_key>/ \
  --token <plain_secret> \
  --total 500 \
  --concurrency 20
```

---

## 8. 备份与恢复

- **PostgreSQL 15**：
  ```bash
  docker exec bubusentry-postgres pg_dump -U bubusentry -Fc bubusentry > bubusentry_$(date +%F).dump
  # 恢复：
  cat bubusentry_2026-12-11.dump | docker exec -i bubusentry-postgres pg_restore -U bubusentry -d bubusentry --clean
  ```
- **MySQL 8.0**：
  ```bash
  docker exec bubusentry-mysql mysqldump -ububusentry -p"$MYSQL_PASSWORD" --single-transaction bubusentry > bubusentry_$(date +%F).sql
  ```
- **密钥注意**：务必同步安全备份 `.env` 中的 `BUBUSENTRY_SECRET_ENCRYPTION_KEY`（或 `DJANGO_SECRET_KEY`），否则恢复数据库后无法解密已存 Fernet 凭证。
