# Contributing to BubuSentry

Thank you for your interest in contributing to **BubuSentry**! Whether you are fixing a bug, adding a new monitoring/IM plugin, improving translations, or refining documentation, your help is welcome.

## Design Principles

Before making non-trivial changes, please review [AGENTS.md](AGENTS.md). Key principles:

1. **Configuration-First**: Keep business rules user-configurable (full CRUD + Dry-Run where applicable); avoid hardcoded policies, thresholds, or URLs.
2. **Plugin-First Extensibility**: Platform-specific protocols, auth flows, and payload mappings belong inside plugins (`bubusentry.inbound_adapters`, `bubusentry.channel_plugins`, `bubusentry.ai_plugins`, `bubusentry.identity_plugins`, `bubusentry.cmdb_plugins`, `bubusentry.outbound_plugins`) — never scatter vendor conditionals across core services or UI pages.
3. **Zero-Trust Multi-Tenancy**: Validate `workspace_id` ownership on all workspace-scoped writes and foreign keys, encrypt secrets at rest, and never expose plaintext credentials in list/detail endpoints.
4. **Dual-Database Compatibility**: Standard Django ORM only — every migration and query must work on both **PostgreSQL 15** and **MySQL 8.0** (plus SQLite for local tests).
5. **Bilingual Parity**: All user-facing UI strings must use `vue-i18n` with aligned `zh-cn` and `en` dictionaries.

## Branching & Pull Request Workflow (GitHub Flow)

We use a single-trunk **GitHub Flow** centered on `main`:

1. **Fork** the repository and clone your fork locally.
2. Create a focused short-lived branch off `main`:
   ```bash
   git checkout -b feat/my-plugin
   # or: fix/routing-edge-case
   ```
3. Commit with clear [Conventional Commits](https://www.conventionalcommits.org/) messages (`feat(...)`, `fix(...)`, `docs(...)`, `test(...)`, `refactor(...)`).
4. Run the verification suite locally before pushing (see below).
5. Open a **Pull Request** targeting `main` and complete the PR checklist. All PRs require passing CI checks and maintainer review before being squash-merged.

## Local Development & Verification

### Backend (Python 3.11+ / Django 4.2)

```bash
cp .env.example .env
cd backend
pip install -r requirements.txt
python manage.py migrate
python manage.py bootstrap_bubusentry

# Run full backend regression suite + architecture guardrails
cd ..
pytest -q tests/
pytest -q tests/test_architecture_guardrails.py
```

### Frontend (Node 20+ / Vue 3 / TypeScript)

```bash
cd web
npm install --legacy-peer-deps --no-audit --no-fund

# Run frontend behavior & i18n guards, type check, and production build
node ../tests/test_frontend_r4_behavior.mjs
./node_modules/.bin/tsc --noEmit --pretty false
npm run build
```

## Plugin Contributions

Adding a new inbound alert adapter, notification channel, LLM provider, CMDB source, directory sync provider, or outbound connector is one of the highest-impact ways to contribute:

- See [backend/plugins/inbound_adapters/README.md](backend/plugins/inbound_adapters/README.md) and [docs/deployment.md](docs/deployment.md) for plugin contracts and drop-in / `entry_points` registration.
- Include contract tests verifying payload normalization, receipt classification, error handling, and secret redaction.
