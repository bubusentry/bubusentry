"""
Shared asynchronous reliability primitives (AGENTS.md Rules 9 & 10):
  - Atomic lease claim (`claim_leased_row`), renewal (`renew_leased_row`), and token-fenced
    finalization (`finalize_leased_row`) using non-reusable UUID lease tokens and live wall-clock
    lease calculation.
  - Post-commit dispatch helper (`schedule_after_commit`) for transactional outbox wakeups.
  - Shared external delivery outcome semantics (`DeliveryDisposition`).

Scope boundary: purely technical execution & fencing mechanics. All business policies, user
configurations, routing/recipient decisions, and retry/approval strategies stay in domain apps.
"""
from __future__ import annotations

import logging
import smtplib
import socket
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
import json
from typing import Any, Callable, Mapping

import requests
from django.db import transaction
from django.db.models import Exists, F, Q
from django.utils import timezone

logger = logging.getLogger(__name__)


class DeliveryDisposition(str, Enum):
    """Canonical classification for external delivery failures & interruptions."""

    EXPLICIT_REJECT = "explicit_reject"  # Target rejected or failed before send -> retriable
    AMBIGUOUS_IN_FLIGHT = "ambiguous_in_flight"  # Worker lost lease mid-send -> needs operator review
    MANUAL_STOP = "manual_stop"  # Operator explicitly marked failed/terminated -> no auto-retry


_DEFAULT_EXTERNAL_ID_KEYS: tuple[str, ...] = (
    "external_message_id",
    "message_id",
    "msgid",
    "msg_id",
    "delivery_id",
    "deliveryId",
    "request_id",
    "requestId",
    "RequestId",
    "biz_id",
    "BizId",
    "call_id",
    "CallId",
    "processQueryKey",
    "outTrackId",
    "task_id",
    "job_id",
    "queue_id",
    "SerialNo",
    "id",
)

_RECEIPT_REJECT_STATES = frozenset(
    {"failed", "failure", "error", "rejected", "denied", "refused", "invalid", "undeliverable"}
)
_RECEIPT_UNKNOWN_STATES = frozenset(
    {"unknown", "uncertain", "ambiguous", "indeterminate", "unconfirmed", "timeout"}
)
_RECEIPT_ACCEPTED_STATES = frozenset(
    {"accepted", "queued", "pending", "enqueued", "submitted", "processing", "in_progress", "scheduled"}
)
_RECEIPT_CONFIRMED_STATES = frozenset(
    {"delivered", "sent", "completed", "succeeded", "success", "done", "ok"}
)


@dataclass(frozen=True)
class HttpDeliveryReceipt:
    """
    Vendor-agnostic HTTP delivery receipt parsed strictly from transport status, headers, and body.
    Distinguishes:
      - `success`: explicit delivery / creation confirmation evidence
      - `accepted`: external peer accepted/queued (e.g. HTTP 202 or unconfirmed generic 2xx)
      - `failed`: explicit HTTP or receipt-body rejection (retriable)
      - `unknown`: ambiguous timeout / uncertain receipt (no blind auto-retry; requires manual verify)
    """

    ok: bool
    delivery_status: str  # "success" | "accepted" | "failed" | "unknown"
    external_id: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    error_msg: str = ""


def _extract_receipt_external_id(
    body: dict[str, Any] | None,
    headers: Mapping[str, str] | None,
    external_id_keys: tuple[str, ...] = _DEFAULT_EXTERNAL_ID_KEYS,
) -> str:
    if isinstance(body, dict):
        containers: list[dict[str, Any]] = [body]
        nested_data = body.get("data")
        if isinstance(nested_data, dict):
            containers.append(nested_data)
        nested_result = body.get("result")
        if isinstance(nested_result, dict):
            containers.append(nested_result)
        for container in containers:
            for key in external_id_keys:
                val = container.get(key)
                if val is not None and not isinstance(val, (dict, list, bool)):
                    cleaned = str(val).strip()
                    if cleaned:
                        return cleaned[:128]
    if headers:
        lowered = {str(k).lower(): str(v).strip() for k, v in headers.items() if str(v or "").strip()}
        for hkey in ("x-message-id", "x-delivery-id", "x-request-id", "x-correlation-id"):
            if lowered.get(hkey):
                return lowered[hkey][:128]
    return ""


def _parse_json_object(response_text: str) -> dict[str, Any] | None:
    raw = str(response_text or "").strip()
    if not raw or not raw.startswith("{"):
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def classify_http_delivery_receipt(
    status_code: int,
    response_text: str = "",
    headers: Mapping[str, str] | None = None,
    *,
    external_id_keys: tuple[str, ...] = _DEFAULT_EXTERNAL_ID_KEYS,
) -> HttpDeliveryReceipt:
    """
    Classify an HTTP delivery response strictly by concrete evidence (AGENTS.md Principle 6 & Rule 9).
    NEVER promotes generic 2xx (`202`, `200 {}`, `204 ""`, `{"state":"queued"}`) into confirmed `success`.
    """
    code = int(status_code or 0)
    body = _parse_json_object(response_text)
    ext_id = _extract_receipt_external_id(body, headers, external_id_keys=external_id_keys)
    base_evidence: dict[str, Any] = {"http_status": code}
    if ext_id:
        base_evidence["external_message_id"] = ext_id

    # 1. Ambiguous HTTP timeout status codes -> UNKNOWN (never blind auto-retry)
    if code in (408, 504):
        return HttpDeliveryReceipt(
            ok=False,
            delivery_status="unknown",
            external_id=ext_id,
            evidence={
                **base_evidence,
                "source": "http_timeout_status",
                "manual_verification_required": True,
            },
            error_msg=f"HTTP {code}（网关/请求超时，外部处理结果未知，请核对后再决定是否重试）",
        )

    # 2. Explicit non-2xx rejection -> FAILED
    if code < 200 or code >= 300:
        detail = ""
        if isinstance(body, dict):
            detail = str(body.get("error") or body.get("message") or body.get("errmsg") or body.get("msg") or "").strip()
        return HttpDeliveryReceipt(
            ok=False,
            delivery_status="failed",
            external_id=ext_id,
            evidence={**base_evidence, "source": "http_non_2xx"},
            error_msg=f"HTTP {code}: {detail[:200]}" if detail else f"HTTP {code}",
        )

    # 3. Inspect structured JSON receipt body on 2xx
    state_token = ""
    if isinstance(body, dict):
        for state_key in ("delivery_status", "state", "status", "result"):
            raw_sv = body.get(state_key)
            if isinstance(raw_sv, str) and raw_sv.strip():
                state_token = raw_sv.strip().lower()
                break

        # 3a. Explicit rejection inside 2xx JSON body
        errcode_val = body.get("errcode") if "errcode" in body else body.get("error_code")
        nonzero_errcode = False
        if errcode_val is not None and not isinstance(errcode_val, bool):
            try:
                nonzero_errcode = int(errcode_val) != 0
            except (TypeError, ValueError):
                nonzero_errcode = bool(str(errcode_val).strip() not in ("", "0", "OK", "ok"))

        if (
            body.get("ok") is False
            or body.get("success") is False
            or state_token in _RECEIPT_REJECT_STATES
            or (nonzero_errcode and body.get("ok") is not True and body.get("success") is not True)
        ):
            reason = str(
                body.get("error")
                or body.get("errmsg")
                or body.get("message")
                or body.get("msg")
                or state_token
                or f"errcode={errcode_val}"
            ).strip()
            ev = {**base_evidence, "source": "receipt_body_rejected"}
            if state_token:
                ev["receipt_state"] = state_token
            return HttpDeliveryReceipt(
                ok=False,
                delivery_status="failed",
                external_id=ext_id,
                evidence=ev,
                error_msg=f"目标回执拒绝：{reason[:200]}",
            )

        # 3b. Explicit unknown / uncertain receipt inside 2xx JSON body
        if state_token in _RECEIPT_UNKNOWN_STATES:
            return HttpDeliveryReceipt(
                ok=False,
                delivery_status="unknown",
                external_id=ext_id,
                evidence={
                    **base_evidence,
                    "source": "receipt_body_unknown",
                    "receipt_state": state_token,
                    "manual_verification_required": True,
                },
                error_msg=f"目标回执状态未知 ({state_token})，需人工核对后决定是否重试",
            )

    # 4. RFC 9110 §15.3.3: HTTP 202 explicitly means accepted for async processing, NEVER final delivery
    if code == 202:
        ev = {**base_evidence, "source": "http_202_accepted", "confirmed_delivery": False}
        if state_token:
            ev["receipt_state"] = state_token
        return HttpDeliveryReceipt(
            ok=True,
            delivery_status="accepted",
            external_id=ext_id,
            evidence=ev,
        )

    # 5. Inspect 2xx != 202 JSON confirmation vs async acceptance
    if isinstance(body, dict):
        if state_token in _RECEIPT_ACCEPTED_STATES or (
            body.get("accepted") is True
            and body.get("delivered") is not True
            and state_token not in _RECEIPT_CONFIRMED_STATES
        ):
            ev = {**base_evidence, "source": "receipt_body_accepted", "confirmed_delivery": False}
            if state_token:
                ev["receipt_state"] = state_token
            return HttpDeliveryReceipt(
                ok=True,
                delivery_status="accepted",
                external_id=ext_id,
                evidence=ev,
            )

        explicit_zero_code = (
            ("errcode" in body and body.get("errcode") == 0)
            or ("code" in body and body.get("code") == 0)
            or ("StatusCode" in body and body.get("StatusCode") == 0)
            or (str(body.get("Code") or "").upper() == "OK")
        )
        if (
            body.get("delivered") is True
            or body.get("ok") is True
            or body.get("success") is True
            or state_token in _RECEIPT_CONFIRMED_STATES
            or explicit_zero_code
            or code == 201
        ):
            ev = {
                **base_evidence,
                "source": "http_201_created" if code == 201 else "receipt_body_confirmed",
                "confirmed_delivery": True,
            }
            if state_token:
                ev["receipt_state"] = state_token
            return HttpDeliveryReceipt(
                ok=True,
                delivery_status="success",
                external_id=ext_id,
                evidence=ev,
            )

        # Bare JSON object without confirmation evidence (e.g. `200 {}` or `200 {"received": true}`) -> accepted
        return HttpDeliveryReceipt(
            ok=True,
            delivery_status="accepted",
            external_id=ext_id,
            evidence={
                **base_evidence,
                "source": "http_2xx_unconfirmed_receipt",
                "confirmed_delivery": False,
            },
        )

    # 6. Non-JSON / plain-text 2xx responses
    plain = str(response_text or "").strip().lower()
    if plain in _RECEIPT_REJECT_STATES:
        return HttpDeliveryReceipt(
            ok=False,
            delivery_status="failed",
            external_id=ext_id,
            evidence={**base_evidence, "source": "receipt_text_rejected", "receipt_state": plain},
            error_msg=f"目标文本回执拒绝：{plain}",
        )
    if plain in _RECEIPT_UNKNOWN_STATES:
        return HttpDeliveryReceipt(
            ok=False,
            delivery_status="unknown",
            external_id=ext_id,
            evidence={
                **base_evidence,
                "source": "receipt_text_unknown",
                "receipt_state": plain,
                "manual_verification_required": True,
            },
            error_msg=f"目标文本回执未知 ({plain})",
        )
    if plain in _RECEIPT_ACCEPTED_STATES:
        return HttpDeliveryReceipt(
            ok=True,
            delivery_status="accepted",
            external_id=ext_id,
            evidence={**base_evidence, "source": "receipt_text_accepted", "receipt_state": plain, "confirmed_delivery": False},
        )
    if code == 201:
        return HttpDeliveryReceipt(
            ok=True,
            delivery_status="success",
            external_id=ext_id,
            evidence={**base_evidence, "source": "http_201_created", "confirmed_delivery": True},
        )
    if code == 200 and plain in _RECEIPT_CONFIRMED_STATES:
        return HttpDeliveryReceipt(
            ok=True,
            delivery_status="success",
            external_id=ext_id,
            evidence={**base_evidence, "source": "http_200_text_confirmed", "receipt_state": plain, "confirmed_delivery": True},
        )

    # Bare 200 "" / 204 "" / arbitrary unconfirmed text -> ACCEPTED (never claim confirmed delivery!)
    return HttpDeliveryReceipt(
        ok=True,
        delivery_status="accepted",
        external_id=ext_id,
        evidence={
            **base_evidence,
            "source": "http_2xx_unconfirmed_receipt",
            "confirmed_delivery": False,
        },
    )


def classify_http_delivery_exception(exc: Exception) -> DeliveryDisposition:
    """
    Classify an outbound HTTP exception into explicit non-delivery vs ambiguous in-flight receipt:
      - ConnectTimeout / URL / SSL / DNS / connection-refused -> EXPLICIT_REJECT (never reached peer, retriable).
      - ReadTimeout / ChunkedEncodingError / post-send disconnect -> AMBIGUOUS_IN_FLIGHT (enter UNKNOWN).
    """
    if isinstance(
        exc,
        (
            requests.ConnectTimeout,
            requests.exceptions.SSLError,
            requests.exceptions.InvalidURL,
            requests.exceptions.MissingSchema,
        ),
    ):
        return DeliveryDisposition.EXPLICIT_REJECT
    if isinstance(
        exc,
        (
            requests.ReadTimeout,
            requests.exceptions.ChunkedEncodingError,
            TimeoutError,
            socket.timeout,
            requests.exceptions.Timeout,
        ),
    ):
        return DeliveryDisposition.AMBIGUOUS_IN_FLIGHT
    msg = str(exc).lower()
    if any(
        tok in msg
        for tok in (
            "remotedisconnected",
            "connection aborted",
            "connection reset",
            "broken pipe",
            "read timed out",
            "protocolerror",
        )
    ):
        return DeliveryDisposition.AMBIGUOUS_IN_FLIGHT
    if any(
        tok in msg
        for tok in (
            "failed to establish a new connection",
            "nameresolutionerror",
            "connection refused",
            "newconnectionerror",
            "nodename nor servname",
        )
    ):
        return DeliveryDisposition.EXPLICIT_REJECT
    if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
        return DeliveryDisposition.AMBIGUOUS_IN_FLIGHT
    return DeliveryDisposition.EXPLICIT_REJECT


def classify_smtp_delivery_exception(exc: Exception) -> DeliveryDisposition:
    """
    Classify an SMTP delivery exception into explicit rejection vs ambiguous in-flight receipt:
      - Connect/Auth/Sender/Recipient/Data rejection -> EXPLICIT_REJECT (retriable).
      - Timeout or server disconnect mid-send -> AMBIGUOUS_IN_FLIGHT (enter UNKNOWN).
    """
    if isinstance(
        exc,
        (
            smtplib.SMTPConnectError,
            smtplib.SMTPAuthenticationError,
            smtplib.SMTPSenderRefused,
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPDataError,
            ConnectionRefusedError,
            socket.gaierror,
        ),
    ):
        return DeliveryDisposition.EXPLICIT_REJECT
    if isinstance(
        exc,
        (
            TimeoutError,
            socket.timeout,
            smtplib.SMTPServerDisconnected,
            ConnectionResetError,
            BrokenPipeError,
        ),
    ):
        return DeliveryDisposition.AMBIGUOUS_IN_FLIGHT
    return DeliveryDisposition.EXPLICIT_REJECT


@dataclass(frozen=True)
class ClaimResult:
    """Result of an atomic leased-row claim."""

    claimed: bool
    lease_token: str
    claimed_at: datetime
    lease_expires_at: datetime


def _assert_single_table_filters(model, extra_filters: dict[str, Any] | None) -> None:
    """
    Reject cross-table relation lookups in `extra_filters`.
    Django compiles `QuerySet.update()` with JOINs into `UPDATE ... WHERE id IN (SELECT ...)`,
    which breaks atomic CAS under PostgreSQL READ COMMITTED. Use `exists_checks=[Exists(...)]` instead.
    """
    if not extra_filters:
        return
    for key in extra_filters:
        if "__" not in key:
            continue
        root_field = key.split("__", 1)[0]
        try:
            field_obj = model._meta.get_field(root_field)
        except Exception:
            continue
        if getattr(field_obj, "is_relation", False):
            raise ValueError(
                f"Cross-table JOIN filter '{key}' is forbidden in leased-row UPDATE "
                f"(breaks PostgreSQL READ COMMITTED CAS); pass an Exists(...) in `exists_checks` instead."
            )


def claim_leased_row(
    model,
    pk: int,
    *,
    running_status: str,
    claimable_q: Q,
    lease_seconds: int = 60,
    status_field: str = "status",
    lease_token_field: str = "lease_token",
    lease_expires_field: str = "lease_expires_at",
    attempt_field: str | None = "attempt_count",
    max_attempts: int | None = None,
    extra_filters: dict[str, Any] | None = None,
    exists_checks: list[Exists] | None = None,
    extra_updates: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> ClaimResult:
    """
    Atomically claim a single row with a fresh, non-reusable UUID `lease_token` and live clock lease.
    Returns `ClaimResult(claimed=True, ...)` iff the single-table conditional SQL UPDATE matched 1 row.
    """
    _assert_single_table_filters(model, extra_filters)
    claim_ts = now or timezone.now()
    lease_ttl = max(5, int(lease_seconds or 60))
    lease_until = claim_ts + timedelta(seconds=lease_ttl)
    token = uuid.uuid4().hex

    qs = model.objects.filter(pk=pk).filter(claimable_q)
    if extra_filters:
        qs = qs.filter(**extra_filters)
    if exists_checks:
        for exists_expr in exists_checks:
            qs = qs.filter(exists_expr)
    if attempt_field and max_attempts is not None:
        qs = qs.filter(**{f"{attempt_field}__lt": int(max_attempts)})

    updates: dict[str, Any] = {
        status_field: running_status,
        lease_token_field: token,
        lease_expires_field: lease_until,
    }
    if attempt_field:
        updates[attempt_field] = F(attempt_field) + 1
    if extra_updates:
        updates.update(extra_updates)

    updated = qs.update(**updates)
    return ClaimResult(
        claimed=bool(updated),
        lease_token=token if updated else "",
        claimed_at=claim_ts,
        lease_expires_at=lease_until,
    )


def renew_leased_row(
    model,
    pk: int,
    lease_token: str,
    *,
    running_status: str,
    lease_seconds: int = 60,
    status_field: str = "status",
    lease_token_field: str = "lease_token",
    lease_expires_field: str = "lease_expires_at",
    extra_filters: dict[str, Any] | None = None,
    exists_checks: list[Exists] | None = None,
    extra_updates: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    """Renew an active lease fenced strictly on `(pk, running_status, lease_token)`."""
    if not lease_token:
        return False
    _assert_single_table_filters(model, extra_filters)
    ts = now or timezone.now()
    lease_ttl = max(5, int(lease_seconds or 60))
    filters: dict[str, Any] = {
        "pk": pk,
        status_field: running_status,
        lease_token_field: lease_token,
    }
    if extra_filters:
        filters.update(extra_filters)
    qs = model.objects.filter(**filters)
    if exists_checks:
        for exists_expr in exists_checks:
            qs = qs.filter(exists_expr)
    updates: dict[str, Any] = {
        lease_expires_field: ts + timedelta(seconds=lease_ttl),
    }
    if extra_updates:
        updates.update(extra_updates)
    return bool(qs.update(**updates))


def finalize_leased_row(
    model,
    pk: int,
    lease_token: str,
    *,
    running_status: str,
    target_status: str,
    status_field: str = "status",
    lease_token_field: str = "lease_token",
    lease_expires_field: str = "lease_expires_at",
    extra_filters: dict[str, Any] | None = None,
    exists_checks: list[Exists] | None = None,
    extra_updates: dict[str, Any] | None = None,
) -> bool:
    """
    Transition a leased row to `target_status` and release `lease_token` / `lease_expires_at`,
    fenced strictly on `(pk, running_status, lease_token)`. Returns False if lease was lost.
    """
    if not lease_token:
        return False
    _assert_single_table_filters(model, extra_filters)
    filters: dict[str, Any] = {
        "pk": pk,
        status_field: running_status,
        lease_token_field: lease_token,
    }
    if extra_filters:
        filters.update(extra_filters)
    qs = model.objects.filter(**filters)
    if exists_checks:
        for exists_expr in exists_checks:
            qs = qs.filter(exists_expr)
    updates: dict[str, Any] = {
        status_field: target_status,
        lease_token_field: "",
        lease_expires_field: None,
    }
    if extra_updates:
        updates.update(extra_updates)
    return bool(qs.update(**updates))


def expire_stale_leased_rows(
    model,
    *,
    running_status: str,
    target_status: str,
    now: datetime | None = None,
    stale_cutoff: datetime | None = None,
    status_field: str = "status",
    lease_token_field: str = "lease_token",
    lease_expires_field: str = "lease_expires_at",
    created_at_field: str = "created_at",
    extra_filters: dict[str, Any] | None = None,
    exists_checks: list[Exists] | None = None,
    extra_updates: dict[str, Any] | None = None,
) -> int:
    """
    Atomically transition expired-lease rows from `running_status` to `target_status` via a single-table
    conditional UPDATE, clearing `lease_token` & `lease_expires_at` so stale writebacks affect 0 rows.
    """
    _assert_single_table_filters(model, extra_filters)
    ts = now or timezone.now()
    lease_q = Q(**{f"{lease_expires_field}__lte": ts})
    if stale_cutoff is not None:
        lease_q |= Q(**{f"{lease_expires_field}__isnull": True, f"{created_at_field}__lte": stale_cutoff})
    else:
        lease_q |= Q(**{f"{lease_expires_field}__isnull": True})

    qs = model.objects.filter(**{status_field: running_status}).filter(lease_q)
    if extra_filters:
        qs = qs.filter(**extra_filters)
    if exists_checks:
        for exists_expr in exists_checks:
            qs = qs.filter(exists_expr)

    updates: dict[str, Any] = {
        status_field: target_status,
        lease_token_field: "",
        lease_expires_field: None,
    }
    if extra_updates:
        updates.update(extra_updates)
    return int(qs.update(**updates))


def schedule_after_commit(callback: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    """
    Schedule a non-transactional wakeup (e.g. Celery enqueue) strictly AFTER the enclosing
    DB transaction commits. Exceptions during the wakeup are logged so they never poison
    request responses; durable outbox rows remain recoverable by Beat scanners.
    """

    def _run():
        try:
            callback(*args, **kwargs)
        except Exception as exc:
            logger.warning(
                "Post-commit wakeup %s failed (durable outbox row will be recovered by Beat): %s",
                getattr(callback, "__name__", repr(callback)),
                exc,
            )

    transaction.on_commit(_run)
