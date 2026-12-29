"""
Inbound Alert Adapter Pluginization Contract & Extensibility Suite (IN-01 ~ IN-04, AGENTS.md Rule 11).

Covers:
  - IN-01 / IN-01a / IN-01b:
      * Single-file drop-in, multi-file package directory with relative imports (`from .impl import ...`)
        and nested submodules (both auto-discovery of re-exported classes and explicit `register(registry)`),
      * Python `entry_points` (class & factory), broken-plugin fault isolation, `reload()` refresh,
      * Atomic staging & rollback when `register(registry)`, auto-discovery, or `entry_point` fails mid-way
        (including sibling `aiops` / `identity` / `cmdb` registries),
      * Unloaded/missing plugin handling: Dry-Run & ingest return 503 (never 500), safe disable returns 200,
        re-enable while missing returns 400, restoring plugin allows re-enable 200.
  - IN-02 / IN-02a / IN-02b:
      * Metadata-driven `auth_modes` + `config_schema` + multi-field credentials, Fernet `enc::` encryption,
        masked API output for Admin & VIEWER, edit preservation (`""` / `"****"`), explicit clear via
        `clear_auth_config_keys`, fail-closed rejection of unknown/unsupported auth modes (API & runtime ingest),
      * Strict config isolation across adapters & auth modes (switching Alpha password `code` -> Beta text `code`
        returns 400 with zero plaintext leakage and original record unchanged),
      * Backend capability enforcement (`webhook_ingest` / `dry_run`) and mandatory explicit `adapter_type` on POST.
  - IN-03 / IN-04a:
      * Unified sanitized, case-insensitive HTTP header contract shared by Dry-Run & real ingest (matching title
        and fingerprint while scrubbing sensitive headers in both paths),
      * Static architecture guard (zero vendor branching, zero `'prometheus'` defaults, zero misleading '热挂载').
  - IN-04 / IN-04b:
      * Registry- & capability-driven public contract loop covering ALL registered adapters (built-ins + external
        drop-in / runtime plugins: `token_header`, `token_query`, `hmac_sha256`, `none`, custom multi-field auth,
        and single-capability adapters) without vendor branching, whitelists, or skipping.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
import shutil
import time
from urllib.parse import urlencode
from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

from apps.alerts.models import Alert, RawEvent, RawEventStatus
from apps.integrations.adapters import BaseAlertAdapter, adapter_registry
from apps.integrations.adapters.base import builtin_auth_mode_spec
from apps.integrations.adapters.webhook import GenericWebhookAdapter
from apps.integrations.models import Integration


def _write_ninth_package_plugin(base_dir: Path, pkg_name: str = "ninth_signal_pack", display_suffix: str = "v1") -> Path:
    """
    Create a realistic multi-file drop-in package plugin using relative imports and a nested helper submodule.
    Delivers ONLY the plugin package and its own sample payload — zero edits to core/engine/UI/tests.
    """
    pkg = base_dir / pkg_name
    helpers = pkg / "helpers"
    helpers.mkdir(parents=True, exist_ok=True)
    (helpers / "__init__.py").write_text("", encoding="utf-8")
    (helpers / "normalizer.py").write_text(
        """
def unwrap_signals(payload, headers=None):
    hdr_env = (headers or {}).get("x-signal-env") or "prod"
    if isinstance(payload, dict) and isinstance(payload.get("signals"), list):
        out = []
        for item in payload["signals"]:
            if isinstance(item, dict):
                copy_item = dict(item)
                copy_item.setdefault("env_from_header", hdr_env)
                out.append(copy_item)
        return out
    return [payload] if isinstance(payload, dict) else []
""",
        encoding="utf-8",
    )
    (pkg / "impl.py").write_text(
        f"""
from apps.integrations.adapters.base import BaseAlertAdapter
from .helpers.normalizer import unwrap_signals


class NinthSignalAdapter(BaseAlertAdapter):
    adapter_type = "ninth_signal"
    display_name = "Ninth Signal Monitor ({display_suffix})"
    description = "独立目录包交付的第九个告警接入源测试插件（支持相对导入与请求头拆包）。"
    category = "扩展监控"
    icon_key = "shield"
    accent_color = "#0F766E"
    version = "1.0.0"
    capabilities = ("webhook_ingest", "dry_run", "batch_split")

    def sample_headers(self):
        return {{"x-signal-env": "prod"}}

    def split_events(self, payload, headers=None):
        return unwrap_signals(payload, headers)

    def default_mapping(self):
        return {{
            "fields": {{
                "title": "name",
                "description": "detail",
                "host": "node",
                "severity": "level",
                "status": "state",
            }},
            "label_mappings": {{
                "service": "service",
                "env": "env_from_header",
                "signal_id": "signal_id",
            }},
            "severity_map": {{"urgent": "P0", "high": "P1", "warn": "P2"}},
            "status_map": {{"open": "firing", "closed": "resolved"}},
            "dedup_key_fields": ["service", "signal_id"],
        }}

    def sample_payload(self):
        return {{
            "signals": [
                {{
                    "signal_id": "sig-001",
                    "name": "Ninth Signal CPU Saturation",
                    "detail": "CPU reached 99% on node-09",
                    "node": "node-09.internal",
                    "service": "billing-engine",
                    "level": "urgent",
                    "state": "open",
                }},
                {{
                    "signal_id": "sig-002",
                    "name": "Ninth Signal Latency Recovered",
                    "detail": "P99 latency back to normal",
                    "node": "node-10.internal",
                    "service": "billing-engine",
                    "level": "warn",
                    "state": "closed",
                }},
            ]
        }}
""",
        encoding="utf-8",
    )
    (pkg / "__init__.py").write_text(
        "from .impl import NinthSignalAdapter\n__all__ = ['NinthSignalAdapter']\n",
        encoding="utf-8",
    )
    return pkg


def _sign_vault_payload(body_bytes: bytes, app_id: str, signing_key: str, ts: int, sig_version: str = "v2") -> str:
    msg = f"{sig_version}:{app_id}:{ts}:".encode("utf-8") + body_bytes
    return hmac.new(signing_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()


class VaultSigMonitorAdapter(BaseAlertAdapter):
    """
    Test-only adapter proving IN-02 & IN-04b extensibility with:
      - Custom multi-field auth mode `vault_hmac_ts` (app_id + encrypted signing_key + optional secondary_token
        + sig_version select + max_skew_seconds number), requiring NO platform shared secret
      - Reusable built-in `token_header` mode
      - Explicit refusal of `none` auth mode (fail-closed)
      - Custom sensitive header scrubbing (`X-Vault-Signature`, `X-Vault-Secondary`)
      - Plugin-supplied contract test sample auth config & request builder (`sample_auth_config`,
        `build_contract_ingest_request`) so it participates directly in the shared public contract loop.
    """

    adapter_type = "vault_sig_monitor"
    display_name = "VaultSig 签名监控"
    description = "带多字段加密凭证与自定义时间戳 HMAC 签名的测试插件。"
    category = "安全监控"
    icon_key = "shield"
    accent_color = "#7C3AED"
    version = "2.1.0"
    source = "runtime"
    capabilities = ("webhook_ingest", "dry_run", "custom_auth")
    default_auth_mode = "vault_hmac_ts"

    def supported_auth_modes(self):
        return [
            {
                "key": "vault_hmac_ts",
                "label": "VaultSig 时间戳签名 (X-Vault-Signature)",
                "description": "使用 App ID、Signing Key 与 X-Vault-Timestamp 校验 HMAC-SHA256 签名。",
                "requires_secret": False,
                "builtin": False,
                "config_fields": [
                    {
                        "key": "app_id",
                        "label": "App ID",
                        "field_type": "text",
                        "required": True,
                        "placeholder": "vault-app-01",
                    },
                    {
                        "key": "signing_key",
                        "label": "Signing Key",
                        "field_type": "password",
                        "required": True,
                        "sensitive": True,
                        "placeholder": "输入签名密钥",
                    },
                    {
                        "key": "secondary_token",
                        "label": "备用校验口令（可选）",
                        "field_type": "password",
                        "required": False,
                        "sensitive": True,
                        "placeholder": "可选二次口令",
                    },
                    {
                        "key": "sig_version",
                        "label": "签名版本",
                        "field_type": "select",
                        "required": True,
                        "default": "v2",
                        "options": [
                            {"label": "v1", "value": "v1"},
                            {"label": "v2", "value": "v2"},
                        ],
                    },
                    {
                        "key": "max_skew_seconds",
                        "label": "最大时间偏移(秒)",
                        "field_type": "number",
                        "required": False,
                        "default": 300,
                        "min": 10,
                        "max": 3600,
                    },
                ],
            },
            builtin_auth_mode_spec("token_header"),
        ]

    def sensitive_header_names(self):
        return {"x-vault-signature", "x-vault-secondary"}

    def sample_auth_config(self, auth_mode: str):
        if auth_mode == "vault_hmac_ts":
            return {
                "app_id": "vault-contract-app",
                "signing_key": "vault-contract-signing-key-999",
                "secondary_token": "vault-contract-sec-888",
                "sig_version": "v2",
                "max_skew_seconds": 300,
            }
        return super().sample_auth_config(auth_mode)

    def build_contract_ingest_request(
        self,
        *,
        auth_mode: str,
        payload,
        body_bytes: bytes,
        raw_secret: str,
        auth_config: dict,
        valid: bool,
    ):
        if auth_mode == "vault_hmac_ts":
            ts = int(time.time())
            app_id = str(auth_config.get("app_id") or "")
            sig_key = str(auth_config.get("signing_key") or "")
            sec_tok = str(auth_config.get("secondary_token") or "")
            ver = str(auth_config.get("sig_version") or "v2")
            sig = _sign_vault_payload(body_bytes, app_id, sig_key, ts, ver) if valid else "deadbeef-bad-sig"
            hdrs = {
                "X-Vault-App-Id": app_id,
                "X-Vault-Timestamp": str(ts),
                "X-Vault-Signature": sig,
            }
            if sec_tok:
                hdrs["X-Vault-Secondary"] = sec_tok if valid else "wrong-secondary"
            return {"headers": hdrs}
        return super().build_contract_ingest_request(
            auth_mode=auth_mode,
            payload=payload,
            body_bytes=body_bytes,
            raw_secret=raw_secret,
            auth_config=auth_config,
            valid=valid,
        )

    def verify_custom_auth(self, request, integration, raw_secret, auth_config):
        if integration.auth_mode != "vault_hmac_ts":
            return False
        app_id = str(auth_config.get("app_id") or "")
        signing_key = str(auth_config.get("signing_key") or "")
        secondary_token = str(auth_config.get("secondary_token") or "")
        sig_version = str(auth_config.get("sig_version") or "v2")
        max_skew = int(auth_config.get("max_skew_seconds") or 300)
        if not app_id or not signing_key:
            return False

        req_app = request.headers.get("X-Vault-App-Id") or ""
        req_ts = request.headers.get("X-Vault-Timestamp") or ""
        req_sig = request.headers.get("X-Vault-Signature") or ""
        if req_app != app_id or not req_ts.isdigit() or not req_sig:
            return False
        if abs(int(time.time()) - int(req_ts)) > max_skew:
            return False
        if secondary_token and not hmac.compare_digest(
            request.headers.get("X-Vault-Secondary") or "", secondary_token
        ):
            return False

        msg = f"{sig_version}:{app_id}:{req_ts}:".encode("utf-8") + (request.body or b"")
        expected = hmac.new(signing_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
        return hmac.compare_digest(req_sig, expected)

    def split_events(self, payload, headers=None):
        if isinstance(payload, dict) and isinstance(payload.get("alerts"), list):
            return [a for a in payload["alerts"] if isinstance(a, dict)]
        return [payload] if isinstance(payload, dict) else []

    def default_mapping(self):
        return {
            "fields": {
                "title": "summary",
                "description": "detail",
                "host": "asset",
                "severity": "prio",
                "status": "state",
            },
            "severity_map": {"crit": "P0", "high": "P1"},
            "status_map": {"firing": "firing", "resolved": "resolved"},
        }

    def sample_payload(self):
        return {
            "alerts": [
                {
                    "summary": "VaultSig Unauthorized Root Access",
                    "detail": "Blocked repeated SSH brute-force",
                    "asset": "bastion-01",
                    "prio": "crit",
                    "state": "firing",
                }
            ]
        }


class _FakeEntryPoint:
    def __init__(self, name: str, loader):
        self.name = name
        self._loader = loader

    def load(self):
        return self._loader()


def _send_contract_ingest(
    anon_client: APIClient,
    base_url: str,
    body_bytes: bytes,
    sample_headers: dict[str, str],
    auth_req: dict,
):
    query = auth_req.get("query_params") or {}
    url = f"{base_url}?{urlencode(query)}" if query else base_url
    merged_headers = dict(sample_headers or {})
    merged_headers.update(auth_req.get("headers") or {})
    wsgi_headers = {
        f"HTTP_{hk.upper().replace('-', '_')}": str(hv)
        for hk, hv in merged_headers.items()
    }
    return anon_client.post(url, data=body_bytes, content_type="application/json", **wsgi_headers)


def _run_public_contract_for_all_registered(admin_client: APIClient) -> list[str]:
    """
    Capability- and auth-declaration-driven public contract verifier (IN-04 / IN-04b).
    Iterates EVERY adapter currently registered in `adapter_registry` with ZERO vendor branching,
    ZERO whitelists, and ZERO skipping.
    """
    cat_resp = admin_client.get("/api/v1/integrations/adapters/")
    assert cat_resp.status_code == 200
    catalog = cat_resp.data["adapters"]
    registered_by_type = {a.adapter_type: a for a in adapter_registry.list_all()}
    assert {p["adapter_type"] for p in catalog} == set(registered_by_type.keys())

    verified_types: list[str] = []
    for plugin_meta in catalog:
        key = plugin_meta["adapter_type"]
        adapter = registered_by_type[key]
        capabilities = set(plugin_meta.get("capabilities") or [])
        declared_modes = plugin_meta.get("auth_modes") or []
        assert len(declared_modes) >= 1, key

        payload = plugin_meta["sample_payload"]
        sample_headers = plugin_meta.get("sample_headers") or {}
        body_bytes = json.dumps(payload).encode("utf-8")

        for mode_spec in declared_modes:
            chosen_mode = mode_spec["key"]
            sample_auth_cfg = adapter.sample_auth_config(chosen_mode)

            created = admin_client.post(
                "/api/v1/integrations/",
                {
                    "name": f"Contract-{key}-{chosen_mode}",
                    "adapter_type": key,
                    "auth_mode": chosen_mode,
                    "auth_config": sample_auth_cfg,
                    "rate_limit_rpm": 120,
                },
                format="json",
            )
            assert created.status_code == 201, (key, chosen_mode, created.data)
            integ_data = created.data
            integ_id = integ_data["id"]

            # Edit lifecycle check (must preserve credentials and update non-auth fields cleanly)
            edited = admin_client.patch(
                f"/api/v1/integrations/{integ_id}/",
                {"description": f"edited-{key}-{chosen_mode}", "rate_limit_rpm": 240},
                format="json",
            )
            assert edited.status_code == 200, (key, chosen_mode, edited.data)
            assert edited.data["rate_limit_rpm"] == 240

            # 1. Dry-Run capability check
            dry = admin_client.post(
                f"/api/v1/integrations/{integ_id}/dry-run/",
                {"payload": payload, "headers": sample_headers},
                format="json",
            )
            if "dry_run" in capabilities:
                assert dry.status_code == 200, (key, chosen_mode, dry.data)
                assert dry.data["split_count"] >= 1, (key, chosen_mode)
                assert len(dry.data["events"]) == dry.data["split_count"], (key, chosen_mode)
            else:
                assert 400 <= dry.status_code < 500, (key, chosen_mode, dry.status_code)

            # 2. Webhook Ingest capability & declared auth check
            ingest_url = f"/api/v1/ingest/{integ_data['integration_key']}/"
            anon = APIClient()

            if "webhook_ingest" not in capabilities:
                pos_req = adapter.build_contract_ingest_request(
                    auth_mode=chosen_mode,
                    payload=payload,
                    body_bytes=body_bytes,
                    raw_secret=integ_data.get("plain_secret") or "",
                    auth_config=sample_auth_cfg,
                    valid=True,
                ) or {}
                blocked = _send_contract_ingest(anon, ingest_url, body_bytes, sample_headers, pos_req)
                assert 400 <= blocked.status_code < 500, (key, chosen_mode, blocked.status_code)
                assert not RawEvent.objects.filter(integration_id=integ_id).exists(), (key, chosen_mode)
                continue

            # Negative auth check (when auth_mode enforces authentication)
            neg_req = adapter.build_contract_ingest_request(
                auth_mode=chosen_mode,
                payload=payload,
                body_bytes=body_bytes,
                raw_secret=integ_data.get("plain_secret") or "",
                auth_config=sample_auth_cfg,
                valid=False,
            )
            if neg_req is not None:
                bad = _send_contract_ingest(anon, ingest_url, body_bytes, sample_headers, neg_req)
                assert bad.status_code == 401, (key, chosen_mode, bad.status_code)
                assert not RawEvent.objects.filter(integration_id=integ_id).exists(), (key, chosen_mode)

            # Positive auth check -> 202 + Celery eager processing -> RawEvent done + Alert persisted
            pos_req = adapter.build_contract_ingest_request(
                auth_mode=chosen_mode,
                payload=payload,
                body_bytes=body_bytes,
                raw_secret=integ_data.get("plain_secret") or "",
                auth_config=sample_auth_cfg,
                valid=True,
            )
            assert pos_req is not None, (key, chosen_mode)
            ok = _send_contract_ingest(anon, ingest_url, body_bytes, sample_headers, pos_req)
            assert ok.status_code == 202, (key, chosen_mode, ok.status_code, ok.data)

            raw_ev = RawEvent.objects.get(pk=ok.data["event_id"])
            assert raw_ev.process_status == RawEventStatus.DONE, (key, chosen_mode, raw_ev.error_msg)
            assert raw_ev.event_count >= 1, (key, chosen_mode)

            alerts_by_fp = {
                a.fingerprint: a for a in Alert.objects.filter(integration_id=integ_id)
            }
            if "dry_run" in capabilities:
                assert raw_ev.event_count == dry.data["split_count"], (key, chosen_mode)
                assert len(raw_ev.normalized_events) == len(dry.data["events"]), (key, chosen_mode)
                for dry_item, persisted_norm in zip(dry.data["events"], raw_ev.normalized_events, strict=True):
                    dry_norm = dry_item["normalized"]
                    for field in ("title", "severity", "status", "fingerprint"):
                        assert dry_norm[field] == persisted_norm[field], (
                            key,
                            chosen_mode,
                            field,
                            dry_norm,
                            persisted_norm,
                        )

            for persisted_norm in raw_ev.normalized_events:
                fp = persisted_norm["fingerprint"]
                assert fp in alerts_by_fp, (key, chosen_mode, fp, list(alerts_by_fp.keys()))
                alert_row = alerts_by_fp[fp]
                assert alert_row.title == persisted_norm["title"], (key, chosen_mode)
                assert alert_row.severity == persisted_norm["severity"], (key, chosen_mode)
                assert alert_row.status == persisted_norm["status"], (key, chosen_mode)

        verified_types.append(key)

    return verified_types


@pytest.mark.django_db
class TestIN01DropinPackageEntryPointsAndFaultIsolation:
    def test_package_relative_imports_register_hook_fault_isolation_and_reload(self, tmp_path, settings):
        """
        IN-01:
          - Single-file drop-in (auto-discovery + explicit `register(registry)`)
          - Multi-file package directory with relative imports (`from .impl import ...`) & nested submodule
            for BOTH auto-discovery (re-exported class) AND explicit `register(registry)`
          - Broken `.py` file & broken package are isolated without breaking other adapters
          - Newly dropped plugin is invisible before `reload()`, visible after `reload()`,
            and submodule edits take effect on subsequent `reload()`.
        """
        original_dir = getattr(settings, "BUBUSENTRY_ADAPTER_PLUGINS_DIR", "")
        settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = str(tmp_path)
        try:
            adapter_registry.reload()
            assert adapter_registry.get_or_none("ninth_signal") is None

            # 1. Drop a package with relative imports & nested helper (auto-discovery via re-export)
            _write_ninth_package_plugin(tmp_path, "ninth_signal_pack", display_suffix="v1")
            # Not visible until reload (explicit non-hot-reload behavior)
            assert adapter_registry.get_or_none("ninth_signal") is None

            # 2. Drop a package using explicit `register(registry)` hook + relative import
            reg_pkg = tmp_path / "hook_pack"
            reg_pkg.mkdir()
            (reg_pkg / "adapter_impl.py").write_text(
                """
from apps.integrations.adapters.base import BaseAlertAdapter

class HookPackAdapter(BaseAlertAdapter):
    adapter_type = "hook_pack_src"
    display_name = "Hook Pack Source"
    def split_events(self, payload, headers=None):
        return [payload] if isinstance(payload, dict) else []
    def default_mapping(self):
        return {"fields": {"title": "t", "severity": "s", "status": "st"}}
    def sample_payload(self):
        return {"t": "hook alert", "s": "P1", "st": "firing"}
""",
                encoding="utf-8",
            )
            (reg_pkg / "__init__.py").write_text(
                """
from .adapter_impl import HookPackAdapter

def register(registry):
    registry.register(HookPackAdapter())
""",
                encoding="utf-8",
            )

            # 3. Drop a single-file plugin using explicit `register(registry)`
            (tmp_path / "single_hook.py").write_text(
                """
from apps.integrations.adapters.base import BaseAlertAdapter

class SingleFileHookAdapter(BaseAlertAdapter):
    adapter_type = "single_hook_src"
    display_name = "Single Hook Source"
    def split_events(self, payload, headers=None):
        return [payload] if isinstance(payload, dict) else []
    def default_mapping(self):
        return {"fields": {"title": "title"}}
    def sample_payload(self):
        return {"title": "single hook alert"}

def register(registry):
    registry.register(SingleFileHookAdapter())
""",
                encoding="utf-8",
            )

            # 4. Drop broken plugins (syntax error file + bad relative import package) to verify fault isolation
            (tmp_path / "broken_syntax.py").write_text("def oops(:\n  pass\n", encoding="utf-8")
            broken_pkg = tmp_path / "broken_pkg"
            broken_pkg.mkdir()
            (broken_pkg / "__init__.py").write_text("from .nonexistent_submod import Missing\n", encoding="utf-8")

            adapter_registry.reload()

            ninth = adapter_registry.get_or_none("ninth_signal")
            hook_pack = adapter_registry.get_or_none("hook_pack_src")
            single_hook = adapter_registry.get_or_none("single_hook_src")
            assert ninth is not None and ninth.source == "dropin"
            assert ninth.display_name == "Ninth Signal Monitor (v1)"
            assert hook_pack is not None and hook_pack.source == "dropin"
            assert single_hook is not None and single_hook.source == "dropin"
            assert adapter_registry.get_or_none("webhook") is not None

            # 5. Update submodule inside package and verify `reload()` picks up fresh code
            _write_ninth_package_plugin(tmp_path, "ninth_signal_pack", display_suffix="v2-reloaded")
            adapter_registry.reload()
            ninth_v2 = adapter_registry.get_or_none("ninth_signal")
            assert ninth_v2 is not None and ninth_v2.display_name == "Ninth Signal Monitor (v2-reloaded)"
        finally:
            settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = original_dir
            adapter_registry.reload()

    def test_partial_registration_rolls_back_across_hook_autodiscovery_and_entry_points(self, tmp_path, settings):
        """
        IN-01a: Mid-way failure in `register(registry)`, multi-class auto-discovery, or `entry_points`
        must atomically roll back every partial registration from that failed extension unit.
        """
        original_dir = getattr(settings, "BUBUSENTRY_ADAPTER_PLUGINS_DIR", "")
        settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = str(tmp_path)
        try:
            # 1. Explicit `register(registry)` registers one adapter then raises
            (tmp_path / "partial_hook.py").write_text(
                """
from apps.integrations.adapters.webhook import GenericWebhookAdapter

class PartialHookA(GenericWebhookAdapter):
    adapter_type = "partial_hook_a"

def register(registry):
    registry.register(PartialHookA())
    raise ValueError("simulated incomplete hook init")
""",
                encoding="utf-8",
            )

            # 2. Auto-discovery file with 2 classes where the 2nd raises during __init__
            (tmp_path / "partial_auto.py").write_text(
                """
from apps.integrations.adapters.webhook import GenericWebhookAdapter

class AAAFirstGood(GenericWebhookAdapter):
    adapter_type = "partial_auto_first"

class ZZZSecondBoom(GenericWebhookAdapter):
    adapter_type = "partial_auto_second"
    def __init__(self):
        raise RuntimeError("second class failed init")
""",
                encoding="utf-8",
            )

            # 3. Direct global registry mutation inside entry_point factory followed by failure
            class EpPartialA(GenericWebhookAdapter):
                adapter_type = "ep_partial_a"

            def _partial_ep_factory():
                adapter_registry.register(EpPartialA(), source="entry_point")
                raise RuntimeError("entry_point failed halfway")

            fake_eps = [_FakeEntryPoint("partial_ep", _partial_ep_factory)]

            with patch("apps.integrations.adapters.registry.entry_points", return_value=fake_eps):
                adapter_registry.reload()

            assert adapter_registry.get_or_none("partial_hook_a") is None
            assert adapter_registry.get_or_none("partial_auto_first") is None
            assert adapter_registry.get_or_none("partial_auto_second") is None
            assert adapter_registry.get_or_none("ep_partial_a") is None
            assert adapter_registry.get_or_none("webhook") is not None
        finally:
            settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = original_dir
            adapter_registry.reload()

    def test_entry_points_class_factory_and_fault_isolation(self):
        """IN-01: Verify entry_points discovery supports class, factory function, and isolates failures."""

        class EpClassAdapter(BaseAlertAdapter):
            adapter_type = "ep_class_src"
            display_name = "EP Class Source"

            def split_events(self, payload, headers=None):
                return [payload] if isinstance(payload, dict) else []

            def default_mapping(self):
                return {"fields": {"title": "title"}}

            def sample_payload(self):
                return {"title": "ep class"}

        class EpFactoryAdapter(BaseAlertAdapter):
            adapter_type = "ep_factory_src"
            display_name = "EP Factory Source"

            def split_events(self, payload, headers=None):
                return [payload] if isinstance(payload, dict) else []

            def default_mapping(self):
                return {"fields": {"title": "title"}}

            def sample_payload(self):
                return {"title": "ep factory"}

        def _broken_loader():
            raise RuntimeError("boom entry point")

        fake_eps = [
            _FakeEntryPoint("broken_ep", _broken_loader),
            _FakeEntryPoint("ep_cls", lambda: EpClassAdapter),
            _FakeEntryPoint("ep_fn", lambda: (lambda: EpFactoryAdapter())),
        ]

        try:
            with patch("apps.integrations.adapters.registry.entry_points", return_value=fake_eps):
                adapter_registry.reload()

            c_ad = adapter_registry.get_or_none("ep_class_src")
            f_ad = adapter_registry.get_or_none("ep_factory_src")
            assert c_ad is not None and c_ad.source == "entry_point"
            assert f_ad is not None and f_ad.source == "entry_point"
            assert adapter_registry.get_or_none("webhook") is not None
        finally:
            adapter_registry.reload()

    def test_shared_plugin_loader_fixes_aiops_dropin_package_and_partial_rollback(self, tmp_path, settings):
        """AGENTS.md Rule 8/9: Confirm sibling plugin registries load packages & roll back partial failures."""
        from apps.aiops.plugins.registry import ai_provider_registry

        pkg = tmp_path / "sample_ai_pack"
        pkg.mkdir()
        (pkg / "impl.py").write_text(
            """
from apps.aiops.plugins.base import BaseAiProviderPlugin, AiInvokeResult

class SamplePackAiPlugin(BaseAiProviderPlugin):
    plugin_type = "sample_pack_ai"
    display_name = "Sample Pack AI"
    description = "Package drop-in AI plugin"

    def invoke(self, config, *, system_prompt, user_prompt, context, scenario, timeout_seconds=45, temperature=0.2, max_tokens=1800):
        return AiInvokeResult(content="ok", model="m")

    def test_connection(self, config):
        return True, "ok", 1
""",
            encoding="utf-8",
        )
        (pkg / "__init__.py").write_text("from .impl import SamplePackAiPlugin\n", encoding="utf-8")

        (tmp_path / "partial_ai.py").write_text(
            """
from apps.aiops.plugins.base import BaseAiProviderPlugin, AiInvokeResult

class AAAGoodAi(BaseAiProviderPlugin):
    plugin_type = "partial_ai_first"
    display_name = "First"
    def invoke(self, config, **kw):
        return AiInvokeResult(content="ok", model="m")
    def test_connection(self, config):
        return True, "ok", 1

class ZZZBoomAi(BaseAiProviderPlugin):
    plugin_type = "partial_ai_second"
    display_name = "Second"
    def __init__(self):
        raise RuntimeError("ai boom")
    def invoke(self, config, **kw):
        return AiInvokeResult(content="ok", model="m")
    def test_connection(self, config):
        return True, "ok", 1
""",
            encoding="utf-8",
        )

        settings.BUBUSENTRY_AI_PLUGINS_DIR = str(tmp_path)
        try:
            ai_provider_registry._discovered = False
            ai_provider_registry._plugins.clear()
            assert ai_provider_registry.get("sample_pack_ai") is not None
            assert ai_provider_registry.get("partial_ai_first") is None
            assert ai_provider_registry.get("partial_ai_second") is None
        finally:
            settings.BUBUSENTRY_AI_PLUGINS_DIR = ""
            ai_provider_registry._discovered = False
            ai_provider_registry._plugins.clear()


@pytest.mark.django_db(transaction=True)
class TestIN01bAndIN02CapabilitiesIsolationAndCustomAuth:
    def test_cross_adapter_and_cross_auth_mode_config_isolation_prevents_secret_leak(
        self, client_for, alice, workspace_a
    ):
        """
        IN-02a (P1):
          - Adapter A declares `code` as required password; Adapter B declares `code` as required text.
          - Switching A -> B via PATCH without supplying B's `code` MUST return 400, NEVER leak A's
            secret into B's DB/response, and leave A's record & encrypted secret intact.
          - Switching A -> B WITH explicit new `code` succeeds 200 and stores B's value cleanly;
            subsequent normal edit on B preserves B's value.
          - On a single adapter with two auth modes (`m1` password `tok` vs `m2` text `tok` + shared
            adapter-level `region`), switching `m1 -> m2` rejects missing `tok` (400) instead of leaking
            `m1`'s password into `m2` text, while preserving adapter-level `region` when explicit `tok` is given.
        """
        class AlphaAdapter(GenericWebhookAdapter):
            adapter_type = "alpha_iso"

            def config_schema(self):
                return [{"key": "code", "label": "Alpha Code", "field_type": "password", "required": True, "sensitive": True}]

        class BetaAdapter(GenericWebhookAdapter):
            adapter_type = "beta_iso"

            def config_schema(self):
                return [{"key": "code", "label": "Beta Code", "field_type": "text", "required": True}]

        class DualModeAdapter(GenericWebhookAdapter):
            adapter_type = "dual_mode_iso"
            default_auth_mode = "mode_secret"

            def config_schema(self):
                return [{"key": "region", "label": "Region", "field_type": "text", "required": True}]

            def supported_auth_modes(self):
                return [
                    {
                        "key": "mode_secret",
                        "label": "Mode Secret",
                        "requires_secret": False,
                        "builtin": False,
                        "config_fields": [
                            {"key": "tok", "label": "Token", "field_type": "password", "required": True, "sensitive": True}
                        ],
                    },
                    {
                        "key": "mode_plain",
                        "label": "Mode Plain",
                        "requires_secret": False,
                        "builtin": False,
                        "config_fields": [
                            {"key": "tok", "label": "Plain Tag", "field_type": "text", "required": True}
                        ],
                    },
                ]

        adapter_registry.register(AlphaAdapter(), source="runtime")
        adapter_registry.register(BetaAdapter(), source="runtime")
        adapter_registry.register(DualModeAdapter(), source="runtime")
        try:
            admin_c = client_for(alice, workspace_a.id)
            secret_marker = "synthetic-alpha-secret-marker"

            # 1. Create Alpha -> encrypted at rest, masked in API
            r_a = admin_c.post(
                "/api/v1/integrations/",
                {"name": "Alpha", "adapter_type": "alpha_iso", "auth_config": {"code": secret_marker}},
                format="json",
            )
            assert r_a.status_code == 201, r_a.data
            obj = Integration.objects.get(pk=r_a.data["id"])
            assert obj.auth_config["code"].startswith("enc::")
            assert r_a.data["auth_config"]["code"] != secret_marker

            # 2. Same-adapter normal edits (omit, "", masked "****") preserve secret
            for patch_body in (
                {"description": "omit auth_config"},
                {"auth_config": {"code": ""}},
                {"auth_config": {"code": r_a.data["auth_config"]["code"]}},
            ):
                r_keep = admin_c.patch(f"/api/v1/integrations/{obj.pk}/", patch_body, format="json")
                assert r_keep.status_code == 200, (patch_body, r_keep.data)
                obj.refresh_from_db()
                assert obj.get_decrypted_auth_config()["code"] == secret_marker

            # 3. Switch Alpha -> Beta without supplying Beta's `code` -> MUST fail 400 & keep Alpha intact!
            r_switch_bad = admin_c.patch(
                f"/api/v1/integrations/{obj.pk}/",
                {"adapter_type": "beta_iso"},
                format="json",
            )
            obj.refresh_from_db()
            assert r_switch_bad.status_code == 400
            assert r_switch_bad.data.get("auth_config", {}).get("code") != secret_marker
            assert obj.adapter_type == "alpha_iso"
            assert obj.auth_config["code"].startswith("enc::")
            assert obj.get_decrypted_auth_config()["code"] == secret_marker

            # 4. Switch Alpha -> Beta WITH explicit Beta value -> 200, old Alpha secret gone
            r_switch_ok = admin_c.patch(
                f"/api/v1/integrations/{obj.pk}/",
                {"adapter_type": "beta_iso", "auth_config": {"code": "beta-plain-code"}},
                format="json",
            )
            assert r_switch_ok.status_code == 200, r_switch_ok.data
            obj.refresh_from_db()
            assert obj.adapter_type == "beta_iso"
            assert obj.auth_config == {"code": "beta-plain-code"}
            # Subsequent edit on Beta keeps Beta's value
            r_b_edit = admin_c.patch(
                f"/api/v1/integrations/{obj.pk}/",
                {"description": "beta updated"},
                format="json",
            )
            assert r_b_edit.status_code == 200
            assert r_b_edit.data["auth_config"]["code"] == "beta-plain-code"

            # 5. Same adapter, switching auth_mode `mode_secret` -> `mode_plain` must NOT leak `tok` secret
            r_dm = admin_c.post(
                "/api/v1/integrations/",
                {
                    "name": "DualMode",
                    "adapter_type": "dual_mode_iso",
                    "auth_mode": "mode_secret",
                    "auth_config": {"region": "cn-east", "tok": "mode-secret-9999"},
                },
                format="json",
            )
            assert r_dm.status_code == 201, r_dm.data
            dm_id = r_dm.data["id"]

            r_dm_bad = admin_c.patch(
                f"/api/v1/integrations/{dm_id}/",
                {"auth_mode": "mode_plain"},
                format="json",
            )
            assert r_dm_bad.status_code == 400
            dm_obj = Integration.objects.get(pk=dm_id)
            assert dm_obj.auth_mode == "mode_secret"
            assert dm_obj.get_decrypted_auth_config()["tok"] == "mode-secret-9999"

            # Supplying explicit `tok` for `mode_plain` preserves adapter-level `region` cleanly
            r_dm_ok = admin_c.patch(
                f"/api/v1/integrations/{dm_id}/",
                {"auth_mode": "mode_plain", "auth_config": {"tok": "plain-tag-1"}},
                format="json",
            )
            assert r_dm_ok.status_code == 200, r_dm_ok.data
            assert r_dm_ok.data["auth_config"] == {"region": "cn-east", "tok": "plain-tag-1"}

            # 6. IN-02a R2: Mode overrides a public text field `code` as password -> switching back to
            #    a mode using public text `code` MUST reject 400 and NEVER leak secret (bidirectional check!)
            class ModeOverridePublicAdapter(GenericWebhookAdapter):
                adapter_type = "mode_override_pub"

                def config_schema(self):
                    return [
                        {"key": "region", "label": "Region", "field_type": "text", "required": True},
                        {"key": "code", "label": "Public Code", "field_type": "text", "required": True},
                    ]

                def supported_auth_modes(self):
                    hdr = builtin_auth_mode_spec("token_header")
                    hdr["config_fields"] = [
                        {"key": "code", "label": "Secret Code", "field_type": "password", "required": True}
                    ]
                    return [hdr, builtin_auth_mode_spec("token_query")]

            adapter_registry.register(ModeOverridePublicAdapter(), source="runtime")
            try:
                ov_marker = "mode-overridden-secret-marker"
                r_ov = admin_c.post(
                    "/api/v1/integrations/",
                    {
                        "name": "ModeOverride",
                        "adapter_type": "mode_override_pub",
                        "auth_mode": "token_header",
                        "auth_config": {"region": "cn-south", "code": ov_marker},
                    },
                    format="json",
                )
                assert r_ov.status_code == 201, r_ov.data
                ov_obj = Integration.objects.get(pk=r_ov.data["id"])
                assert ov_obj.auth_config["code"].startswith("enc::")

                # Switch token_header (password `code`) -> token_query (public text `code`) without new `code` -> 400!
                r_ov_bad = admin_c.patch(
                    f"/api/v1/integrations/{ov_obj.pk}/",
                    {"auth_mode": "token_query"},
                    format="json",
                )
                ov_obj.refresh_from_db()
                assert (
                    r_ov_bad.status_code,
                    ov_obj.auth_mode,
                    ov_obj.auth_config.get("code") == ov_marker,
                    r_ov_bad.data.get("auth_config", {}).get("code") == ov_marker,
                ) == (400, "token_header", False, False)

                # Switch WITH explicit new public `code` succeeds and preserves unconflicted public `region`
                r_ov_ok = admin_c.patch(
                    f"/api/v1/integrations/{ov_obj.pk}/",
                    {"auth_mode": "token_query", "auth_config": {"code": "public-plain-code"}},
                    format="json",
                )
                assert r_ov_ok.status_code == 200, r_ov_ok.data
                assert r_ov_ok.data["auth_config"] == {"region": "cn-south", "code": "public-plain-code"}

                # Reverse direction: token_query (public text `code`) -> token_header (password `code`) without new `code` -> 400!
                r_ov_rev_bad = admin_c.patch(
                    f"/api/v1/integrations/{ov_obj.pk}/",
                    {"auth_mode": "token_header"},
                    format="json",
                )
                ov_obj.refresh_from_db()
                assert r_ov_rev_bad.status_code == 400
                assert ov_obj.auth_mode == "token_query"
                assert ov_obj.auth_config == {"region": "cn-south", "code": "public-plain-code"}

                # Reverse WITH explicit new password `code` encrypts cleanly while preserving `region`
                r_ov_rev_ok = admin_c.patch(
                    f"/api/v1/integrations/{ov_obj.pk}/",
                    {"auth_mode": "token_header", "auth_config": {"code": "fresh-secret-code-2"}},
                    format="json",
                )
                assert r_ov_rev_ok.status_code == 200, r_ov_rev_ok.data
                ov_obj.refresh_from_db()
                assert ov_obj.auth_config["code"].startswith("enc::")
                assert ov_obj.get_decrypted_auth_config() == {"region": "cn-south", "code": "fresh-secret-code-2"}
            finally:
                adapter_registry.unregister("mode_override_pub")

            # 7. IN-03c backend parity: optional unconflicted adapter-wide password field across
            #    auth_mode switch (empty+omit, saved+omit, empty+write, saved+replace, saved+clear)
            class OptionalSharedSecretAdapter(GenericWebhookAdapter):
                adapter_type = "opt_shared_pw"

                def config_schema(self):
                    return [{"key": "shared", "label": "Shared Secret", "field_type": "password", "required": False}]

            adapter_registry.register(OptionalSharedSecretAdapter(), source="runtime")
            try:
                for initial, action, expected in (
                    ("", "omit", ""),
                    ("old-shared-secret", "omit", "old-shared-secret"),
                    ("", "write", "fresh-shared-secret"),
                    ("old-shared-secret", "write", "fresh-shared-secret"),
                    ("old-shared-secret", "clear", ""),
                ):
                    r_init = admin_c.post(
                        "/api/v1/integrations/",
                        {
                            "name": f"OptShared-{action}-{bool(initial)}",
                            "adapter_type": "opt_shared_pw",
                            "auth_mode": "token_header",
                            "auth_config": {"shared": initial},
                        },
                        format="json",
                    )
                    assert r_init.status_code == 201, r_init.data
                    patch_body: dict = {"auth_mode": "token_query", "auth_config": {}}
                    if action == "write":
                        patch_body["auth_config"]["shared"] = "fresh-shared-secret"
                    elif action == "clear":
                        patch_body["clear_auth_config_keys"] = ["shared"]
                    r_chg = admin_c.patch(f"/api/v1/integrations/{r_init.data['id']}/", patch_body, format="json")
                    assert r_chg.status_code == 200, (initial, action, r_chg.data)
                    row = Integration.objects.get(pk=r_init.data["id"])
                    assert row.get_decrypted_auth_config().get("shared", "") == expected
                    if expected:
                        assert row.auth_config["shared"].startswith("enc::")
                        assert r_chg.data["auth_config"]["shared"] != expected
            finally:
                adapter_registry.unregister("opt_shared_pw")
        finally:
            adapter_registry.unregister("alpha_iso")
            adapter_registry.unregister("beta_iso")
            adapter_registry.unregister("dual_mode_iso")

    def test_missing_adapter_dry_run_503_safe_disable_and_reenable_after_restore(
        self, client_for, alice, workspace_a
    ):
        """IN-01b: Unloaded plugin returns 503 on Dry-Run & ingest, allows safe disable 200, blocks re-enable 400 until restored."""
        class TempRemovableAdapter(GenericWebhookAdapter):
            adapter_type = "temp_removable"

        plugin = TempRemovableAdapter()
        adapter_registry.register(plugin, source="runtime")
        try:
            admin_c = client_for(alice, workspace_a.id)
            r = admin_c.post(
                "/api/v1/integrations/",
                {"name": "Removable", "adapter_type": "temp_removable"},
                format="json",
            )
            assert r.status_code == 201
            integ_id = r.data["id"]
            integ_key = r.data["integration_key"]
            secret = r.data["plain_secret"]

            # Simulate plugin uninstalled
            adapter_registry.unregister("temp_removable")

            # Dry-Run returns 503 (never 500)
            r_dry = admin_c.post(
                f"/api/v1/integrations/{integ_id}/dry-run/",
                {"payload": plugin.sample_payload()},
                format="json",
            )
            assert r_dry.status_code == 503

            # Ingest returns 503
            r_ing = APIClient().post(
                f"/api/v1/ingest/{integ_key}/",
                plugin.sample_payload(),
                format="json",
                HTTP_X_BUBUSENTRY_TOKEN=secret,
            )
            assert r_ing.status_code == 503

            # Safe disable succeeds 200
            r_dis = admin_c.patch(
                f"/api/v1/integrations/{integ_id}/",
                {"is_active": False},
                format="json",
            )
            assert r_dis.status_code == 200, r_dis.data
            assert not Integration.objects.get(pk=integ_id).is_active

            # Re-enable while still unloaded is rejected 400
            r_re_bad = admin_c.patch(
                f"/api/v1/integrations/{integ_id}/",
                {"is_active": True},
                format="json",
            )
            assert r_re_bad.status_code == 400

            # Restore plugin -> re-enable succeeds 200 and Dry-Run works again
            adapter_registry.register(plugin, source="runtime")
            r_re_ok = admin_c.patch(
                f"/api/v1/integrations/{integ_id}/",
                {"is_active": True},
                format="json",
            )
            assert r_re_ok.status_code == 200
            assert Integration.objects.get(pk=integ_id).is_active
            r_dry_ok = admin_c.post(
                f"/api/v1/integrations/{integ_id}/dry-run/",
                {"payload": plugin.sample_payload()},
                format="json",
            )
            assert r_dry_ok.status_code == 200
        finally:
            adapter_registry.unregister("temp_removable")

    def test_capability_enforcement_explicit_api_selection_and_case_insensitive_sanitized_headers(
        self, client_for, alice, workspace_a
    ):
        """
        IN-02b / IN-03 / IN-04a:
          - POST /api/v1/integrations/ without `adapter_type` returns 400 (no implicit webhook fallback).
          - Plugin with only `webhook_ingest` rejects Dry-Run (400).
          - Plugin with only `dry_run` rejects live ingest (400) with zero RawEvent persisted.
          - Plugin reading lowercase `headers.get("x-region-id")` gets identical value & fingerprint
            in Dry-Run and live ingest, while sensitive headers are scrubbed in BOTH paths.
        """
        admin_c = client_for(alice, workspace_a.id)

        # 1. Explicit adapter_type required on API create
        r_unselected = admin_c.post("/api/v1/integrations/", {"name": "Unselected"}, format="json")
        assert r_unselected.status_code == 400 and "adapter_type" in r_unselected.data

        # 2. Single-capability enforcement
        for cap in ("webhook_ingest", "dry_run"):
            plugin = GenericWebhookAdapter()
            plugin.adapter_type = f"single_cap_{cap}"
            plugin.capabilities = (cap,)
            adapter_registry.register(plugin, source="runtime")
            try:
                created = admin_c.post(
                    "/api/v1/integrations/",
                    {"name": f"Cap-{cap}", "adapter_type": plugin.adapter_type},
                    format="json",
                )
                assert created.status_code == 201
                src = created.data
                if cap == "webhook_ingest":
                    r_dry = admin_c.post(
                        f"/api/v1/integrations/{src['id']}/dry-run/",
                        {"payload": plugin.sample_payload()},
                        format="json",
                    )
                    assert 400 <= r_dry.status_code < 500
                else:
                    r_ing = APIClient().post(
                        f"/api/v1/ingest/{src['integration_key']}/",
                        plugin.sample_payload(),
                        format="json",
                        HTTP_X_BUBUSENTRY_TOKEN=src["plain_secret"],
                    )
                    assert 400 <= r_ing.status_code < 500
                    assert not RawEvent.objects.filter(integration_id=src["id"]).exists()
            finally:
                adapter_registry.unregister(plugin.adapter_type)

        # 3. Case-insensitive sanitized headers parity between Dry-Run and live ingest
        class HeaderProbeAdapter(GenericWebhookAdapter):
            adapter_type = "header_probe_parity"

            def sample_headers(self):
                return {"x-region-id": "east"}

            def sensitive_header_names(self):
                return {"x-probe-secret"}

            def split_events(self, payload, headers=None):
                return [
                    dict(
                        payload,
                        title=headers.get("x-region-id", "unknown"),
                        description=f"sec={headers.get('x-probe-secret', 'none')}",
                    )
                ]

        probe = HeaderProbeAdapter()
        adapter_registry.register(probe, source="runtime")
        try:
            created = admin_c.post(
                "/api/v1/integrations/",
                {"name": "HeaderProbe", "adapter_type": probe.adapter_type},
                format="json",
            )
            assert created.status_code == 201
            src = created.data

            dry = admin_c.post(
                f"/api/v1/integrations/{src['id']}/dry-run/",
                {
                    "payload": probe.sample_payload(),
                    "headers": {"x-region-id": "east", "x-probe-secret": "do-not-expose"},
                },
                format="json",
            )
            assert dry.status_code == 200
            dry_norm = dry.data["events"][0]["normalized"]
            assert dry_norm["title"] == "east"
            assert "do-not-expose" not in dry_norm["description"]
            assert dry_norm["description"] == "sec=***"

            ok = APIClient().post(
                f"/api/v1/ingest/{src['integration_key']}/",
                probe.sample_payload(),
                format="json",
                HTTP_X_BUBUSENTRY_TOKEN=src["plain_secret"],
                HTTP_X_REGION_ID="east",
                HTTP_X_PROBE_SECRET="do-not-expose",
            )
            assert ok.status_code == 202
            ev = RawEvent.objects.get(pk=ok.data["event_id"])
            assert ev.process_status == RawEventStatus.DONE
            assert ev.normalized_events[0]["title"] == dry_norm["title"] == "east"
            assert ev.normalized_events[0]["fingerprint"] == dry_norm["fingerprint"]
            assert "do-not-expose" not in json.dumps(ev.headers)
            assert Alert.objects.filter(
                integration_id=src["id"],
                title="east",
                fingerprint=dry_norm["fingerprint"],
            ).exists()
        finally:
            adapter_registry.unregister(probe.adapter_type)

    def test_custom_auth_plugin_validation_encryption_masking_preserve_clear_and_ingest(
        self, client_for, alice, viewer_user, workspace_a
    ):
        """
        IN-02 full lifecycle with VaultSigMonitorAdapter (multi-field encrypted credentials + custom auth).
        """
        adapter_registry.register(VaultSigMonitorAdapter(), source="runtime")
        try:
            admin_c = client_for(alice, workspace_a.id)
            viewer_c = client_for(viewer_user, workspace_a.id)

            cat = admin_c.get("/api/v1/integrations/adapters/")
            assert cat.status_code == 200
            vmeta = {a["adapter_type"]: a for a in cat.data["adapters"]}["vault_sig_monitor"]
            assert vmeta["default_auth_mode"] == "vault_hmac_ts"
            assert [m["key"] for m in vmeta["auth_modes"]] == ["vault_hmac_ts", "token_header"]

            # Reject unknown auth_mode, unsupported `none`, missing required, invalid select, unknown key
            for body, err_field in (
                ({"name": "B1", "adapter_type": "vault_sig_monitor", "auth_mode": "unknown_mode"}, "auth_mode"),
                ({"name": "B2", "adapter_type": "vault_sig_monitor", "auth_mode": "none"}, "auth_mode"),
                ({"name": "B3", "adapter_type": "vault_sig_monitor", "auth_mode": "vault_hmac_ts", "auth_config": {"app_id": "a"}}, "auth_config"),
                ({"name": "B4", "adapter_type": "vault_sig_monitor", "auth_mode": "vault_hmac_ts", "auth_config": {"app_id": "a", "signing_key": "k-123456", "sig_version": "v99"}}, "auth_config"),
                ({"name": "B5", "adapter_type": "vault_sig_monitor", "auth_mode": "vault_hmac_ts", "auth_config": {"app_id": "a", "signing_key": "k-123456", "bogus": "x"}}, "auth_config"),
            ):
                resp = admin_c.post("/api/v1/integrations/", body, format="json")
                assert resp.status_code == 400 and err_field in resp.data

            # Valid creation with multi-field encrypted credentials
            r_ok = admin_c.post(
                "/api/v1/integrations/",
                {
                    "name": "Prod VaultSig",
                    "adapter_type": "vault_sig_monitor",
                    "auth_mode": "vault_hmac_ts",
                    "auth_config": {
                        "app_id": "vault-prod-01",
                        "signing_key": "vault_super_secret_key_9999",
                        "secondary_token": "sec_passphrase_8888",
                        "sig_version": "v2",
                        "max_skew_seconds": 120,
                    },
                },
                format="json",
            )
            assert r_ok.status_code == 201, r_ok.data
            integ_id = r_ok.data["id"]
            integ_key = r_ok.data["integration_key"]
            assert r_ok.data["plain_secret"] == ""

            db_obj = Integration.objects.get(pk=integ_id)
            assert db_obj.auth_config["signing_key"].startswith("enc::")
            assert db_obj.auth_config["secondary_token"].startswith("enc::")

            # Masked in GET for BOTH Admin and VIEWER
            for c in (admin_c, viewer_c):
                r_get = c.get(f"/api/v1/integrations/{integ_id}/")
                assert r_get.status_code == 200
                assert "****" in r_get.data["auth_config"]["signing_key"]
                assert "****" in r_get.data["auth_config"]["secondary_token"]
                assert "vault_super_secret_key_9999" not in json.dumps(r_get.data)
                assert "sec_passphrase_8888" not in json.dumps(r_get.data)

            # Edit with "" and masked "****" preserves existing encrypted credentials
            r_patch_keep = admin_c.patch(
                f"/api/v1/integrations/{integ_id}/",
                {
                    "description": "updated note",
                    "auth_config": {
                        "app_id": "vault-prod-01",
                        "signing_key": "",
                        "secondary_token": "sec_****8888",
                        "sig_version": "v2",
                        "max_skew_seconds": 180,
                    },
                },
                format="json",
            )
            assert r_patch_keep.status_code == 200, r_patch_keep.data
            db_obj.refresh_from_db()
            dec = db_obj.get_decrypted_auth_config()
            assert dec["signing_key"] == "vault_super_secret_key_9999"
            assert dec["secondary_token"] == "sec_passphrase_8888"

            # Ingest custom auth positive/negative + header scrubbing
            ingest_url = f"/api/v1/ingest/{integ_key}/"
            payload = vmeta["sample_payload"]
            body_bytes = json.dumps(payload).encode("utf-8")
            anon = APIClient()
            now_ts = int(time.time())

            assert anon.post(ingest_url, data=body_bytes, content_type="application/json").status_code == 401
            old_ts = now_ts - 600
            old_sig = _sign_vault_payload(body_bytes, "vault-prod-01", "vault_super_secret_key_9999", old_ts)
            assert (
                anon.post(
                    ingest_url,
                    data=body_bytes,
                    content_type="application/json",
                    HTTP_X_VAULT_APP_ID="vault-prod-01",
                    HTTP_X_VAULT_TIMESTAMP=str(old_ts),
                    HTTP_X_VAULT_SIGNATURE=old_sig,
                    HTTP_X_VAULT_SECONDARY="sec_passphrase_8888",
                ).status_code
                == 401
            )

            good_sig = _sign_vault_payload(body_bytes, "vault-prod-01", "vault_super_secret_key_9999", now_ts)
            r_ing = anon.post(
                ingest_url,
                data=body_bytes,
                content_type="application/json",
                HTTP_X_VAULT_APP_ID="vault-prod-01",
                HTTP_X_VAULT_TIMESTAMP=str(now_ts),
                HTTP_X_VAULT_SIGNATURE=good_sig,
                HTTP_X_VAULT_SECONDARY="sec_passphrase_8888",
            )
            assert r_ing.status_code == 202, r_ing.data
            raw_ev = RawEvent.objects.get(pk=r_ing.data["event_id"])
            assert raw_ev.process_status == RawEventStatus.DONE
            raw_hdrs_lower = {k.lower(): v for k, v in (raw_ev.headers or {}).items()}
            assert raw_hdrs_lower.get("x-vault-signature") == "***"
            assert raw_hdrs_lower.get("x-vault-secondary") == "***"

            # Explicit clear of optional secret succeeds; clearing required secret returns 400
            assert (
                admin_c.patch(
                    f"/api/v1/integrations/{integ_id}/",
                    {"clear_auth_config_keys": ["signing_key"]},
                    format="json",
                ).status_code
                == 400
            )
            assert (
                admin_c.patch(
                    f"/api/v1/integrations/{integ_id}/",
                    {"clear_auth_config_keys": ["secondary_token"]},
                    format="json",
                ).status_code
                == 200
            )
            db_obj.refresh_from_db()
            assert db_obj.get_decrypted_auth_config().get("secondary_token", "") == ""

            # Disable -> 403, re-enable -> 202
            assert admin_c.patch(f"/api/v1/integrations/{integ_id}/", {"is_active": False}, format="json").status_code == 200
            assert (
                anon.post(
                    ingest_url,
                    data=body_bytes,
                    content_type="application/json",
                    HTTP_X_VAULT_APP_ID="vault-prod-01",
                    HTTP_X_VAULT_TIMESTAMP=str(now_ts),
                    HTTP_X_VAULT_SIGNATURE=good_sig,
                ).status_code
                == 403
            )
            assert admin_c.patch(f"/api/v1/integrations/{integ_id}/", {"is_active": True}, format="json").status_code == 200

            # DB tamper to unsupported `none` still fails closed with 401
            Integration.objects.filter(pk=integ_id).update(auth_mode="none")
            assert anon.post(ingest_url, data=body_bytes, content_type="application/json").status_code == 401

            # Switching to reusable built-in `token_header` auto-generates shared secret
            Integration.objects.filter(pk=integ_id).update(auth_mode="vault_hmac_ts")
            r_switch = admin_c.patch(
                f"/api/v1/integrations/{integ_id}/",
                {"auth_mode": "token_header", "auth_config": {}},
                format="json",
            )
            assert r_switch.status_code == 200, r_switch.data
            new_secret = r_switch.data["plain_secret"]
            assert new_secret
            assert anon.post(ingest_url, data=body_bytes, content_type="application/json").status_code == 401
            assert (
                anon.post(
                    ingest_url,
                    data=body_bytes,
                    content_type="application/json",
                    HTTP_X_BUBUSENTRY_TOKEN=new_secret,
                ).status_code
                == 202
            )
        finally:
            adapter_registry.unregister("vault_sig_monitor")


@pytest.mark.django_db(transaction=True)
class TestIN04RegistryDrivenPublicContract:
    def test_all_registered_adapters_including_dropin_ninth_plugin_end_to_end_contract(
        self, tmp_path, settings, client_for, alice, workspace_a
    ):
        """
        IN-04 / IN-04b: Zero-hardcoded-list contract test iterating EVERY registered adapter
        (preserving any pre-existing external drop-in/runtime plugins while adding a brand-new 9th package plugin):
          - Adapts automatically to each plugin's declared `capabilities` and `auth_modes`
            (`token_header`, `token_query`, `hmac_sha256`, `none`, custom multi-field auth).
        """
        original_dir = getattr(settings, "BUBUSENTRY_ADAPTER_PLUGINS_DIR", "")
        # Preserve any runtime-registered plugins already present before reload
        extra_runtime = [
            a for a in adapter_registry.list_all()
            if a.source not in ("builtin", "dropin", "entry_point")
        ]
        ninth_pkg = _write_ninth_package_plugin(tmp_path, "ninth_signal_pack", display_suffix="contract")
        settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = str(tmp_path)
        try:
            adapter_registry.reload()
            for rt in extra_runtime:
                adapter_registry.register(rt, source=rt.source)

            c = client_for(alice, workspace_a.id)
            verified = _run_public_contract_for_all_registered(c)
            assert "ninth_signal" in verified

            ninth_integs = list(Integration.objects.filter(adapter_type="ninth_signal"))
            expected_modes = len(adapter_registry.get("ninth_signal").supported_auth_modes())
            assert len(ninth_integs) == expected_modes
            for ni in ninth_integs:
                ninth_alerts = Alert.objects.filter(integration=ni)
                assert ninth_alerts.count() == 2
                firing_a = ninth_alerts.get(status="firing")
                assert firing_a.title == "Ninth Signal CPU Saturation"
                assert firing_a.severity == "P0"
                assert firing_a.labels_json.get("env") == "prod"
        finally:
            shutil.rmtree(ninth_pkg, ignore_errors=True)
            settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = original_dir
            adapter_registry.reload()
            for rt in extra_runtime:
                adapter_registry.register(rt, source=rt.source)

    def test_public_contract_covers_query_only_hmac_only_none_only_custom_auth_and_single_cap_plugins(
        self, client_for, alice, workspace_a
    ):
        """
        IN-04b: Verify the shared registry-driven contract loop passes for ALL auth & capability combinations
        in one unified pass without vendor branching, whitelists, or skipping.
        """
        class QueryOnlyAdapter(GenericWebhookAdapter):
            adapter_type = "contract_query_only"
            default_auth_mode = "token_query"

            def supported_auth_modes(self):
                return [builtin_auth_mode_spec("token_query")]

        class HmacOnlyAdapter(GenericWebhookAdapter):
            adapter_type = "contract_hmac_only"
            default_auth_mode = "hmac_sha256"

            def supported_auth_modes(self):
                return [builtin_auth_mode_spec("hmac_sha256")]

        class NoneOnlyAdapter(GenericWebhookAdapter):
            adapter_type = "contract_none_only"
            default_auth_mode = "none"

            def supported_auth_modes(self):
                return [builtin_auth_mode_spec("none")]

        class DryRunOnlyAdapter(GenericWebhookAdapter):
            adapter_type = "contract_dry_run_only"
            capabilities = ("dry_run",)

        class IngestOnlyAdapter(GenericWebhookAdapter):
            adapter_type = "contract_ingest_only"
            capabilities = ("webhook_ingest",)

        seen_dual_modes: set[str] = set()

        class DualDeclaredModesAdapter(GenericWebhookAdapter):
            adapter_type = "contract_dual_modes"
            default_auth_mode = "token_header"

            def supported_auth_modes(self):
                return [builtin_auth_mode_spec("token_header"), builtin_auth_mode_spec("token_query")]

            def build_contract_ingest_request(self, **kw):
                if kw.get("valid"):
                    seen_dual_modes.add(kw["auth_mode"])
                return super().build_contract_ingest_request(**kw)

        extra_plugins = [
            QueryOnlyAdapter(),
            HmacOnlyAdapter(),
            NoneOnlyAdapter(),
            DryRunOnlyAdapter(),
            IngestOnlyAdapter(),
            DualDeclaredModesAdapter(),
            VaultSigMonitorAdapter(),
        ]
        for p in extra_plugins:
            adapter_registry.register(p, source="runtime")
        try:
            c = client_for(alice, workspace_a.id)
            verified = _run_public_contract_for_all_registered(c)
            for p in extra_plugins:
                assert p.adapter_type in verified
            assert seen_dual_modes == {"token_header", "token_query"}
        finally:
            for p in extra_plugins:
                adapter_registry.unregister(p.adapter_type)

    def test_readme_custom_signed_example_loads_verbatim_and_passes_public_contract(
        self, tmp_path, settings, client_for, alice, workspace_a
    ):
        """IN-04b: Verbatim Example B from `backend/plugins/inbound_adapters/README.md` passes public contract."""
        original_dir = getattr(settings, "BUBUSENTRY_ADAPTER_PLUGINS_DIR", "")
        readme = Path(__file__).resolve().parents[1] / "backend/plugins/inbound_adapters/README.md"
        example_code = readme.read_text(encoding="utf-8").split("### 示例 B")[1].split("```python")[1].split("```")[0]
        (tmp_path / "doc_example_b.py").write_text(example_code, encoding="utf-8")
        settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = str(tmp_path)
        try:
            adapter_registry.reload()
            assert adapter_registry.get_or_none("custom_signed") is not None
            c = client_for(alice, workspace_a.id)
            verified = _run_public_contract_for_all_registered(c)
            assert "custom_signed" in verified
            assert Integration.objects.filter(adapter_type="custom_signed").count() == 2
        finally:
            settings.BUBUSENTRY_ADAPTER_PLUGINS_DIR = original_dir
            adapter_registry.reload()


def test_integrations_static_architecture_guard_no_vendor_branching_or_hot_mount_claims():
    """IN-01 / IN-03 static guard: ensure no vendor if/else, no prometheus default, and no misleading '热挂载'."""
    repo_root = Path(__file__).resolve().parents[1]

    idx_vue = (repo_root / "web/src/views/bubusentry/integrations/index.vue").read_text(encoding="utf-8")
    form_vue = (repo_root / "web/src/views/bubusentry/integrations/IntegrationFormDialog.vue").read_text(encoding="utf-8")
    dbg_vue = (repo_root / "web/src/views/bubusentry/integrations/DryRunDebugger.vue").read_text(encoding="utf-8")
    icon_vue = (repo_root / "web/src/components/bubusentry/PluginIcon.vue").read_text(encoding="utf-8")
    hub_vue = (repo_root / "web/src/views/bubusentry/hub/index.vue").read_text(encoding="utf-8")

    for vendor in ("prometheus", "zabbix", "aliyun", "tencent"):
        assert f"'{vendor}'" not in idx_vue.lower(), f"Hardcoded vendor literal '{vendor}' found in integrations/index.vue"
        assert f'"{vendor}"' not in idx_vue.lower(), f'Hardcoded vendor literal "{vendor}" found in integrations/index.vue'
        assert f"'{vendor}'" not in form_vue.lower(), f"Hardcoded vendor literal '{vendor}' found in IntegrationFormDialog.vue"
        assert f'"{vendor}"' not in form_vue.lower(), f'Hardcoded vendor literal "{vendor}" found in IntegrationFormDialog.vue'
        assert vendor not in icon_vue.lower(), f"Vendor literal '{vendor}' found in generic PluginIcon.vue"
        assert f"'{vendor}'" not in dbg_vue.lower(), f"Vendor literal '{vendor}' found in DryRunDebugger.vue"

    for content, rel in (
        (idx_vue, "integrations/index.vue"),
        (hub_vue, "hub/index.vue"),
    ):
        assert "热挂载" not in content, f"Misleading '热挂载' copy found in {rel}"

    for rel_py in (
        "backend/apps/integrations/views.py",
        "backend/apps/integrations/serializers.py",
        "backend/apps/integrations/services.py",
    ):
        py_text = (repo_root / rel_py).read_text(encoding="utf-8").lower()
        for vendor in ("prometheus", "zabbix", "aliyun", "tencent"):
            assert f'"{vendor}"' not in py_text and f"'{vendor}'" not in py_text, (
                f"Vendor literal '{vendor}' found in {rel_py}"
            )
