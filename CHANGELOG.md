# Changelog

All notable changes to **BubuSentry** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-29

### Added
- **Multi-Source Alert Ingestion & Normalization**: Built-in pluggable adapters for Prometheus / Alertmanager, Zabbix 5/6/7, Alibaba Cloud (CMS 1.0 / 2.0 / SLS / ARMS), Tencent Cloud Monitor, Generic Webhook, and Heartbeat dead-man's switches, with JMESPath / regex field mapping, token / HMAC authentication, and online Dry-Run validation.
- **Full-Pipeline Noise Reduction & Explainable Routing**: Distributed fingerprint deduplication, drop rules, flapping suppression, one-time / Cron / permanent silences, inhibition rules, CMDB & HTTP enrichment with offline Celery caching, 7-stage alert trace, and Routing What-If historical replay.
- **Incident Response, On-Call & Omnichannel War Rooms**: Incident lifecycle management (trigger / acknowledge / reassign / resolve / reopen / merge / snooze), topology root-cause grouping, CI/CD change correlation, multi-layer On-Call schedules with overrides and service calendars, multi-tier escalation policies, and interactive War Room cards across WeCom, Feishu, DingTalk, SMS / Voice DTMF, SMTP, and Webhook with 4-state receipt verification.
- **Controlled AI SRE Agent & Bi-Directional MCP**: Multi-LLM router (OpenAI-compatible / Claude / DeepSeek / Ollama / Custom HTTP), bounded read-only Tool Calling with external MCP servers, 3-section evidence reports with server-side anti-hallucination citation checks, outbound secret redaction, 14-day accuracy/adoption evaluations, and a native BubuSentry MCP Server for IDE / coding agents.
- **Response Automation, Public Status Pages, Postmortems & Governance Analytics**: Event-driven ordered workflows with conflict detection, public status pages with 90-day uptime bars and subscriber notifications, structured postmortems with action-item escalation, and MTTA / MTTR / noise-reduction / SLA dashboards.
- **Multi-Tenant Security, Pluggability & Dual-Database Portability**: Workspace & Team isolation with strict role hierarchy (`OWNER > ADMIN > MEMBER > VIEWER`), Fernet-encrypted credentials (`bs_sec_` / `bs_live_`), 6 plugin extension chains (`entry_points` + drop-in directories), bilingual UI (English / Simplified Chinese), and verified compatibility across PostgreSQL 15, MySQL 8.0, and SQLite.
- **Production Reliability & Fault-Recovery Verification**: Published V1.1 production reliability benchmark report covering 16 end-to-end fault-injection and load scenarios (`docs/production-reliability-report-v1.1.md`), backed by 420+ backend Pytest tests, 21 frontend guard suites, and 17 architecture guardrails.
