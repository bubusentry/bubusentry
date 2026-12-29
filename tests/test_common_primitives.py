"""
Unit tests for shared platform primitives in `backend/apps/common/`:
  - `apps.common.reliability` (atomic lease claim/renew/finalize + post-commit wakeup)
  - `apps.common.timezones` (strict IANA validation & resolution)
  - `apps.common.metrics_store` (cross-process atomic RuntimeCounter)
  - `apps.common.secrets` (Fernet encrypt/decrypt/mask + delegation consistency across 5 crypto modules)
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.aiops.crypto import decrypt_provider_config, encrypt_provider_config, mask_provider_config
from apps.common.metrics_store import (
    get_runtime_counter,
    get_runtime_counters,
    incr_runtime_counter,
    reset_runtime_counter,
)
from apps.common.reliability import (
    claim_leased_row,
    finalize_leased_row,
    renew_leased_row,
    schedule_after_commit,
)
from apps.common.secrets import (
    ENC_PREFIX,
    decrypt_config_dict,
    encrypt_config_dict,
    mask_config_dict,
)
from apps.common.timezones import is_valid_timezone, resolve_timezone, validate_timezone_name
from apps.enrichments.cmdb_crypto import decrypt_cmdb_config, encrypt_cmdb_config, mask_cmdb_config
from apps.identity.crypto import decrypt_identity_config, encrypt_identity_config, mask_identity_config
from apps.notifications.crypto_config import (
    decrypt_channel_config,
    encrypt_channel_config,
    mask_channel_config,
)
from apps.openplatform.crypto import (
    decrypt_connector_config,
    encrypt_connector_config,
    mask_connector_config,
)
from apps.openplatform.models import OutboundConnector, OutboundDelivery, OutboundDeliveryStatus
from apps.workspace.models import Workspace
from core.system.models import Users


@pytest.mark.django_db(transaction=True)
def test_common_reliability_claim_renew_finalize_and_after_commit():
    user = Users.objects.create_user(username="prim_rel_user", password="StrongPassword!123")
    ws = Workspace.objects.create(name="Prim WS", slug="prim-ws")
    conn = OutboundConnector.objects.create(
        workspace=ws,
        name="Prim Conn",
        plugin_type="generic_webhook",
        config={"url": "https://prim.example.invalid/hook"},
        subscribed_events=["alert.created"],
        is_active=True,
    )
    row = OutboundDelivery.objects.create(
        workspace=ws,
        connector=conn,
        event_id="prim-evt-1",
        event_type="alert.created",
        resource_type="alert",
        resource_id=1,
        status=OutboundDeliveryStatus.PENDING,
    )

    # 1. Atomic claim succeeds once; active lease rejects second claim
    claimable = Q(status__in=[OutboundDeliveryStatus.PENDING, OutboundDeliveryStatus.FAILED])
    c1 = claim_leased_row(
        OutboundDelivery,
        row.pk,
        running_status=OutboundDeliveryStatus.SENDING,
        claimable_q=claimable,
        lease_seconds=60,
        attempt_field="attempt_count",
        extra_updates={"error_msg": ""},
    )
    assert c1.claimed is True
    assert c1.lease_token

    c2 = claim_leased_row(
        OutboundDelivery,
        row.pk,
        running_status=OutboundDeliveryStatus.SENDING,
        claimable_q=claimable,
        lease_seconds=60,
        attempt_field="attempt_count",
    )
    assert c2.claimed is False
    assert c2.lease_token == ""

    # 2. Lease renew works with matching token, fails with stale token
    assert (
        renew_leased_row(
            OutboundDelivery,
            row.pk,
            "wrong-token",
            running_status=OutboundDeliveryStatus.SENDING,
            lease_seconds=120,
        )
        is False
    )
    assert (
        renew_leased_row(
            OutboundDelivery,
            row.pk,
            c1.lease_token,
            running_status=OutboundDeliveryStatus.SENDING,
            lease_seconds=120,
        )
        is True
    )

    # 3. Fenced finalize rejects wrong token and accepts active token
    assert (
        finalize_leased_row(
            OutboundDelivery,
            row.pk,
            "wrong-token",
            running_status=OutboundDeliveryStatus.SENDING,
            target_status=OutboundDeliveryStatus.FAILED,
        )
        is False
    )
    assert (
        finalize_leased_row(
            OutboundDelivery,
            row.pk,
            c1.lease_token,
            running_status=OutboundDeliveryStatus.SENDING,
            target_status=OutboundDeliveryStatus.SUCCESS,
            extra_updates={"http_status": 200},
        )
        is True
    )
    row.refresh_from_db()
    assert row.status == OutboundDeliveryStatus.SUCCESS
    assert row.lease_token == ""
    assert row.lease_expires_at is None
    assert row.attempt_count == 1

    # 4. Expired lease can be reclaimed by a new worker
    row.status = OutboundDeliveryStatus.SENDING
    row.lease_token = "dead-worker-token"
    row.lease_expires_at = timezone.now() - timedelta(seconds=5)
    row.save(update_fields=["status", "lease_token", "lease_expires_at"])

    now_ts = timezone.now()
    c3 = claim_leased_row(
        OutboundDelivery,
        row.pk,
        running_status=OutboundDeliveryStatus.SENDING,
        claimable_q=Q(status=OutboundDeliveryStatus.PENDING)
        | Q(status=OutboundDeliveryStatus.SENDING, lease_expires_at__lte=now_ts),
        lease_seconds=60,
        attempt_field="attempt_count",
        now=now_ts,
    )
    assert c3.claimed is True
    assert c3.lease_token != "dead-worker-token"

    # 5. Cross-table JOIN filters are explicitly rejected (prevents PostgreSQL READ COMMITTED CAS bypass)
    with pytest.raises(ValueError, match="Cross-table JOIN filter"):
        claim_leased_row(
            OutboundDelivery,
            row.pk,
            running_status=OutboundDeliveryStatus.SENDING,
            claimable_q=claimable,
            extra_filters={"connector__is_active": True},
        )
    with pytest.raises(ValueError, match="Cross-table JOIN filter"):
        renew_leased_row(
            OutboundDelivery,
            row.pk,
            c3.lease_token,
            running_status=OutboundDeliveryStatus.SENDING,
            extra_filters={"connector__is_active": True},
        )
    with pytest.raises(ValueError, match="Cross-table JOIN filter"):
        finalize_leased_row(
            OutboundDelivery,
            row.pk,
            c3.lease_token,
            running_status=OutboundDeliveryStatus.SENDING,
            target_status=OutboundDeliveryStatus.SUCCESS,
            extra_filters={"connector__is_active": True},
        )

    # 6. schedule_after_commit does NOT fire on rollback, fires once on commit
    fired: list[str] = []
    with pytest.raises(RuntimeError, match="abort"):
        with transaction.atomic():
            schedule_after_commit(lambda: fired.append("should-not-fire"))
            raise RuntimeError("abort")
    assert fired == []

    with transaction.atomic():
        schedule_after_commit(lambda: fired.append("committed"))
        assert fired == []
    assert fired == ["committed"]


def test_common_timezones_strict_validation_and_resolution():
    assert is_valid_timezone("Asia/Shanghai") is True
    assert is_valid_timezone("UTC") is True
    assert is_valid_timezone("America/New_York") is True
    assert is_valid_timezone("Asia/NotARealCity") is False
    assert is_valid_timezone("") is False

    assert validate_timezone_name("UTC") == "UTC"
    assert validate_timezone_name("Asia/Shanghai") == "Asia/Shanghai"
    with pytest.raises(ValueError, match="时区不能为空"):
        validate_timezone_name("")
    with pytest.raises(ValueError, match="无效的 IANA 时区"):
        validate_timezone_name("Mars/Olympus")

    tz = resolve_timezone("America/New_York", strict=True)
    assert getattr(tz, "key", "") == "America/New_York"
    with pytest.raises(ValueError, match="无法解析配置的时区"):
        resolve_timezone("Invalid/Zone", strict=True)
    assert getattr(resolve_timezone("", strict=False), "key", "") == "Asia/Shanghai"


@pytest.mark.django_db
def test_common_metrics_store_atomic_counters():
    reset_runtime_counter("unit_test_counter_a")
    reset_runtime_counter("unit_test_counter_b")
    assert get_runtime_counter("unit_test_counter_a") == 0

    assert incr_runtime_counter("unit_test_counter_a", 1) == 1
    assert incr_runtime_counter("unit_test_counter_a", 4) == 5
    assert incr_runtime_counter("unit_test_counter_b", 2) == 2

    batch = get_runtime_counters(["unit_test_counter_a", "unit_test_counter_b", "missing_counter"])
    assert batch == {"unit_test_counter_a": 5, "unit_test_counter_b": 2}

    reset_runtime_counter("unit_test_counter_a")
    assert get_runtime_counter("unit_test_counter_a") == 0


def test_common_secrets_and_five_module_delegation():
    # Direct primitive test: encrypt -> preserve on empty/masked -> explicit clear -> nested headers
    raw = {
        "api_key": "sk-secret-value-9999",
        "headers": {"Authorization": "Bearer super-secret-token", "X-Env": "prod"},
        "endpoint": "https://api.example.invalid",
    }
    enc = encrypt_config_dict(raw, sensitive_keys=frozenset({"api_key"}))
    assert str(enc["api_key"]).startswith(ENC_PREFIX)
    assert str(enc["headers"]["Authorization"]).startswith(ENC_PREFIX)
    assert enc["headers"]["X-Env"] == "prod"

    # Masked output hides secrets cleanly
    masked = mask_config_dict(enc, sensitive_keys=frozenset({"api_key"}))
    assert "sk-secret" not in masked["api_key"] and "****" in masked["api_key"]
    assert "super-secret" not in masked["headers"]["Authorization"] and "****" in masked["headers"]["Authorization"]

    # Partial update with empty or masked placeholder preserves existing ciphertext
    updated = encrypt_config_dict(
        {"api_key": "", "headers": {"Authorization": masked["headers"]["Authorization"], "X-Env": "staging"}},
        sensitive_keys=frozenset({"api_key"}),
        existing_config=enc,
        preserve_empty=True,
    )
    dec = decrypt_config_dict(updated)
    assert dec["api_key"] == "sk-secret-value-9999"
    assert dec["headers"]["Authorization"] == "Bearer super-secret-token"
    assert dec["headers"]["X-Env"] == "staging"

    # Explicit clear_keys removes stored secret
    cleared = encrypt_config_dict(
        {"api_key": ""},
        sensitive_keys=frozenset({"api_key"}),
        existing_config=enc,
        preserve_empty=True,
        clear_keys={"api_key"},
    )
    assert cleared["api_key"] == ""

    # Verify all 5 domain crypto facades delegate properly with their exact contracts
    # (including AGENTS.md Rule 8 empty/masked preservation + explicit clear_keys)
    for enc_fn, dec_fn, mask_fn, sample_cfg, secret_field in [
        (encrypt_connector_config, decrypt_connector_config, mask_connector_config, {"secret": "conn-sec-123456"}, "secret"),
        (encrypt_identity_config, decrypt_identity_config, mask_identity_config, {"app_secret": "id-sec-123456"}, "app_secret"),
        (encrypt_channel_config, decrypt_channel_config, mask_channel_config, {"secret": "ch-sec-123456"}, "secret"),
        (encrypt_provider_config, decrypt_provider_config, mask_provider_config, {"api_key": "ai-sec-123456"}, "api_key"),
        (encrypt_cmdb_config, decrypt_cmdb_config, mask_cmdb_config, {"token": "cmdb-sec-123456"}, "token"),
    ]:
        e = enc_fn(sample_cfg)
        assert str(e[secret_field]).startswith(ENC_PREFIX)
        m = mask_fn(e)
        assert "123456" not in m[secret_field] and "****" in m[secret_field]
        d = dec_fn(e)
        assert d[secret_field] == sample_cfg[secret_field]
        # Empty string and masked placeholder MUST preserve existing ciphertext
        preserved_empty = enc_fn({secret_field: ""}, e)
        assert preserved_empty[secret_field] == e[secret_field]
        preserved_masked = enc_fn({secret_field: m[secret_field]}, e)
        assert preserved_masked[secret_field] == e[secret_field]


def test_http_delivery_classification_sensitive_headers_hmac_and_time_windows():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    import requests

    from apps.common.matchers import evaluate_matchers, resolve_matcher_field
    from apps.common.reliability import (
        DeliveryDisposition,
        classify_http_delivery_exception,
    )
    from apps.common.secrets import mask_request_headers, mask_sensitive_kv_dict
    from apps.common.timezones import (
        is_in_daily_time_window,
        parse_hhmm,
        parse_hhmm_minutes,
    )
    from apps.integrations.crypto import sign_hmac_sha256, verify_hmac_sha256
    from apps.notifications.preferences import normalize_user_notification_prefs

    # 1. HTTP delivery disposition (BE-P1-2)
    assert classify_http_delivery_exception(requests.ConnectTimeout("connect timed out")) == DeliveryDisposition.EXPLICIT_REJECT
    assert classify_http_delivery_exception(requests.ReadTimeout("read timed out")) == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT
    assert classify_http_delivery_exception(ConnectionResetError("reset by peer")) == DeliveryDisposition.AMBIGUOUS_IN_FLIGHT

    # 2. Sensitive header & kv masking (BE-P2-1) + HMAC signing (BE-P2-5)
    masked_headers = mask_request_headers(
        {
            "X-Api-Key": "super-secret-apikey-1234",
            "Password": "my-db-password",
            "X-Custom-Trace": "trace-abc",
        }
    )
    assert "super-secret" not in masked_headers["X-Api-Key"] and "****" in masked_headers["X-Api-Key"]
    assert "my-db-password" not in masked_headers["Password"] and "****" in masked_headers["Password"]
    assert masked_headers["X-Custom-Trace"] == "trace-abc"

    masked_kv = mask_sensitive_kv_dict({"token": "tok-abcdef1234", "env": "prod"})
    assert "abcdef" not in masked_kv["token"] and "****" in masked_kv["token"]
    assert masked_kv["env"] == "prod"

    sig = sign_hmac_sha256(b'{"hello":"world"}', "hmac-secret")
    assert sig.startswith("sha256=")
    assert verify_hmac_sha256(b'{"hello":"world"}', "hmac-secret", sig) is True

    # 3. Unified time-window & strict preference timezone validation (BE-P2-7)
    assert parse_hhmm("23:30") == (23, 30)
    assert parse_hhmm("24:00") is None
    assert parse_hhmm_minutes("24:00", allow_2400=True) == 1440

    sh = ZoneInfo("Asia/Shanghai")
    # Overnight window 23:00 -> 08:00
    assert is_in_daily_time_window(datetime(2026, 12, 19, 23, 30, tzinfo=sh), (23, 0), (8, 0)) is True
    assert is_in_daily_time_window(datetime(2026, 12, 20, 2, 15, tzinfo=sh), (23, 0), (8, 0)) is True
    assert is_in_daily_time_window(datetime(2026, 12, 20, 10, 0, tzinfo=sh), (23, 0), (8, 0)) is False

    with pytest.raises(ValueError, match="无效的 IANA 时区"):
        normalize_user_notification_prefs({"timezone_name": "Invalid/Planet"}, strict=True)
    with pytest.raises(ValueError, match="无效的免打扰开始时间"):
        normalize_user_notification_prefs({"quiet_start_time": "99:99"}, strict=True)

    # 4. Shared matcher field resolver (BE-P2-2 / BE-P3-1)
    ev = {"title": "CPU High", "severity": "P1", "source": "Prometheus", "labels": {"service": "pay"}}
    assert resolve_matcher_field(ev, "source") == "Prometheus"
    assert resolve_matcher_field(ev, "service") == "pay"
    assert evaluate_matchers([{"key": "source", "op": "=", "value": "Prometheus"}], ev) is True


@pytest.mark.django_db
def test_effective_superuser_excludes_api_key_and_expire_stale_leased_rows():
    from unittest.mock import patch

    import requests

    from apps.common.reliability import expire_stale_leased_rows
    from apps.openplatform.dispatcher import execute_outbound_delivery
    from apps.workspace.permissions import is_effective_superuser

    su = Users.objects.create_user(
        username="prim_su_ak_test",
        password="StrongPassword!123",
        is_superuser=True,
        is_staff=True,
    )
    assert is_effective_superuser(su) is True
    su._bubusentry_api_key = object()
    assert is_effective_superuser(su) is False

    # Verify expire_stale_leased_rows + openplatform ReadTimeout -> UNKNOWN (BE-P1-2 & BE-P2-11)
    ws = Workspace.objects.create(name="Prim Timeout WS", slug="prim-timeout-ws")
    conn = OutboundConnector.objects.create(
        workspace=ws,
        name="Timeout Hook",
        plugin_type="generic_webhook",
        config={"url": "https://timeout.example.invalid/hook"},
        subscribed_events=["alert.created"],
        is_active=True,
        max_retries=3,
    )
    del_timeout = OutboundDelivery.objects.create(
        workspace=ws,
        connector=conn,
        event_id="prim-timeout-1",
        event_type="alert.created",
        resource_type="alert",
        resource_id=1,
        status=OutboundDeliveryStatus.PENDING,
        context_snapshot={"alert": {"title": "x"}},
    )
    with patch("apps.openplatform.dispatcher.requests.request", side_effect=requests.ReadTimeout("read timed out")):
        res = execute_outbound_delivery(del_timeout.id)
    assert res.status == OutboundDeliveryStatus.UNKNOWN
    assert res.next_retry_at is None

    stale_row = OutboundDelivery.objects.create(
        workspace=ws,
        connector=conn,
        event_id="prim-stale-1",
        event_type="alert.created",
        resource_type="alert",
        resource_id=2,
        status=OutboundDeliveryStatus.SENDING,
        lease_token="dead-tok",
        lease_expires_at=timezone.now() - timedelta(seconds=30),
    )
    reaped = expire_stale_leased_rows(
        OutboundDelivery,
        running_status=OutboundDeliveryStatus.SENDING,
        target_status=OutboundDeliveryStatus.UNKNOWN,
        extra_updates={"next_retry_at": None, "error_msg": "lease expired"},
    )
    assert reaped >= 1
    stale_row.refresh_from_db()
    assert stale_row.status == OutboundDeliveryStatus.UNKNOWN
    assert stale_row.lease_token == ""
    assert stale_row.lease_expires_at is None
