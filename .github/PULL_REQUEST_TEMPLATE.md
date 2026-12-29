## Summary

<!-- Briefly explain what problem this PR solves and the approach taken. -->

- Related Issue: Fixes #

## Type of Change

- [ ] Bug fix (non-breaking change fixing an issue)
- [ ] New feature or plugin (non-breaking change adding functionality)
- [ ] Refactoring / performance / documentation improvement
- [ ] Breaking change (requires migration or configuration update)

## Verification

<!-- List the automated tests and manual checks you ran. -->

- [ ] Backend tests pass (`pytest -q tests/` and `pytest -q tests/test_architecture_guardrails.py`)
- [ ] Frontend checks pass (`node tests/test_frontend_r4_behavior.mjs`, `./node_modules/.bin/tsc --noEmit`, `npm run build`)
- [ ] Dual-database safe (compatible with PostgreSQL 15 and MySQL 8.0; no vendor-specific ORM pitfalls)
- [ ] Bilingual i18n keys aligned (`zh-cn` and `en`) with zero hardcoded UI strings

## Architecture & Security Checklist

- [ ] Follows [AGENTS.md](AGENTS.md) core design rules (Configuration-First, zero hardcoded URLs/secrets, strict workspace tenant isolation)
- [ ] No real credentials, tokens, webhooks, or local paths committed
- [ ] New or modified files stay modular and within the CI architecture guardrails
