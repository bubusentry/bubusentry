# Changelog

All notable changes to **BubuSentry** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.0] - 2027-01-02

### Added
- **Four-Platform Bi-Directional IM Rich Cards & War Rooms (Sprint 19)**:
  - Unified `IncidentCardSpec`, monotonic `card_version` sync engine, `IncidentMessageReceipt` visibility & manual retry, and workspace IM collaboration policies (`WorkspaceImCollabPolicyCard`).
  - Full interactive card & War Room lifecycle across **Feishu WebSocket**, **WeCom (App + AI Bot WS with 72h update contract)**, **DingTalk Stream (interactive cards + scene group lifecycle)**, and native **Slack Socket Mode** (`Block Kit`, `#inc-*` War Room channels, `@bot` ChatOps, reaction evidence capture, and postmortem archival).
- **Read-Only End-to-End Alert Pipeline Simulator (`S20-01`)**:
  - 6-stage side-effect-free simulation (`Normalize → Enrichment & Tag Rules → Noise Reduction → Routing & Topology → On-Call & Channel Delivery Forecast → IM Rich Card Preview`) supporting raw integration payloads, historical alert replay, and custom normalized events, plus channel-level `change_window_minutes`.
- **Workspace Configuration Health Check (`S20-02`)**:
  - O(1) SQL read-only health diagnostics across 6 deterministic checks (routing targets/channels, escalation steps, 7-day On-Call coverage gaps & inactive members, external identity binding coverage, IM long-connection gateway liveness, and recent inbound integration failures), surfaced on the Home workbench and module banners.
- **Responder Workbench Speed Polish (`S20-03`)**:
  - Bulk Snooze and Bulk Reassign reusing unified incident domain commands with resolved-item skip protection.
  - Safe context-aware keyboard shortcuts (`/` search, `?` cheatsheet, `j`/`k`, `Esc`, `a`/`r`/`s` guarded against inputs, secondary drawers, and closed drawers).
  - Personal (`VIEWER+`) and workspace-shared (`ADMIN+`) **Saved Filter Views** (`SavedFilterView`) on Live Alerts and Incident Response consoles.
- **One-Click Noise-to-Rule Prefill & Canonical Integration Matchers (`S20-04`)**:
  - Draft-only rule creation prefilled directly from Alert Detail Drawer (selected labels) and Analytics Top Noise (host / integration / title) into Silence, Inhibit, Drop, and Routing rule dialogs.
  - Added canonical `integration_id`, `integration_name`, and `adapter_type` matcher parity across Drop, Silence, Inhibit, Tag, Routing, Replay, and Pipeline Simulator engines.

### Changed & Fixed
- **IM Gateway & Protocol Hardening**: Added periodic heartbeat refreshes for Slack & DingTalk long-connection loops, secret scrubbing in gateway error logs, DingTalk token caching, safe in-flight timeout semantics (`unknown`), and strict workspace ownership guards on War Room linkage.
- **UX Walkthrough Polish (`UX-01..UX-07`)**: Added visible edit/delete actions, toggle-to-clear, dblclick debounce, and empty-filter guards to Saved Views; aligned 1440px routing toolbar & disabled channel indicators across Routing & On-Call schedules; localized all simulator stage enums and IM provider names; added clickable 6-check healthy popover on Home; tightened global `.el-dialog__body` height for 900px viewports.
- **Modularization & Query Hygiene**: Extracted `SilenceRuleDialog.vue` and `AnalyticsTopNoiseCard.vue`; eliminated `Integration` N+1 scans in silence backfill and tag-rule sync; added 495+ backend Pytest cases and 27 frontend behavior guard suites.

### Upgrade Notes
- Run database migrations before starting updated workers: `python backend/manage.py migrate`.

## [1.0.0] - 2026-12-29

### Added
- **Multi-Source Alert Ingestion & Normalization**: Built-in pluggable adapters for Prometheus / Alertmanager, Zabbix 5/6/7, Alibaba Cloud (CMS 1.0 / 2.0 / SLS / ARMS), Tencent Cloud Monitor, Generic Webhook, and Heartbeat dead-man's switches, with JMESPath / regex field mapping, token / HMAC authentication, and online Dry-Run validation.
- **Full-Pipeline Noise Reduction & Explainable Routing**: Distributed fingerprint deduplication, drop rules, flapping suppression, one-time / Cron / permanent silences, inhibition rules, CMDB & HTTP enrichment with offline Celery caching, 7-stage alert trace, and Routing What-If historical replay.
- **Incident Response, On-Call & Omnichannel War Rooms**: Incident lifecycle management (trigger / acknowledge / reassign / resolve / reopen / merge / snooze), topology root-cause grouping, CI/CD change correlation, multi-layer On-Call schedules with overrides and service calendars, multi-tier escalation policies, and interactive War Room cards across WeCom, Feishu, DingTalk, SMS / Voice DTMF, SMTP, and Webhook with 4-state receipt verification.
- **Controlled AI SRE Agent & Bi-Directional MCP**: Multi-LLM router (OpenAI-compatible / Claude / DeepSeek / Ollama / Custom HTTP), bounded read-only Tool Calling with external MCP servers, 3-section evidence reports with server-side anti-hallucination citation checks, outbound secret redaction, 14-day accuracy/adoption evaluations, and a native BubuSentry MCP Server for IDE / coding agents.
- **Response Automation, Public Status Pages, Postmortems & Governance Analytics**: Event-driven ordered workflows with conflict detection, public status pages with 90-day uptime bars and subscriber notifications, structured postmortems with action-item escalation, and MTTA / MTTR / noise-reduction / SLA dashboards.
- **Multi-Tenant Security, Pluggability & Dual-Database Portability**: Workspace & Team isolation with strict role hierarchy (`OWNER > ADMIN > MEMBER > VIEWER`), Fernet-encrypted credentials (`bs_sec_` / `bs_live_`), 6 plugin extension chains (`entry_points` + drop-in directories), bilingual UI (English / Simplified Chinese), and verified compatibility across PostgreSQL 15, MySQL 8.0, and SQLite.
- **Production Reliability & Fault-Recovery Verification**: Published V1.1 production reliability benchmark report covering 16 end-to-end fault-injection and load scenarios (`docs/production-reliability-report-v1.1.md`), backed by 420+ backend Pytest tests, 21 frontend guard suites, and 17 architecture guardrails.
