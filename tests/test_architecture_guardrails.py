"""
Executable CI Architecture Guardrails & Sprint 18.6-01 Regression Suite.

Turns core AGENTS.md invariants into AST-enforced CI gates so violations fail fast
instead of relying on manual review:
  1. Authoritative Ownership Table (single owner per invariant/decision)
  2. Platform Superuser Authority (`is_effective_superuser` only; zero raw `request.user.is_superuser`)
  3. Last-Active-Superuser Protection (no unguarded `.is_active = False` or `.update(is_active=False)`)
  4. Workspace Role Authority (zero raw `role_code == "owner"`, unified single/multi resolver, unified active-role helper)
  5. Alert Action Comment Policy Single Source of Truth (`validate_alert_action_comment`)
  6. External HTTP Timeout Mandatory across all runtime code & plugins (AGENTS.md Rule 9)
  7. Zero Hardcoded Public/Localhost URLs in runtime business code (AGENTS.md Rule 6)
  8. Ratchet-Only Baseline for Silent `except ...: pass` (strictly non-increasing)
  9. Self-tests proving every AST gate turns RED on deliberate violations + behavioral regressions
"""
from __future__ import annotations

import ast
import pathlib
import re
from typing import Iterator
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND_ROOT = REPO_ROOT / "backend"

SKIP_DIR_PARTS = {"migrations", "__pycache__", "tests", "fixtures", "static", "media"}
HTTP_CALL_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "request"}
FORBIDDEN_HOST_URL_RE = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|ip\.bubusentry\.com)\b",
    re.IGNORECASE,
)

# =============================================================================
# Authoritative Invariant Ownership Registry
# =============================================================================
AUTHORITATIVE_INVARIANTS = {
    "platform_superuser": "apps.workspace.permissions.is_effective_superuser",
    "last_active_superuser": "core.system.views.user.ensure_active_superusers_preserved",
    "workspace_role_resolution": "apps.workspace.grants._resolve_user_workspace_roles_core",
    "active_org_roles": "apps.workspace.org_resolver.get_user_active_roles",
    "active_org_dept_context": "apps.workspace.org_resolver.get_user_active_dept_context",
    "alert_comment_policy": "apps.workspace.policy.validate_alert_action_comment",
    "alert_write_commands": "apps.alerts.commands",
    "incident_write_commands": "apps.incidents.commands",
}

# Audited files allowed to inspect DB model `.is_superuser` fields (target user records, NOT caller auth)
IS_SUPERUSER_ATTR_ALLOWLIST = {
    "apps/workspace/permissions.py",  # owner of is_effective_superuser()
    "apps/workspace/org_resolver.py",  # target member serialization badge (non-auth)
    "apps/identity/sync_engine.py",  # directory sync skips disabling superuser records
    "core/system/views/user.py",  # owner of ensure_active_superusers_preserved() & user CRUD
    "core/system/views/login.py",  # login lockout passes target user to ensure_active_superusers_preserved()
}

# Audited files allowed to set `.is_active = False` (each verified to preserve last active superuser)
IS_ACTIVE_FALSE_ALLOWLIST = {
    "core/system/views/login.py",  # guarded by ensure_active_superusers_preserved(lock=True)
    "apps/identity/sync_engine.py",  # explicitly skips `not user.is_superuser`
}

# Ratchet-only per-file upper bound for silent `except ...: pass` in non-plugin runtime code
# (cleared to 0 in S18.7-01: 64 -> 34 -> 0; `plugins/` are outside Gate 7 scope and tracked separately)
SILENT_EXCEPT_PASS_BASELINE: dict[str, int] = {}

# Repo-wide file-size governance (AGENTS.md Rule 14):
# - 800 lines: soft governance trigger ("extract before extending").
# - 1,000 lines (MAX_DEFAULT_FILE_LINES): default CI gate; crossing it requires either splitting
#   OR documenting an explicit architectural rationale in AUDITED_FILE_LINE_EXEMPTIONS (still capped).
# - Existing Tier-2 legacy debt files live in LEGACY_*_LINE_BASELINE (shrink-only until cleared to {}).
MAX_DEFAULT_FILE_LINES = 1000

# Cleared to {} in S18.7-04: every `.vue` file in the repository is now <= 1,000 lines!
LEGACY_VUE_LINE_BASELINE: dict[str, int] = {}

# Cleared to {} in S18.7-05: every non-exempt runtime `.py` file is now <= 1,000 lines!
LEGACY_PY_LINE_BASELINE: dict[str, int] = {}

# Explicit audited exemptions for intentional Tier-3 files (each capped shrink-only with written rationale)
AUDITED_FILE_LINE_EXEMPTIONS: dict[str, tuple[int, str]] = {
    "apps/incidents/models.py": (
        1059,
        "Declarative Django ORM models; splitting risks circular imports and unnecessary migration churn.",
    ),
}


def iter_runtime_backend_py_files(*, include_plugins: bool = False) -> Iterator[tuple[str, pathlib.Path]]:
    for path in sorted(BACKEND_ROOT.rglob("*.py")):
        rel = path.relative_to(BACKEND_ROOT).as_posix()
        parts = set(path.relative_to(BACKEND_ROOT).parts)
        if parts & SKIP_DIR_PARTS:
            continue
        if not include_plugins and "plugins" in parts:
            continue
        if rel.startswith("application/settings/"):
            continue
        yield rel, path


def find_raw_request_user_is_superuser(tree: ast.AST, filename: str) -> list[str]:
    """Detect `request.user.is_superuser` or `getattr(request.user, 'is_superuser', ...)`."""
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "is_superuser":
            val = node.value
            if (
                isinstance(val, ast.Attribute)
                and val.attr == "user"
                and isinstance(val.value, ast.Name)
                and val.value.id == "request"
            ):
                hits.append(f"{filename}:{node.lineno}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "is_superuser"
        ):
            target = node.args[0]
            if (
                isinstance(target, ast.Attribute)
                and target.attr == "user"
                and isinstance(target.value, ast.Name)
                and target.value.id == "request"
            ):
                hits.append(f"{filename}:{node.lineno}")
    return hits


def find_unallowlisted_is_superuser_access(tree: ast.AST, filename: str) -> list[str]:
    if filename in IS_SUPERUSER_ATTR_ALLOWLIST:
        return []
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "is_superuser":
            hits.append(f"{filename}:{node.lineno}")
    return hits


def find_unallowlisted_is_active_false(tree: ast.AST, filename: str) -> list[str]:
    if filename in IS_ACTIVE_FALSE_ALLOWLIST:
        return []
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            if isinstance(node.value, ast.Constant) and node.value.value is False:
                for target in node.targets:
                    if isinstance(target, ast.Attribute) and target.attr == "is_active":
                        hits.append(f"{filename}:{node.lineno}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "update"
        ):
            for kw in node.keywords:
                if kw.arg == "is_active" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                    hits.append(f"{filename}:{node.lineno}")
    return hits


def find_raw_owner_role_comparisons(tree: ast.AST, filename: str) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            left_name = ""
            if isinstance(node.left, ast.Name):
                left_name = node.left.id
            elif isinstance(node.left, ast.Attribute):
                left_name = node.left.attr
            if "role" in left_name.lower():
                for comp in node.comparators:
                    if isinstance(comp, ast.Constant) and comp.value == "owner":
                        hits.append(f"{filename}:{node.lineno}")
    return hits


def find_http_calls_missing_timeout(tree: ast.AST, filename: str) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id in ("requests", "httpx")
                and node.func.attr in HTTP_CALL_METHODS
            ):
                if not any(kw.arg == "timeout" for kw in node.keywords):
                    hits.append(f"{filename}:{node.lineno} ({node.func.value.id}.{node.func.attr})")
    return hits


def find_hardcoded_host_urls(tree: ast.AST, filename: str) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if FORBIDDEN_HOST_URL_RE.search(node.value):
                hits.append(f"{filename}:{node.lineno} ({node.value[:64]!r})")
    return hits


def count_silent_except_pass(tree: ast.AST) -> int:
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                count += 1
    return count


def find_inline_active_role_filtering(tree: ast.AST, filename: str) -> list[str]:
    """Detect duplicated `[... for r in *.role.all() if ...status...]` outside org_resolver.py."""
    if filename == "apps/workspace/org_resolver.py":
        return []
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ListComp):
            for gen in node.generators:
                if (
                    isinstance(gen.iter, ast.Call)
                    and isinstance(gen.iter.func, ast.Attribute)
                    and gen.iter.func.attr == "all"
                    and isinstance(gen.iter.func.value, ast.Attribute)
                    and gen.iter.func.value.attr == "role"
                ):
                    for cond in gen.ifs:
                        cond_src = ast.dump(cond)
                        if "status" in cond_src:
                            hits.append(f"{filename}:{node.lineno}")
    return hits


# =============================================================================
# CI Architectural Gates
# =============================================================================
class TestArchitectureGuardrails:
    def test_gate1_platform_superuser_authority_not_bypassed(self):
        raw_req_hits: list[str] = []
        unallowlisted_hits: list[str] = []
        for rel, path in iter_runtime_backend_py_files(include_plugins=True):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            raw_req_hits.extend(find_raw_request_user_is_superuser(tree, rel))
            unallowlisted_hits.extend(find_unallowlisted_is_superuser_access(tree, rel))

        assert raw_req_hits == [], (
            f"Direct `request.user.is_superuser` forbidden (use `is_effective_superuser`): {raw_req_hits}"
        )
        assert unallowlisted_hits == [], (
            f"Unallowlisted `.is_superuser` access (route through `is_effective_superuser` or audit target access): "
            f"{unallowlisted_hits}"
        )

    def test_gate2_last_active_superuser_preservation_enforced(self):
        unallowlisted_hits: list[str] = []
        for rel, path in iter_runtime_backend_py_files(include_plugins=True):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            unallowlisted_hits.extend(find_unallowlisted_is_active_false(tree, rel))

        assert unallowlisted_hits == [], (
            f"Direct `is_active = False` outside audited superuser-preserving paths: {unallowlisted_hits}"
        )
        login_src = (BACKEND_ROOT / "core/system/views/login.py").read_text(encoding="utf-8")
        user_src = (BACKEND_ROOT / "core/system/views/user.py").read_text(encoding="utf-8")
        assert "ensure_active_superusers_preserved" in login_src
        assert "ensure_active_superusers_preserved" in user_src

    def test_gate3_workspace_role_and_active_org_role_single_source_of_truth(self):
        owner_cmp_hits: list[str] = []
        inline_role_filter_hits: list[str] = []
        for rel, path in iter_runtime_backend_py_files(include_plugins=True):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            owner_cmp_hits.extend(find_raw_owner_role_comparisons(tree, rel))
            inline_role_filter_hits.extend(find_inline_active_role_filtering(tree, rel))

        assert owner_cmp_hits == [], (
            f"Raw `role == 'owner'` string comparison forbidden (use WorkspaceRole / has_workspace_role): {owner_cmp_hits}"
        )
        assert inline_role_filter_hits == [], (
            f"Duplicated active role list-comprehension forbidden (use org_resolver.get_user_active_roles*): "
            f"{inline_role_filter_hits}"
        )

        grants_src = (BACKEND_ROOT / "apps/workspace/grants.py").read_text(encoding="utf-8")
        grants_tree = ast.parse(grants_src, filename="apps/workspace/grants.py")
        fn_calls: dict[str, set[str]] = {}
        for node in ast.walk(grants_tree):
            if isinstance(node, ast.FunctionDef) and node.name in (
                "resolve_user_workspace_role",
                "resolve_user_workspace_roles_map",
            ):
                called = {
                    c.func.id
                    for c in ast.walk(node)
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                }
                fn_calls[node.name] = called
        assert "_resolve_user_workspace_roles_core" in fn_calls.get("resolve_user_workspace_role", set())
        assert "_resolve_user_workspace_roles_core" in fn_calls.get("resolve_user_workspace_roles_map", set())

    def test_gate4_alert_comment_policy_uses_single_validator(self):
        commands_src = (BACKEND_ROOT / "apps/alerts/commands.py").read_text(encoding="utf-8")
        assert "validate_alert_action_comment" in commands_src
        tree = ast.parse(commands_src, filename="apps/alerts/commands.py")
        validator_call_count = sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "validate_alert_action_comment"
        )
        assert validator_call_count >= 2, (
            f"Expected unified handle_alerts command to enforce validate_alert_action_comment for handle & batch_close, found {validator_call_count}"
        )

    def test_gate9_domain_command_service_boundaries(self):
        """Callers (HTTP / MCP / IM / WarRoom / Workflows) must delegate alert/incident writes to commands.py."""
        forbidden_alert_muts = {"handling_status", "severity", "labels_json"}
        for rel in (
            "apps/alerts/views.py",
            "apps/enrichments/views.py",
            "apps/enrichments/services.py",
            "apps/workflows/engine.py",
            "apps/pipeline/simulator.py",
            "apps/pipeline/simulator_views.py",
            "apps/workflows/actions.py",
        ):
            tree = ast.parse((BACKEND_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
            hits: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Attribute) and t.attr in forbidden_alert_muts:
                            if isinstance(t.value, ast.Name) and "alert" in t.value.id.lower():
                                hits.append(f"{rel}:{node.lineno} ({t.value.id}.{t.attr})")
            assert hits == [], f"{rel} must delegate Alert mutations to apps.alerts.commands: {hits}"

        forbidden_inc_muts = {"status", "severity", "labels_json", "assignee", "team"}
        for rel in (
            "apps/incidents/views.py",
            "apps/openplatform/mcp_server.py",
            "apps/notifications/plugins/inbound.py",
            "apps/incidents/warroom.py",
            "apps/incidents/warroom_chatops.py",
            "apps/incidents/warroom_linkage.py",
            "apps/workflows/engine.py",
            "apps/pipeline/simulator.py",
            "apps/pipeline/simulator_views.py",
            "apps/workflows/actions.py",
        ):
            tree = ast.parse((BACKEND_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
            hits = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    for t in node.targets:
                        if isinstance(t, ast.Attribute) and t.attr in forbidden_inc_muts:
                            if isinstance(t.value, ast.Name) and (
                                "inc" in t.value.id.lower() or t.value.id == "locked"
                            ):
                                hits.append(f"{rel}:{node.lineno} ({t.value.id}.{t.attr})")
            assert hits == [], f"{rel} must delegate Incident mutations to apps.incidents.commands: {hits}"

    def test_gate5_all_external_http_calls_specify_timeout(self):
        missing: list[str] = []
        for rel, path in iter_runtime_backend_py_files(include_plugins=True):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            missing.extend(find_http_calls_missing_timeout(tree, rel))

        assert missing == [], f"External HTTP calls missing explicit `timeout=` (AGENTS.md Rule 9): {missing}"

    def test_gate6_zero_hardcoded_host_urls_in_runtime_code(self):
        hits: list[str] = []
        for rel, path in iter_runtime_backend_py_files(include_plugins=False):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            hits.extend(find_hardcoded_host_urls(tree, rel))

        assert hits == [], f"Hardcoded public/localhost URL forbidden in runtime code (AGENTS.md Rule 6): {hits}"

    def test_gate7_silent_except_pass_ratchet_never_increases(self):
        """Non-plugin runtime Python code must have zero silent `except ...: pass` (plugins excluded)."""
        regressions: list[str] = []
        for rel, path in iter_runtime_backend_py_files(include_plugins=False):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            actual = count_silent_except_pass(tree)
            allowed = SILENT_EXCEPT_PASS_BASELINE.get(rel, 0)
            if actual > allowed:
                regressions.append(f"{rel}: {actual} > baseline {allowed}")

        assert regressions == [], (
            f"New silent `except ...: pass` introduced in non-plugin runtime code (ratchet forbids increases): "
            f"{regressions}"
        )

    def test_gate8_ast_detectors_turn_red_on_synthetic_violations(self):
        """Self-test: prove every guardrail detector actually catches deliberate violations."""
        bad_su = ast.parse("def f(request):\n    return request.user.is_superuser\n")
        assert len(find_raw_request_user_is_superuser(bad_su, "apps/demo/views.py")) == 1
        assert len(find_unallowlisted_is_superuser_access(bad_su, "apps/demo/views.py")) == 1

        bad_active = ast.parse("def f(u):\n    u.is_active = False\n")
        assert len(find_unallowlisted_is_active_false(bad_active, "apps/demo/views.py")) == 1

        bad_bulk_active = ast.parse("def f():\n    User.objects.filter(id=1).update(is_active=False)\n")
        assert len(find_unallowlisted_is_active_false(bad_bulk_active, "apps/demo/views.py")) == 1

        bad_owner = ast.parse("def f(role_code):\n    return role_code == 'owner'\n")
        assert len(find_raw_owner_role_comparisons(bad_owner, "apps/demo/views.py")) == 1

        bad_http = ast.parse("import requests\ndef f(url):\n    return requests.get(url)\n")
        assert len(find_http_calls_missing_timeout(bad_http, "apps/demo/views.py")) == 1

        bad_url = ast.parse("URL = 'https://ip.bubusentry.com/ip/analysis'\n")
        assert len(find_hardcoded_host_urls(bad_url, "apps/demo/views.py")) == 1

        bad_role_comp = ast.parse("def f(u):\n    return [r.name for r in u.role.all() if r.status]\n")
        assert len(find_inline_active_role_filtering(bad_role_comp, "apps/demo/views.py")) == 1

        bad_except = ast.parse("try:\n    x()\nexcept Exception:\n    pass\n")
        assert count_silent_except_pass(bad_except) == 1

    def test_gate10_modular_boundaries_prevent_monolith_regression(self):
        """Ensure Sprint 18.6-03 extracted facades stay thin and domain modules remain intact."""
        tasks_lines = len((BACKEND_ROOT / "apps/pipeline/tasks.py").read_text(encoding="utf-8").splitlines())
        assert tasks_lines <= 250, f"apps/pipeline/tasks.py regressed into monolith ({tasks_lines} lines > 250)"

        analytics_tasks_lines = len(
            (BACKEND_ROOT / "apps/analytics/tasks.py").read_text(encoding="utf-8").splitlines()
        )
        assert analytics_tasks_lines <= 120, (
            f"apps/analytics/tasks.py regressed into monolith ({analytics_tasks_lines} lines > 120)"
        )

        for rel in (
            "apps/pipeline/ingest_service.py",
            "apps/pipeline/dispatch_service.py",
            "apps/pipeline/escalation_service.py",
            "apps/pipeline/maintenance_service.py",
            "apps/pipeline/simulator.py",
            "apps/pipeline/simulator_views.py",
            "apps/workflows/graph.py",
            "apps/workflows/actions.py",
            "apps/aiops/context_builder.py",
            "apps/aiops/quota.py",
            "apps/incidents/routing_decision.py",
            "apps/incidents/outbound.py",
            "apps/incidents/warroom_chatops.py",
            "apps/incidents/warroom_linkage.py",
            "apps/incidents/merge_commands.py",
            "apps/notifications/card_spec.py",
            "apps/notifications/card_sync.py",
            "apps/notifications/plugins/feishu_card.py",
            "apps/notifications/plugins/feishu_chat.py",
            "apps/notifications/plugins/feishu_codec.py",
            "apps/notifications/plugins/wecom_card.py",
            "apps/notifications/plugins/wecom_chat.py",
            "apps/notifications/plugins/wecom_aibot_inbound.py",
            "apps/notifications/plugins/dingtalk_card.py",
            "apps/notifications/plugins/dingtalk_chat.py",
            "apps/notifications/plugins/slack_blocks.py",
            "apps/notifications/plugins/slack_api.py",
            "apps/notifications/plugins/slack_app.py",
            "apps/statuspage/serializers.py",
            "apps/statuspage/public_views.py",
            "apps/analytics/aggregation_service.py",
        ):
            assert (BACKEND_ROOT / rel).is_file(), f"Missing extracted backend service module: {rel}"

        for rel in (
            "apps/workflows/engine.py",
            "apps/pipeline/simulator.py",
            "apps/pipeline/simulator_views.py",
            "apps/pipeline/config_health.py",
            "apps/pipeline/config_health_loader.py",
            "apps/pipeline/config_health_views.py",
            "apps/workspace/saved_views.py",
            "apps/workflows/graph.py",
            "apps/workflows/actions.py",
            "apps/aiops/engine.py",
            "apps/aiops/context_builder.py",
            "apps/aiops/quota.py",
            "apps/incidents/service.py",
            "apps/incidents/routing_decision.py",
            "apps/incidents/outbound.py",
            "apps/incidents/warroom.py",
            "apps/incidents/warroom_chatops.py",
            "apps/incidents/warroom_linkage.py",
            "apps/incidents/commands.py",
            "apps/incidents/merge_commands.py",
            "apps/notifications/card_spec.py",
            "apps/notifications/card_sync.py",
            "apps/notifications/plugins/feishu_card.py",
            "apps/notifications/plugins/feishu_chat.py",
            "apps/notifications/plugins/feishu_codec.py",
            "apps/notifications/plugins/feishu_ws.py",
            "apps/notifications/plugins/wecom_card.py",
            "apps/notifications/plugins/wecom_chat.py",
            "apps/notifications/plugins/wecom_aibot_inbound.py",
            "apps/notifications/plugins/wecom_app.py",
            "apps/notifications/plugins/wecom_aibot.py",
            "apps/notifications/plugins/dingtalk_card.py",
            "apps/notifications/plugins/dingtalk_chat.py",
            "apps/notifications/plugins/dingtalk_stream.py",
            "apps/notifications/plugins/slack_blocks.py",
            "apps/notifications/plugins/slack_api.py",
            "apps/notifications/plugins/slack_app.py",
            "apps/statuspage/views.py",
            "apps/statuspage/serializers.py",
            "apps/statuspage/public_views.py",
            "apps/analytics/aggregation_service.py",
        ):
            mod_lines = len((BACKEND_ROOT / rel).read_text(encoding="utf-8").splitlines())
            assert mod_lines <= 800, f"{rel} regressed above S18.7 800-line ceiling ({mod_lines} lines)"

        alerts_src = (REPO_ROOT / "web/src/views/bubusentry/alerts/index.vue").read_text(encoding="utf-8")
        assert len(alerts_src.splitlines()) <= 1000, (
            f"alerts/index.vue regressed ({len(alerts_src.splitlines())} lines > 1000)"
        )
        for comp in (
            "AlertFacetsSidebar.vue",
            "AlertTopBar.vue",
            "AlertFilterBar.vue",
            "AlertStreamPane.vue",
            "AlertDetailBody.vue",
            "AlertActionDialogs.vue",
        ):
            assert (REPO_ROOT / "web/src/views/bubusentry/alerts" / comp).is_file(), f"Missing {comp}"
            assert comp in alerts_src, f"alerts/index.vue must import {comp}"
        for mod in ("useAlertActions", "useAlertFilters", "useAlertFormatters"):
            assert (REPO_ROOT / "web/src/views/bubusentry/alerts" / f"{mod}.ts").is_file(), f"Missing {mod}.ts"
            assert mod in alerts_src, f"alerts/index.vue must import {mod}"
        alerts_body_src = (REPO_ROOT / "web/src/views/bubusentry/alerts/AlertDetailBody.vue").read_text(
            encoding="utf-8"
        )
        for comp in ("AlertDecisionTraceTab.vue", "AlertActionLogsTab.vue"):
            assert (REPO_ROOT / "web/src/views/bubusentry/alerts" / comp).is_file(), f"Missing {comp}"
            assert comp in alerts_body_src, f"AlertDetailBody.vue must import {comp}"

        incidents_src = (REPO_ROOT / "web/src/views/bubusentry/incidents/index.vue").read_text(encoding="utf-8")
        assert len(incidents_src.splitlines()) <= 1000, (
            f"incidents/index.vue regressed ({len(incidents_src.splitlines())} lines > 1000)"
        )
        for comp in (
            "IncidentScopeBar.vue",
            "IncidentListPane.vue",
            "IncidentDetailBody.vue",
            "IncidentStatusPublishDialog.vue",
            "IncidentActionDialogs.vue",
        ):
            assert (REPO_ROOT / "web/src/views/bubusentry/incidents" / comp).is_file(), f"Missing {comp}"
            assert comp in incidents_src, f"incidents/index.vue must import {comp}"
        for mod in ("useIncidentActions", "useIncidentWarroom", "useIncidentStatusPublish"):
            assert (REPO_ROOT / "web/src/views/bubusentry/incidents" / f"{mod}.ts").is_file(), f"Missing {mod}.ts"
            assert mod in incidents_src, f"incidents/index.vue must import {mod}"
        incidents_body_src = (REPO_ROOT / "web/src/views/bubusentry/incidents/IncidentDetailBody.vue").read_text(
            encoding="utf-8"
        )
        for comp in (
            "IncidentTopologyTab.vue",
            "IncidentChangesTab.vue",
            "IncidentSimilarTab.vue",
            "IncidentTimelineTab.vue",
            "IncidentWarroomTab.vue",
        ):
            assert (REPO_ROOT / "web/src/views/bubusentry/incidents" / comp).is_file(), f"Missing {comp}"
            assert comp in incidents_body_src, f"IncidentDetailBody.vue must import {comp}"

        # Sprint 19-07 nested subcomponents (must stay modular & <= 800 lines)
        for rel_parent, rel_child in (
            (
                "web/src/views/bubusentry/workspaces/WorkspacePolicyTab.vue",
                "web/src/views/bubusentry/workspaces/WorkspaceImCollabPolicyCard.vue",
            ),
            (
                "web/src/views/bubusentry/incidents/IncidentWarroomTab.vue",
                "web/src/views/bubusentry/incidents/IncidentCardReceiptsPanel.vue",
            ),
        ):
            child_path = REPO_ROOT / rel_child
            assert child_path.is_file(), f"Missing {rel_child}"
            child_lines = len(child_path.read_text(encoding="utf-8").splitlines())
            assert child_lines <= 800, f"{rel_child} exceeded 800 lines ({child_lines})"
            assert child_path.name in (REPO_ROOT / rel_parent).read_text(encoding="utf-8"), (
                f"{rel_parent} must import {child_path.name}"
            )

        modular_frontend_shells = {
            "notifications": (
                "NotificationChannelsTab.vue",
                "NotificationTemplatesTab.vue",
                "NotificationLogsTab.vue",
                "NotificationPrefsTab.vue",
            ),
            "openplatform": (
                "OpenplatformConnectorsTab.vue",
                "OpenplatformDeliveriesTab.vue",
                "OpenplatformApiKeysTab.vue",
            ),
            "statuspage": (
                "StatusPageComponentsTab.vue",
                "StatusPageNoticesTab.vue",
                "StatusPageSubscribersTab.vue",
                "StatusPageDeliveryDrawer.vue",
            ),
            "workspaces": (
                "WorkspaceTeamsTab.vue",
                "WorkspaceMembersTab.vue",
                "WorkspaceRbacTab.vue",
                "WorkspacePolicyTab.vue",
            ),
            "oncall": (
                "OnCallSchedulesTab.vue",
                "OnCallPoliciesTab.vue",
            ),
            "workflows": (
                "WorkflowEditorDrawer.vue",
                "WorkflowDryRunDialog.vue",
                "WorkflowExecutionDetailDrawer.vue",
            ),
            "postmortems": (
                "PostmortemEditorDrawer.vue",
                "PostmortemActionDialogs.vue",
                "PostmortemUtilityDialogs.vue",
            ),
            "integrations": (
                "IntegrationSecretBanner.vue",
                "IntegrationAdapterCatalog.vue",
                "IntegrationInstancesTable.vue",
                "IntegrationFormDialog.vue",
                "IntegrationRotateDialog.vue",
            ),
            "topology": (
                "TopologyGraphSidebar.vue",
                "TopologySvgCanvas.vue",
                "TopologyFormDialogs.vue",
            ),
            "routing": (
                "RoutingRuleDialog.vue",
                "RoutingReplayDrawer.vue",
            ),
            "identity": (
                "IdentityProviderDialog.vue",
                "IdentitySyncDialogs.vue",
                "IdentityLoginPolicyTab.vue",
            ),
        }
        for page_dir, comps in modular_frontend_shells.items():
            shell_path = REPO_ROOT / "web/src/views/bubusentry" / page_dir / "index.vue"
            shell_src = shell_path.read_text(encoding="utf-8")
            shell_lines = len(shell_src.splitlines())
            assert shell_lines <= 1100, (
                f"{page_dir}/index.vue regressed into monolith ({shell_lines} lines > 1100)"
            )
            for comp in comps:
                assert (shell_path.parent / comp).is_file(), f"Missing {page_dir}/{comp}"
                assert comp in shell_src, f"{page_dir}/index.vue must import {comp}"

        oncall_sched_src = (
            REPO_ROOT / "web/src/views/bubusentry/oncall/OnCallSchedulesTab.vue"
        ).read_text(encoding="utf-8")
        for comp in ("OnCallLayerDialog.vue", "OnCallCalendarCard.vue", "OnCallScheduleDialogs.vue"):
            assert (REPO_ROOT / "web/src/views/bubusentry/oncall" / comp).is_file(), f"Missing oncall/{comp}"
            assert comp in oncall_sched_src, f"OnCallSchedulesTab.vue must import {comp}"

        ai_panel_src = (
            REPO_ROOT / "web/src/components/bubusentry/AiDiagnosisPanel.vue"
        ).read_text(encoding="utf-8")
        for comp in (
            "AiMatchedRunbooksCard.vue",
            "AiRunsHistoryStrip.vue",
            "AiRunSuggestedTitleBar.vue",
            "AiRunInlineEditor.vue",
            "AiToolTraceList.vue",
            "AiRunFeedbackBar.vue",
        ):
            assert (REPO_ROOT / "web/src/components/bubusentry" / comp).is_file(), f"Missing components/{comp}"
            assert comp in ai_panel_src, f"AiDiagnosisPanel.vue must import {comp}"

        ai_runs_src = (REPO_ROOT / "web/src/views/bubusentry/aiops/runs.vue").read_text(encoding="utf-8")
        for comp in ("AiRunsEvalSummary.vue", "AiRunsTable.vue"):
            assert (REPO_ROOT / "web/src/views/bubusentry/aiops" / comp).is_file(), f"Missing aiops/{comp}"
            assert comp in ai_runs_src, f"aiops/runs.vue must import {comp}"

        wf_drawer_src = (
            REPO_ROOT / "web/src/views/bubusentry/workflows/WorkflowEditorDrawer.vue"
        ).read_text(encoding="utf-8")
        for comp in ("WorkflowStepPalette.vue", "WorkflowStepInspector.vue"):
            assert (REPO_ROOT / "web/src/views/bubusentry/workflows" / comp).is_file(), f"Missing workflows/{comp}"
            assert comp in wf_drawer_src, f"WorkflowEditorDrawer.vue must import {comp}"

        tag_tab_src = (
            REPO_ROOT / "web/src/views/bubusentry/enrichments/TagManagementTab.vue"
        ).read_text(encoding="utf-8")
        for comp in ("TagRenameDialog.vue", "TagBindAlertsDrawer.vue"):
            assert (REPO_ROOT / "web/src/views/bubusentry/enrichments" / comp).is_file(), f"Missing enrichments/{comp}"
            assert comp in tag_tab_src, f"TagManagementTab.vue must import {comp}"

        ci_workflow = REPO_ROOT / ".github/workflows/ci.yml"
        assert ci_workflow.is_file(), "Missing .github/workflows/ci.yml"
        ci_src = ci_workflow.read_text(encoding="utf-8")
        for marker in (
            "test_architecture_guardrails.py",
            "test_frontend_r4_behavior.mjs",
            "TEST_DB_ENGINE: postgres",
            "TEST_DB_ENGINE: mysql",
        ):
            assert marker in ci_src, f".github/workflows/ci.yml must enforce {marker}"
        # S187-R5: mysqld server args must never be placed in GitHub Actions `services.mysql.options` (docker create flags)
        assert "--character-set-server=" not in ci_src, (
            ".github/workflows/ci.yml must not pass --character-set-server in docker create options"
        )
        assert "--collation-server=" not in ci_src, (
            ".github/workflows/ci.yml must not pass --collation-server in docker create options"
        )

    def test_gate11_repo_wide_file_size_ratchet_never_increases(self):
        """AGENTS.md Rule 14: new `.vue`/`.py` files <= 1,000 lines; legacy monoliths shrink-only."""
        vue_regressions: list[str] = []
        for path in sorted((REPO_ROOT / "web/src").rglob("*.vue")):
            rel = path.relative_to(REPO_ROOT).as_posix()
            lines = len(path.read_text(encoding="utf-8").splitlines())
            if rel in AUDITED_FILE_LINE_EXEMPTIONS:
                limit = AUDITED_FILE_LINE_EXEMPTIONS[rel][0]
            else:
                limit = LEGACY_VUE_LINE_BASELINE.get(rel, MAX_DEFAULT_FILE_LINES)
            if lines > limit:
                vue_regressions.append(f"{rel}: {lines} > limit {limit}")

        assert vue_regressions == [], (
            "Vue file size gate violated (split first or register explicit audited exemption per AGENTS.md Rule 14): "
            f"{vue_regressions}"
        )

        py_regressions: list[str] = []
        for rel, path in iter_runtime_backend_py_files(include_plugins=True):
            lines = len(path.read_text(encoding="utf-8").splitlines())
            if rel in AUDITED_FILE_LINE_EXEMPTIONS:
                limit = AUDITED_FILE_LINE_EXEMPTIONS[rel][0]
            else:
                limit = LEGACY_PY_LINE_BASELINE.get(rel, MAX_DEFAULT_FILE_LINES)
            if lines > limit:
                py_regressions.append(f"{rel}: {lines} > limit {limit}")

        assert py_regressions == [], (
            "Backend Python file size gate violated (split first or register explicit audited exemption per AGENTS.md Rule 14): "
            f"{py_regressions}"
        )

        agents_src = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        assert "需求与交互讨论前置标杆调研" in agents_src
        assert "模块复杂度红线与先拆后堆" in agents_src
        assert (REPO_ROOT / ".agents/skills/bubusentry-product-benchmark/SKILL.md").is_file()
        assert (REPO_ROOT / ".agents/skills/bubusentry-frontend-modular/SKILL.md").is_file()
        assert (REPO_ROOT / ".agents/skills/bubusentry-backend-architecture/SKILL.md").is_file()


# =============================================================================
# Behavioral Regressions for Sprint 18.6-01 Debt Fixes
# =============================================================================
@pytest.mark.django_db
class TestSprint186DebtFixRegressions:
    def test_login_ip_analysis_disabled_by_default_and_zero_outbound_when_url_unset(self):
        from core.utils.request_util import get_ip_analysis

        with patch("core.utils.request_util.requests.get") as mock_get:
            # 1) Default settings: disabled & no URL -> zero outbound calls
            data = get_ip_analysis("8.8.8.8")
            assert data["country"] == ""
            mock_get.assert_not_called()

            # 2) Enabled flag without configured URL -> still zero outbound calls (no hardcoded domain!)
            with override_settings(ENABLE_LOGIN_ANALYSIS_LOG=True, BUBUSENTRY_IP_ANALYSIS_URL=""):
                data2 = get_ip_analysis("8.8.8.8")
                assert data2["country"] == ""
                mock_get.assert_not_called()

            # 3) Explicitly enabled + configured URL -> calls configured URL with explicit (connect, read) timeout
            fake_resp = MagicMock(status_code=200)
            fake_resp.json.return_value = {"code": 0, "data": {"country": "CN", "city": "Shanghai"}}
            mock_get.return_value = fake_resp
            with override_settings(
                ENABLE_LOGIN_ANALYSIS_LOG=True,
                BUBUSENTRY_IP_ANALYSIS_URL="https://geo.internal.example/v1/ip",
            ):
                data3 = get_ip_analysis("8.8.8.8")
                assert data3 == {"country": "CN", "city": "Shanghai"}
                mock_get.assert_called_once_with(
                    url="https://geo.internal.example/v1/ip",
                    params={"ip": "8.8.8.8"},
                    timeout=(3, 5),
                )

    def test_get_user_active_roles_excludes_disabled_and_reuses_prefetch_cache(self, django_assert_num_queries):
        from apps.workspace.org_resolver import (
            get_user_active_role_ids,
            get_user_active_role_names,
            get_user_active_roles,
        )
        from core.system.models import Role

        User = get_user_model()
        r_on = Role.objects.create(name="Active Ops", key="s186_active_ops", status=True)
        r_off = Role.objects.create(name="Disabled Ops", key="s186_disabled_ops", status=False)
        u = User.objects.create(username="s186_role_u", name="Role U", is_active=True)
        u.role.add(r_on, r_off)

        prefetched_u = User.objects.prefetch_related("role").get(pk=u.pk)
        with django_assert_num_queries(0):
            assert [r.id for r in get_user_active_roles(prefetched_u)] == [r_on.id]
            assert get_user_active_role_ids(prefetched_u) == {r_on.id}
            assert get_user_active_role_names(prefetched_u) == ["Active Ops"]

    def test_workspace_single_and_map_role_resolvers_strictly_agree(self):
        from types import SimpleNamespace
        from apps.workspace.grants import resolve_user_workspace_role, resolve_user_workspace_roles_map
        from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole
        from core.system.models import Dept, Role

        User = get_user_model()
        dept_root = Dept.objects.create(name="S186 Root", key="s186-root", status=True)
        dept_sub = Dept.objects.create(name="S186 Sub", key="s186-sub", parent=dept_root, status=True)
        role_on = Role.objects.create(name="S186 SRE", key="s186_sre", status=True)
        role_off = Role.objects.create(name="S186 Old", key="s186_old", status=False)

        ws1 = Workspace.objects.create(
            name="WS1",
            slug="s186-ws1",
            settings={
                "rbac_grants": [
                    {"subject_type": "role", "subject_id": role_on.id, "role_code": WorkspaceRole.ADMIN},
                    {"subject_type": "role", "subject_id": role_off.id, "role_code": WorkspaceRole.ADMIN},
                ]
            },
        )
        ws2 = Workspace.objects.create(
            name="WS2",
            slug="s186-ws2",
            settings={
                "rbac_grants": [
                    {
                        "subject_type": "dept",
                        "subject_id": dept_root.id,
                        "role_code": WorkspaceRole.MEMBER,
                        "include_children": True,
                    }
                ]
            },
        )
        ws3 = Workspace.objects.create(name="WS3", slug="s186-ws3")

        u = User.objects.create(username="s186_ws_u", name="WS U", is_active=True, dept=dept_sub)
        u.role.add(role_on, role_off)
        WorkspaceMember.objects.create(workspace=ws1, user=u, role_code=WorkspaceRole.VIEWER)

        roles_map = resolve_user_workspace_roles_map(u)
        for ws in (ws1, ws2, ws3):
            expected = roles_map.get(ws.id, {}).get("role_code")
            assert resolve_user_workspace_role(u, ws.id) == expected
        assert roles_map[ws1.id] == {"role_code": WorkspaceRole.ADMIN, "source": "rbac_role"}
        assert roles_map[ws2.id] == {"role_code": WorkspaceRole.MEMBER, "source": "rbac_dept"}
        assert ws3.id not in roles_map

        # Disable dept_root -> ws2 grant immediately vanishes in BOTH resolvers
        dept_root.status = False
        dept_root.save()
        roles_map_after = resolve_user_workspace_roles_map(u)
        for ws in (ws1, ws2, ws3):
            expected = roles_map_after.get(ws.id, {}).get("role_code")
            assert resolve_user_workspace_role(u, ws.id) == expected
        assert ws2.id not in roles_map_after

        # Workspace API key user: only its own workspace matches
        ak_user = SimpleNamespace(
            is_authenticated=True,
            is_active=True,
            is_superuser=True,
            _bubusentry_api_key=SimpleNamespace(workspace_id=ws2.id, workspace_role=WorkspaceRole.MEMBER, is_active=True),
        )
        ak_map = resolve_user_workspace_roles_map(ak_user)
        assert ak_map == {ws2.id: {"role_code": WorkspaceRole.MEMBER, "source": "api_key"}}
        assert resolve_user_workspace_role(ak_user, ws2.id) == WorkspaceRole.MEMBER
        assert resolve_user_workspace_role(ak_user, ws1.id) is None

    def test_alert_batch_close_reconciles_inhibited_alerts_via_unified_command(self):
        from django.utils import timezone
        from apps.alerts.commands import batch_close_alerts
        from apps.alerts.models import Alert, AlertHandlingStatus, InhibitRule
        from apps.integrations.models import Integration
        from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

        User = get_user_model()
        ws = Workspace.objects.create(name="S186 Cmd WS", slug="s186-cmd-ws")
        actor = User.objects.create(username="s186_cmd_admin", name="Cmd Admin", is_active=True)
        WorkspaceMember.objects.create(workspace=ws, user=actor, role_code=WorkspaceRole.ADMIN)
        integ = Integration.objects.create(workspace=ws, name="Cmd Prom", adapter_type="prometheus")
        rule = InhibitRule.objects.create(
            workspace=ws,
            name="Host Down Inhibits App",
            source_matchers=[{"key": "alertname", "op": "=", "value": "HostDown"}],
            target_matchers=[{"key": "alertname", "op": "=", "value": "AppDown"}],
            equal_labels=["host"],
        )
        now = timezone.now()
        src = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="s186-src",
            title="HostDown",
            severity="P0",
            host="node-1",
            labels_json={"alertname": "HostDown", "host": "node-1"},
            first_fired_at=now,
            last_fired_at=now,
        )
        tgt = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="s186-tgt",
            title="AppDown",
            severity="P1",
            host="node-1",
            labels_json={"alertname": "AppDown", "host": "node-1"},
            is_inhibited=True,
            inhibited_by_rule=rule,
            inhibited_by_alert=src,
            first_fired_at=now,
            last_fired_at=now,
        )

        res = batch_close_alerts([src], actor=actor, comment="确认主机已恢复并批量关闭", workspace_id=ws.id)
        assert res["closed_count"] == 1
        src.refresh_from_db()
        tgt.refresh_from_db()
        assert src.handling_status == AlertHandlingStatus.CLOSED
        assert tgt.is_inhibited is False
        assert tgt.inhibited_by_alert_id is None

    def test_workflow_set_severity_and_labels_use_command_services_and_sync_indexes(self):
        from django.utils import timezone
        from apps.alerts.commands import add_alert_labels, set_alert_severity
        from apps.alerts.models import Alert, AlertLabel
        from apps.incidents.commands import create_manual_incident, set_incident_labels, update_incident_details
        from apps.incidents.models import IncidentLabel
        from apps.integrations.models import Integration
        from apps.workspace.models import Workspace

        User = get_user_model()
        ws = Workspace.objects.create(name="S186 WF WS", slug="s186-wf-ws")
        actor = User.objects.create(username="s186_wf_u", name="WF U", is_active=True)
        integ = Integration.objects.create(workspace=ws, name="WF Prom", adapter_type="prometheus")
        now = timezone.now()
        alert = Alert.objects.create(
            workspace=ws,
            integration=integ,
            fingerprint="s186-wf-alert",
            title="High CPU",
            severity="P3",
            first_fired_at=now,
            last_fired_at=now,
        )
        set_alert_severity(alert, severity="P1", broadcast=False)
        add_alert_labels(alert, labels={"tier": "core"}, actor=actor, record_log=False, broadcast=False)
        alert.refresh_from_db()
        assert alert.severity == "P1"
        assert alert.labels_json["tier"] == "core"
        assert AlertLabel.objects.filter(alert=alert, label_key="tier", label_value="core").exists()

        inc = create_manual_incident(workspace_id=ws.id, actor=actor, title="WF Incident", severity="P2")
        update_incident_details(inc, actor=None, severity="P0", source_label="workflow", record_timeline=False, broadcast=False)
        set_incident_labels(inc, labels={"domain": "payments"}, broadcast=False)
        inc.refresh_from_db()
        assert inc.severity == "P0"
        assert inc.labels_json["domain"] == "payments"
        assert IncidentLabel.objects.filter(incident=inc, label_key="domain", label_value="payments").exists()

    def test_builtin_plugin_metadata_has_complete_bilingual_i18n_coverage(self):
        """
        Every built-in plugin across all 6 families (plus shared auth modes, outbound events,
        API key scopes, and built-in SRE agent tools) must have explicit zh-cn & en entries in
        web/src/i18n/pages/bubusentry/plugins/{zh-cn,en}.ts so English mode never leaks Chinese.
        """
        from apps.aiops.plugins.registry import ai_provider_registry
        from apps.aiops.views import AiOpsCatalogView
        from apps.enrichments.cmdb_plugins.registry import cmdb_plugin_registry
        from apps.identity.plugins.registry import identity_plugin_registry
        from apps.integrations.adapters.registry import adapter_registry
        from apps.notifications.plugins.registry import channel_plugin_registry
        from apps.openplatform.plugins.registry import outbound_plugin_registry
        from apps.openplatform.views import API_KEY_SCOPES, OUTBOUND_EVENT_TYPES
        from rest_framework.test import APIRequestFactory

        zh_src = (REPO_ROOT / "web/src/i18n/pages/bubusentry/plugins/zh-cn.ts").read_text(encoding="utf-8")
        en_src = (REPO_ROOT / "web/src/i18n/pages/bubusentry/plugins/en.ts").read_text(encoding="utf-8")

        def assert_key_present(key: str, context: str):
            needle_plain = f"{key}:"
            needle_quoted = f"'{key}':"
            assert needle_plain in zh_src or needle_quoted in zh_src, f"Missing zh-cn plugin i18n key {key!r} ({context})"
            assert needle_plain in en_src or needle_quoted in en_src, f"Missing en plugin i18n key {key!r} ({context})"

        # 1. All 6 built-in plugin families
        for meta in adapter_registry.list_metadata():
            if meta.get("source") == "builtin":
                assert_key_present(meta["adapter_type"], "integrations")
                for am in meta.get("auth_modes") or []:
                    if am.get("builtin"):
                        assert_key_present(am["key"], "integrations.auth_modes")

        for manifest in channel_plugin_registry.list_manifests():
            d = manifest.to_dict() if hasattr(manifest, "to_dict") else manifest
            assert_key_present(d["channel_type"], "notifications")
            for field in d.get("config_schema") or []:
                assert_key_present(field["key"], f"notifications.{d['channel_type']}.fields")

        for meta in ai_provider_registry.list_metadata():
            if meta.get("source") == "builtin":
                assert_key_present(meta["plugin_type"], "aiops")
                for field in meta.get("config_schema") or []:
                    assert_key_present(field["key"], f"aiops.{meta['plugin_type']}.fields")

        for meta in cmdb_plugin_registry.list_metadata():
            assert_key_present(meta["plugin_type"], "cmdb")
            for field in meta.get("config_schema") or []:
                assert_key_present(field["key"], f"cmdb.{meta['plugin_type']}.fields")

        for meta in identity_plugin_registry.list_plugins():
            assert_key_present(meta["plugin_type"], "identity")
            for field in meta.get("config_schema") or []:
                assert_key_present(field["key"], f"identity.{meta['plugin_type']}.fields")

        for meta in outbound_plugin_registry.list_metadata():
            assert_key_present(meta["plugin_type"], "openplatform")
            for field in meta.get("config_schema") or []:
                assert_key_present(field["key"], f"openplatform.{meta['plugin_type']}.fields")

        # 2. OpenPlatform outbound events & API key scopes
        for ev in OUTBOUND_EVENT_TYPES:
            assert_key_present(ev["code"].replace(".", "_"), "outboundEvents")
        for sc in API_KEY_SCOPES:
            assert_key_present(sc["code"].replace(":", "_"), "apiKeyScopes")

        # 3. AIOps built-in read-only agent tools
        factory = APIRequestFactory()
        req = factory.get("/")
        req.user = get_user_model()(username="guard_audit", is_superuser=True, is_active=True)
        resp = AiOpsCatalogView.as_view()(req)
        for tool in resp.data.get("builtin_agent_tools") or []:
            assert_key_present(tool["name"], "aiopsBuiltinTools")

        # 4. Zero CJK characters anywhere in plugins/en.ts
        assert not re.search(r"[\u4e00-\u9fff]", en_src), "plugins/en.ts must contain zero CJK characters"
