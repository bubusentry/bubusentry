<p align="center">
  <img src="web/src/assets/brand/logo-mark-circle.png" alt="BubuSentry Logo" width="96" />
</p>

<h1 align="center">BubuSentry</h1>

<p align="center">
  <strong>AI-Native Self-Hostable Alert Governance, Controlled SRE Agent & On-Call Incident Response Platform</strong>
</p>

<p align="center">
  <strong>English</strong> · <a href="./README_ZH.md">简体中文</a>
</p>

<p align="center">
  <a href="https://bubusentry.com/?lang=en">Website</a> ·
  <a href="https://bubusentry.com/docs/quickstart?lang=en">Documentation</a> ·
  <a href="https://bubusentry.com/?lang=en#demo-slot">Live Demo</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/AI-SRE%20Agent%20%2B%20MCP%20Server-FF6B35?logo=openai&logoColor=white" alt="AI SRE Agent + MCP" />
  <img src="https://img.shields.io/badge/LLM-OpenAI%20%7C%20Claude%20%7C%20DeepSeek%20%7C%20Ollama-00B4D8" alt="Multi-LLM" />
  <img src="https://img.shields.io/badge/IM-WeCom%20%7C%20Feishu%20%7C%20DingTalk%20%7C%20Slack%20%7C%20SMS%2FVoice-07C160" alt="Omnichannel IM" />
  <img src="https://img.shields.io/badge/Database-PostgreSQL%2015%20%7C%20MySQL%208%20%7C%20SQLite-336791" alt="PostgreSQL 15 / MySQL 8 / SQLite" />
  <img src="https://img.shields.io/badge/Stack-Django%204.2%20%2B%20Vue%203%20%2B%20Celery-092E20" alt="Django 4.2 + Vue 3 + Celery" />
</p>

**BubuSentry** is a self-hostable, **AI-Native alert governance and On-Call incident response platform** designed for mid-to-large engineering and SRE teams. Starting from multi-source alert storm convergence across Prometheus, Zabbix, and cloud monitors, it closes the full loop from **noise reduction & explainable routing → On-Call paging & IM War Rooms → controlled SRE Agent diagnosis & bi-directional MCP → public status pages → postmortems & SLA governance**.

> [!TIP]
> **Try BubuSentry Live (No Setup Needed):** Open the [Live Demo Sandbox](https://bubusentry.com/?lang=en#demo-slot) on our website to copy the current sandbox credentials and launch `demo.bubusentry.com` (public sandbox resets automatically on a schedule; please do not enter real secrets).

<p align="center">
  <img src="docs/images/en/01-ai-triage.png" alt="BubuSentry AI SRE Agent 3-Section Evidence Report and Citation Verification" width="100%" />
</p>

---

## ✨ Why BubuSentry

- **🤖 Controlled AI SRE Agent + Bi-Directional MCP**
  Far beyond a chatbot wrapper: runs bounded multi-step read-only Tool Calling (connecting external Prometheus / Loki / K8s / CMDB MCP servers), enforces **3-section evidence reports with server-side anti-hallucination citation checks**, scrubs secrets before LLM calls, and supports private local Ollama / DeepSeek models — while exposing a native **BubuSentry MCP Server** for Cursor, Claude Code, and Antigravity.
- **🔇 Full-Pipeline Noise Reduction, Simulator & Config Health**
  Pre-drop rules, fingerprint deduplication, one-off/recurring/Cron maintenance silences, root-cause inhibition, heartbeat dead-man's switches, flapping protection, and topology-aware correlation. Includes a **read-only 6-stage Pipeline Simulator**, **6-check Configuration Health diagnostics**, **7-stage alert decision trace**, **Routing What-If Replay**, and **one-click noise-to-rule prefill**.
- **📲 Reliable On-Call Paging & Four-Platform IM War Rooms**
  24×7/weighted rotations, overrides, service calendars, and fixed-time reachability simulation. Native bi-directional cards & War Room lifecycle across **WeCom (App / AI Bot WS), Feishu WS, DingTalk Stream, Slack Socket Mode**, plus **SMS & Voice DTMF ack** and ChatOps. Built-in **4-state delivery receipt evidence (`accepted` / `success` / `failed` / `unknown`) + manual verification workbench** — never mistaking a generic `2xx` for confirmed delivery.
- **📢 Public Status Pages & Postmortem Closure**
  Public, password-protected, or authenticated status pages with 90-day uptime bars and AI one-click customer-safe update polishing; one-click postmortem drafts with AI action-item extraction and L1–L3 escalation nudges.
- **🧩 Zero Hardcoded Rules & Six-Chain Plugin Architecture**
  Every business policy supports full CRUD, double-click editing, and Dry-Run validation. Inbound adapters, notification channels, outbound connectors, AI providers, directory sync, and CMDB sync are all pluggable **without modifying core code or frontend pages**. Dual-database ready (PostgreSQL 15 & MySQL 8), with **100% standalone core reliability even when AI, CMDB, or topology are disabled**.

---

## 🛡️ Production Reliability & Fault-Recovery Benchmarks (BubuSentry V1.1 · `5308e5a`)

> Verified in isolated single-node containers (PostgreSQL 15.20 `4C/4GB`, Redis 7 `2C/1GB`, independent multi-process API & Celery Workers/Beat, `CELERY_TASK_ALWAYS_EAGER=False` across all storm & fault-injection runs). See the [Full Production Reliability Report](docs/production-reliability-report-v1.1.md) for reproduction steps, capacity sizing, and scope boundaries.

| Reliability Dimension | Measured Result | Verified Scope & Boundaries |
| :--- | :--- | :--- |
| **20K 3-Source Alert Storm & Noise Reduction** | **`4,016 EPS`** ingest (P95 `126.8 ms`) · **`3.6s`** all initial alerts · **`99.95%`** noise reduction | **20,000** mixed `Prometheus Alertmanager + Aliyun CMS + Zabbix` alerts at **100 conc** (`6,700/6,700` HTTP `202`); 1st alert in **`0.89s`**, exact 200 deduped alerts → 10 cross-source incidents → strictly 10 notifications (`0` missed, `0` dupes, `0` preempted summaries); full 20K drain in **`130.2s`** (**`9,215 alerts/min`** sustained) |
| **Sudden Redis Outage & Recovery** | **`0` lost events** · **`61.2s`** to last recovered notification | Hard-stopped Redis mid-run; 10/10 events persisted to PG15 Outbox (`202`) and auto-drained by real Beat (`0` lost, `0` dupes) |
| **Worker Mid-Flight `kill -9`** | **`117.9s`** auto lease reclaim · **`0` stuck rows** | `SIGKILL` mid-`SENDING` (default 60s lease); Beat auto-reclaimed (`attempt 1→2`); At-Least-Once redelivery preserves identical `X-BubuSentry-Delivery` key for downstream idempotency |
| **Timeout Safety, Retry Lease & Isolation** | **`UNKNOWN` isolated (`0` starvation)** · **`0` extra Beat re-sends** | 105 older `UNKNOWN` rows in WS-A never block WS-B Beat recovery (`25.6s`); in-flight manual retry holds lease against Beat & duplicate clicks across direct/escalation paths (`[500, 200]` strictly); summary `504` audited honestly as `UNKNOWN` |
| **In-Flight Escalation Race & Real Beat** | **`0` false escalations** · **6** autonomous Beat recovery chains | Human ack/resolve while L2 is already `RUNNING` pre-send stops dispatch (`skipped`); 6 recovery/heartbeat chains autonomously driven by real Beat |
| **Dual-DB Parity & Sample Restore** | PG15 **`419/419`** · MySQL 8.0 **`419/419`** · **`0.66s`** sample `pg_restore` | Fresh 110 migrations & dual-DB automated `pytest` (eager mode); `189 ms` login without external IP lookup, custom non-`localhost` origin; real Chrome CDP sweep across 33 routes with `0` 404/Console/5xx |

<sub>Note: Executed in isolated Linux ARM64 containers (16C/64GB host with hard container quotas on DB/Redis); throughput and recovery timings depend on disk IOPS, worker concurrency, and lease/Beat intervals; third-party IM/SMS/LLM rate limits remain outside platform control.</sub>

---

## 🤖 AI Capabilities: Verifiable, Auditable SRE Co-Pilot

1. **Controlled Read-Only SRE Agent Harness**: Bounded multi-step investigation loop (`max_steps`, timeouts, token budgets, read-only allowlist) with a visual **Step-by-Step Tool Trace**, mounting external **MCP Servers (SSE / Streamable HTTP)** and custom read-only HTTP tools.
2. **3-Section Evidence Reports & Anti-Hallucination Guard**: Forces structured output (`Facts & Citations` → `Hypotheses & Recommendations` → `Unverified Gaps`). The server batch-verifies every cited alert, incident, change, or postmortem ID within the active workspace; **fabricated or cross-workspace IDs are automatically flagged (`verified=False`)**.
3. **5-Layer Context & Full-Lifecycle AI Co-Pilot**: Automatically gathers raw payloads, concurrent topology impact, correlated deployments/changes, similar historical postmortems, and team Runbooks (with outbound regex redaction) — powering **standardized incident titles, customer-safe status page polishing, postmortem drafts & action extraction**, plus a 14-day **citation accuracy / adoption / token evaluation dashboard**.
4. **Native BubuSentry MCP Server**: Connect directly from Cursor, Claude Code, or Antigravity using a workspace-scoped API Key (with RBAC scopes, rate limits, and audit logs):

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
    CTX["5-Layer Context + Redaction\n(Payload / Topology / Changes / Postmortems / Runbooks)"] --> LLM["Multi-LLM Router & Failover\n(OpenAI / Claude / DeepSeek / Ollama)"]
    LLM <--> TOOLS["Controlled Read-Only SRE Agent\n(External MCP Servers + HTTP Tools)"]
    TOOLS --> GUARD["Server-Side Citation Guard\n(Cross-Workspace Check & Gap Exposure)"]
    GUARD --> OUT["3-Section Evidence / Titles / Postmortems / Status Polish\n& 14-Day Accuracy/Adoption Evals"]
    MCP["Cursor / Claude Code / Antigravity\n(BubuSentry MCP Server)"] <--> OUT
```

---

## 🔌 Built-In Integrations Ecosystem

| Category | Built-In Support | Extension Hook |
|---|---|---|
| **Monitoring Sources** | Prometheus / Alertmanager, Zabbix 5/6/7, Alibaba Cloud (CMS 1.0 / 2.0 / SLS / ARMS), Tencent Cloud Monitor, Generic Webhook, Heartbeats | `bubusentry.inbound_adapters` + drop-in dir |
| **IM & Alerting Channels** | WeCom (Bot / App / AI Bot WS), Feishu (Bot / WS Cards), DingTalk (Bot / Stream ActionCard & Interactive Cards), Slack (Socket Mode Block Kit & War Rooms), SMS & Voice DTMF (Aliyun / Tencent / HTTP), SMTP, Outbound Webhook | `bubusentry.channel_plugins` |
| **LLMs & Agents** | OpenAI-compatible (GPT / DeepSeek / Qwen / vLLM / Ollama), Anthropic Claude, Custom HTTP Agent, External MCP Servers | `bubusentry.ai_plugins` |
| **Directory & Identity** | WeCom, Feishu, DingTalk directory sync, LDAP / AD, Generic HTTP directory; password, OAuth2 SSO, and phone OTP login | `bubusentry.identity_plugins` |
| **CMDB Enrichment** | BlueKing CMDB, NetBox, VeOps, Generic HTTP CMDB (scheduled offline Celery cache — never blocks alert ingest) | `bubusentry.cmdb_plugins` |
| **ITSM / CI/CD & OpenAPI** | Generic Webhook (HMAC-SHA256), Jira (bi-directional issue & comment sync), Jenkins, GitLab Pipeline; OpenAPI 3.0, Scoped AK, BubuSentry MCP Server | `bubusentry.outbound_plugins` |

---

## 🚀 5-Minute Quick Start

### Option 1: Docker Compose (Recommended)

Runs `backend` (Uvicorn ASGI), `celery-worker`, `celery-beat`, `im-gateway`, `redis`, and `web` (Nginx API/SSE reverse proxy), with one-flag switching between PostgreSQL 15 and MySQL 8.0:

```bash
cp .env.example .env
# Set DJANGO_SECRET_KEY, DB passwords, BUBUSENTRY_WEB_BASE_URL, and BUBUSENTRY_INGEST_BASE_URL

# Start with PostgreSQL 15 (Recommended)
docker compose --profile postgres up -d --build

# Or start with MySQL 8.0
docker compose --profile mysql up -d --build

# First-time idempotent bootstrap (menus, default roles & optional superuser)
docker compose exec backend python manage.py bootstrap_bubusentry
```

<details>
<summary><b>Option 2: Local Development Setup (Python 3.11+ / Node.js 18+ / Redis 7+)</b></summary>

```bash
# 1. Install backend dependencies & initialize DB (empty DATABASE_URL falls back to SQLite)
cp .env.example .env
cd backend && pip install -r requirements.txt
python manage.py migrate
python manage.py bootstrap_bubusentry

# 2. Start backend processes in separate terminals
uvicorn application.asgi:application --host 0.0.0.0 --port 8000 --reload
celery -A application worker -l info
celery -A application beat -l info
python manage.py run_im_gateway   # Optional: WeCom / Feishu / DingTalk long-connection gateway

# 3. Start frontend console
cd ../web && npm install && npm run dev
```

</details>

**Key Endpoints**:
- Web Console: `http://localhost:8080`
- Swagger OpenAPI: `http://localhost:8000/api/docs/` · Schema: `http://localhost:8000/api/schema/`
- BubuSentry MCP Server: `http://localhost:8000/api/v1/openplatform/mcp/`
- Health & Metrics: `/healthz` · `/readiness/` · `/metrics` (Prometheus)

---

## 🖼️ Screenshots

### 1. Live Alert Console & Multi-Dimensional Label Facets
<img src="docs/images/en/02-alerts.png" alt="Live Alert Console and Label Facets" width="100%" />

### 2. Incident Center: Topology Root Cause, Correlated Changes & AI Timeline
<img src="docs/images/en/03-incidents.png" alt="Incident Center with Topology and Change Correlation" width="100%" />

### 3. On-Call Schedules, Rotations & Escalation Policies
<img src="docs/images/en/04-oncall.png" alt="On-Call Schedule Calendar" width="100%" />

### 4. Multi-Source Inbound Adapters & Online Debugging
<img src="docs/images/en/05-integrations.png" alt="Inbound Alert Adapters Catalog and Instances" width="100%" />

### 5. Routing What-If Historical Replay (Preview Impact Before Publishing)
<img src="docs/images/en/07-routing-replay.png" alt="Routing What-If Historical Replay Comparison" width="100%" />

### 6. Response Automation: Ordered Actions & Multi-Entry Conflict Detection
<img src="docs/images/en/08-workflow-editor.png" alt="Response Automation Workflow Editor and Conflict Guard" width="100%" />

### 7. Public Status Page: Active Notices, Maintenance Windows & 90-Day Uptime
<img src="docs/images/en/06-status-page.png" alt="Public Status Page with 90-Day Uptime Bars" width="100%" />

---

## 🏗️ End-to-End Architecture & Plugin System

```mermaid
flowchart LR
    subgraph Inbound["1. Multi-Source Ingestion & Heartbeats (Pluggable)"]
        A1["Prometheus / Zabbix / Alibaba Cloud / Tencent Cloud / Webhook / Heartbeats"]
    end

    subgraph Pipeline["2. Async Normalization & Noise Reduction (Celery + Redis)"]
        P1["Auth & Rate Limit · RawEvent"] --> P2["JMESPath/Regex Mapping"] --> P3["CMDB/HTTP Enrichment"] --> P4["Drop · Flap · Silence · Inhibit"] --> P5["Fingerprint Dedup · Topology Merge"]
    end

    subgraph Core["3. Response, AI Diagnosis & Governance"]
        C1["Live Alert Console & 7-Stage Trace"]
        C2["Incident Center · War Room · Workflows"]
        C3["AI SRE Agent · Citation Guard · Evals"]
        C4["On-Call · Status Page · Postmortems · SLA"]
    end

    subgraph Outbound["4. Omnichannel Delivery & Open Ecosystem (Pluggable)"]
        O1["WeCom / Feishu / DingTalk / SMS & Voice / SMTP / Webhook\n(4-State Receipt Evidence + Manual Verify)"]
        O2["Jira / Jenkins / GitLab / OpenAPI 3.0 / MCP Server"]
    end

    Inbound --> P1
    P5 --> C1 & C2 & C3
    C2 <--> C3
    C2 <--> C4
    C2 & C4 --> O1
    C2 & C3 --> O2
```

### Six-Chain Plugin Extension Points

Install plugins via Python `entry_points` or mount files into plugin directories, then **restart Web, Worker, and (if applicable) `im-gateway` processes** for changes to load. See [Deployment Guide](docs/deployment.md) and [Inbound Adapter Plugin Guide](backend/plugins/inbound_adapters/README.md).

| Plugin Chain | Base Class | `entry_points` Group | Drop-in Directory / Env Var |
|---|---|---|---|
| **AI Models / Agents** | `apps.aiops.plugins.base.BaseAiPlugin` | `bubusentry.ai_plugins` | `backend/plugins/ai_plugins/` · `BUBUSENTRY_AI_PLUGINS_DIR` |
| **Inbound Alert Adapters** | `apps.integrations.adapters.base.BaseAlertAdapter` | `bubusentry.inbound_adapters` | `backend/plugins/inbound_adapters/` · `BUBUSENTRY_ADAPTER_PLUGINS_DIR` |
| **Notification Channels** | `apps.notifications.plugins.base.BaseChannelPlugin` | `bubusentry.channel_plugins` | `BUBUSENTRY_CHANNEL_PLUGINS_DIR` |
| **Outbound Connectors** | `apps.openplatform.plugins.base.BaseOutboundPlugin` | `bubusentry.outbound_plugins` | `BUBUSENTRY_OUTBOUND_PLUGINS_DIR` |
| **Directory / Identity** | `apps.identity.plugins.base.BaseIdentityPlugin` | `bubusentry.identity_plugins` | `backend/plugins/identity_plugins/` · `BUBUSENTRY_IDENTITY_PLUGINS_DIR` |
| **CMDB Asset Sync** | `apps.enrichments.cmdb_plugins.base.BaseCmdbPlugin` | `bubusentry.cmdb_plugins` | `backend/plugins/cmdb_plugins/` · `BUBUSENTRY_CMDB_PLUGINS_DIR` |

<details>
<summary><b>Expand: Repository Structure, Key Environment Variables & Automated Tests</b></summary>

#### Repository Structure

```text
bubusentry/
├── backend/
│   ├── application/          # Django settings (base/dev/prod/test), Celery, ASGI, dynamic URL resolver
│   ├── core/                 # Control plane (users, roles, departments, menus, config, audit; bubu_* prefix)
│   ├── apps/
│   │   ├── aiops/            # AI model router, controlled read-only SRE Agent, MCP client, citation guard & evals
│   │   ├── common/           # Shared primitives (Fernet secrets, atomic leases, HTTP receipt classifier, plugin loader)
│   │   ├── workspace/        # Workspaces, teams, RBAC dept/role auto-grants
│   │   ├── integrations/     # Multi-source alert ingestion, adapter registry, JMESPath mapping, Dry-Run
│   │   ├── enrichments/      # Tag management, HTTP enrichment, CMDB sync plugins & local cache
│   │   ├── alerts/           # Live alert console, SSE, drop/silence/inhibit/heartbeat/flapping, 7-stage trace
│   │   ├── pipeline/         # Async pipeline, distributed fingerprint locks, rate limits, retention & retries
│   │   ├── incidents/        # Routing & What-If replay, topology policies, War Room, changes & postmortems
│   │   ├── oncall/           # Schedules, overrides, service calendars, escalations & reachability simulation
│   │   ├── notifications/    # 11 notification plugins, authoritative identities, IM gateway, 4-state verification
│   │   ├── workflows/        # Event -> condition -> ordered-step response automation & conflict checks
│   │   ├── statuspage/       # Public status pages, 90-day uptime bars, AI-polished updates & subscribers
│   │   ├── identity/         # Directory sync plugins, multi-mode auth & OAuth2 SSO callbacks
│   │   ├── analytics/        # KPI dashboards, SLA compliance & scheduled governance reports
│   │   └── openplatform/     # Scoped AK, outbound connectors, 4-state verification & BubuSentry MCP Server
│   └── plugins/              # Drop-in plugin directories (ai / inbound / identity / cmdb)
├── web/src/                  # Vue 3 + TypeScript + Element Plus + ECharts console
├── tests/                    # 420+ backend Pytest tests + 21 frontend guard groups + 17 architecture guardrails
├── scripts/                  # Webhook ingestion load-testing scripts
├── deploy/grafana/           # Self-monitoring Grafana Dashboard JSON
└── docs/                     # Architecture blueprint, deployment guide, reliability report & sprint roadmap
```

#### Key Environment Variables (see `.env.example` for full list)

| Variable | Description | Default |
|---|---|---|
| `DJANGO_ENV` / `DJANGO_SECRET_KEY` | Runtime mode (`dev`/`prod`/`test`) and signing key | `dev` |
| `DATABASE_URL` | `postgres://...` or `mysql://...` (empty falls back to SQLite) | Empty |
| `REDIS_URL` / `CELERY_BROKER_URL` | Redis cache, SSE, rate limits, locks & Celery broker | `redis://127.0.0.1:6379/0` |
| `BUBUSENTRY_WEB_BASE_URL` / `BUBUSENTRY_INGEST_BASE_URL` | Public HTTPS console & ingestion base URLs (zero hardcoded hosts) | Dynamic |
| `BUBUSENTRY_SECRET_ENCRYPTION_KEY` | Dedicated Fernet key for AI/IM/Webhook/CMDB/Identity secrets | Derived from `SECRET_KEY` |
| `BUBUSENTRY_METRICS_TOKEN` | Optional Bearer token protecting `/metrics` | Empty |

#### Automated & Load Testing

```bash
pytest -q                                 # Full backend regression suite (420+ tests across SQLite / PG15 / MySQL 8.0)
node tests/test_frontend_r4_behavior.mjs  # Frontend behavior, i18n, responsive & plugin contract guards (21 groups)
cd web && npm run build                   # Frontend production build check
python scripts/loadtest_ingest.py --help  # High-concurrency webhook load test
```

</details>

---

## 📚 Documentation & License

- **Docs**: [Core Design Standards](AGENTS.md) · [Production Reliability & Fault-Recovery Report](docs/production-reliability-report-v1.1.md) · [Deployment & Ops Guide](docs/deployment.md) · [Architecture Blueprint](docs/architecture_blueprint.md) · [Sprint Roadmap](docs/sprint_roadmap.md) · [Inbound Adapter Guide](backend/plugins/inbound_adapters/README.md)
- **License**: See [LICENSE](LICENSE).
