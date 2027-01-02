import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, models, transaction

from .crypto_config import decrypt_channel_config

logger = logging.getLogger(__name__)


class NotificationChannelType(models.TextChoices):
    WECOM_BOT = "wecom_bot", "企业微信群机器人（Webhook）"
    WECOM_AIBOT = "wecom_aibot", "企业微信智能机器人（长连接）"
    WECOM_APP = "wecom_app", "企业微信自建应用（个人+交互卡片）"
    DINGTALK = "dingtalk", "钉钉群机器人"
    DINGTALK_STREAM = "dingtalk_stream", "钉钉 Stream 长连接机器人（双向卡片）"
    FEISHU = "feishu", "飞书群机器人"
    FEISHU_WS = "feishu_ws", "飞书长连接机器人（WebSocket 双向卡片）"
    SLACK_APP = "slack_app", "Slack 双向协同应用（Block Kit + Socket/HTTP）"
    SMS = "sms", "短信强叫醒（阿里云/腾讯云/HTTP）"
    VOICE_CALL = "voice_call", "语音电话外呼（阿里云/腾讯云/HTTP）"
    EMAIL = "email", "SMTP 邮件"
    WEBHOOK = "webhook", "通用 Outbound Webhook"


class GatewayConnectionStatus(models.TextChoices):
    OFFLINE = "offline", "离线"
    CONNECTING = "connecting", "连接中"
    CONNECTED = "connected", "在线"
    RECONNECTING = "reconnecting", "重连中"
    ERROR = "error", "异常"


class GatewayCommandStatus(models.TextChoices):
    PENDING = "pending", "待发送"
    PROCESSING = "processing", "发送中"
    SUCCEEDED = "succeeded", "已发送"
    FAILED = "failed", "发送失败"


class NotificationLogStatus(models.TextChoices):
    PENDING = "pending", "待发送"
    ACCEPTED = "accepted", "外部已受理"
    SUCCESS = "success", "确认送达"
    FAILED = "failed", "发送失败"
    UNKNOWN = "unknown", "结果未知（待核对）"
    SKIPPED = "skipped", "策略跳过"


class UserNotificationProfile(models.Model):
    """
    Non-intrusive external IM identity mapping for Users (without modifying core.system.Users).
    WeCom callback & personal dispatch prioritize `wecom_userid`.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notification_profile",
        verbose_name="系统用户",
    )
    wecom_userid = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        verbose_name="企业微信 UserID",
    )
    dingtalk_userid = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        verbose_name="钉钉 UserID",
    )
    feishu_userid = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        verbose_name="飞书 UserID",
    )
    external_identities = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="扩展平台外部身份映射（如 telegram/slack/custom）",
    )
    preferences_json = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="个人通知偏好与免打扰策略",
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "user_notification_profiles"
        verbose_name = "用户外部通知账号映射"
        verbose_name_plural = verbose_name

    def __str__(self) -> str:
        return f"Profile(user={self.user_id}, wecom={self.wecom_userid})"

    def save(self, *args, **kwargs):
        from_service = bool(kwargs.pop("_from_identity_service", False))
        super().save(*args, **kwargs)
        if not from_service and self.user_id:
            _best_effort_mirror_profile_to_authoritative_table(self)

    def delete(self, *args, **kwargs):
        """Atomically revoke all authoritative external identities whenever the profile is deleted (WR-01)."""
        uid = self.user_id
        with transaction.atomic():
            if uid:
                UserExternalIdentity.objects.filter(user_id=uid).delete()
            return super().delete(*args, **kwargs)


class UserExternalIdentity(models.Model):
    """
    Authoritative, DB-indexed external identity binding for a BubuSentry user (WR-01 / AGENTS.md Rule 11).
    Enforces atomic global uniqueness per `(provider, external_user_id)` and single binding per `(user, provider)`.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="external_identity_bindings",
        verbose_name="系统用户",
    )
    provider = models.CharField(
        max_length=64,
        db_index=True,
        verbose_name="外部身份命名空间",
    )
    external_user_id = models.CharField(
        max_length=128,
        verbose_name="外部用户标识",
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "user_external_identities"
        verbose_name = "用户外部身份权威映射"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "external_user_id"],
                name="uniq_ext_identity_provider_uid",
            ),
            models.UniqueConstraint(
                fields=["user", "provider"],
                name="uniq_ext_identity_user_provider",
            ),
        ]
        indexes = [
            models.Index(fields=["provider", "external_user_id"], name="idx_ext_ident_prov_uid"),
        ]

    def __str__(self) -> str:
        return f"ExtIdentity(user={self.user_id}, {self.provider}={self.external_user_id})"


class ExternalIdentityConflictError(ValueError):
    """Raised when attempting to bind an external identity already owned by another user."""

    def __init__(self, errors: dict[str, list[str]], message: str = ""):
        self.errors = errors
        if not message:
            flat = [msg for msgs in errors.values() for msg in msgs]
            message = "；".join(flat) or "外部身份已被其他账号绑定，禁止重复绑定。"
        super().__init__(message)


LEGACY_IDENTITY_COLUMN_MAP: dict[str, str] = {
    "wecom": "wecom_userid",
    "dingtalk": "dingtalk_userid",
    "feishu": "feishu_userid",
}
LEGACY_COLUMN_TO_PROVIDER: dict[str, str] = {v: k for k, v in LEGACY_IDENTITY_COLUMN_MAP.items()}


def normalize_identity_provider(provider: str) -> str:
    """Resolve any plugin channel_type or platform alias to its canonical external identity namespace."""
    raw = str(provider or "").strip().lower()
    if not raw:
        return ""
    if raw in LEGACY_IDENTITY_COLUMN_MAP:
        return raw
    try:
        from apps.notifications.plugins.registry import channel_plugin_registry

        plugin = channel_plugin_registry.get_or_none(raw)
        if plugin is not None:
            ident = plugin.identity_provider()
            if ident:
                return ident.lower()
            return plugin.platform_key().lower()
    except Exception:
        logger.debug("Failed to resolve plugin platform key for channel_type=%s", raw, exc_info=True)
    for prefix in LEGACY_IDENTITY_COLUMN_MAP:
        if raw.startswith(f"{prefix}_"):
            return prefix
    return raw


def _best_effort_mirror_profile_to_authoritative_table(profile: UserNotificationProfile) -> None:
    """
    Keep `UserExternalIdentity` in sync when legacy code/fixtures save `UserNotificationProfile` via raw ORM.
    Never overwrites another user's authoritative binding (preserves DB uniqueness & ambiguity detection).
    """
    desired: dict[str, str] = {}
    if isinstance(profile.external_identities, dict):
        for raw_prov, raw_uid in profile.external_identities.items():
            prov = normalize_identity_provider(str(raw_prov or ""))
            uid = str(raw_uid or "").strip()[:128]
            if prov and uid:
                desired[prov] = uid
    for prov, col in LEGACY_IDENTITY_COLUMN_MAP.items():
        uid = str(getattr(profile, col, "") or "").strip()[:128]
        if uid:
            desired[prov] = uid
    for prov, uid in desired.items():
        try:
            with transaction.atomic():
                if (
                    UserExternalIdentity.objects.exclude(user_id=profile.user_id)
                    .filter(provider=prov, external_user_id=uid)
                    .exists()
                ):
                    continue
                UserExternalIdentity.objects.update_or_create(
                    user_id=profile.user_id,
                    provider=prov,
                    defaults={"external_user_id": uid},
                )
        except IntegrityError:
            continue


def _project_legacy_columns_from_map(profile: UserNotificationProfile, desired: dict[str, str]) -> list[str]:
    """Isolated compatibility adapter projecting authoritative identities onto legacy profile columns."""
    changed: list[str] = []
    for prov, col in LEGACY_IDENTITY_COLUMN_MAP.items():
        setattr(profile, col, desired.get(prov, ""))
        changed.append(col)
    profile.external_identities = dict(desired)
    changed.append("external_identities")
    return changed


def _extract_legacy_map_from_profile(profile: UserNotificationProfile | None) -> dict[str, str]:
    """Isolated compatibility adapter reading legacy profile columns / JSON when authoritative rows are absent."""
    if not profile:
        return {}
    mapping: dict[str, str] = {}
    if isinstance(profile.external_identities, dict):
        for raw_p, raw_v in profile.external_identities.items():
            p = normalize_identity_provider(str(raw_p or ""))
            v = str(raw_v or "").strip()
            if p and v:
                mapping[p] = v
    for prov, col in LEGACY_IDENTITY_COLUMN_MAP.items():
        v = str(getattr(profile, col, "") or "").strip()
        if v:
            mapping[prov] = v
    return mapping


def get_user_external_identities_map(user, *, profile: UserNotificationProfile | None = None) -> dict[str, str]:
    """
    Return authoritative `{provider: external_user_id}` map for `user`.
    Reuses prefetched `user.external_identity_bindings` cache when present to guarantee O(1) list queries.
    """
    uid = getattr(user, "id", None) if not isinstance(user, int) else user
    if not uid:
        return {}
    mapping: dict[str, str] = {}
    prefetched_cache = getattr(user, "_prefetched_objects_cache", None) if not isinstance(user, int) else None
    if isinstance(prefetched_cache, dict) and "external_identity_bindings" in prefetched_cache:
        rows = prefetched_cache["external_identity_bindings"]
    else:
        rows = UserExternalIdentity.objects.filter(user_id=uid).only("provider", "external_user_id")
    for row in rows:
        if row.provider and row.external_user_id:
            mapping[row.provider] = row.external_user_id
    if not mapping:
        if profile is not None:
            mapping = _extract_legacy_map_from_profile(profile)
        elif not (isinstance(prefetched_cache, dict) and "external_identity_bindings" in prefetched_cache):
            mapping = _extract_legacy_map_from_profile(
                UserNotificationProfile.objects.filter(user_id=uid).first()
            )
    return mapping


def get_users_external_id_map(user_ids: list[int], provider: str) -> dict[int, str]:
    """
    Batch-resolve `{user_id: external_user_id}` for `user_ids` in a single authoritative query
    (with isolated batch legacy-column fallback for raw-ORM fixtures).
    """
    norm_provider = normalize_identity_provider(provider)
    clean_uids = [int(u) for u in (user_ids or []) if u is not None]
    if not norm_provider or not clean_uids:
        return {}

    by_user: dict[int, str] = {}
    for row in UserExternalIdentity.objects.filter(
        user_id__in=clean_uids, provider=norm_provider
    ).only("user_id", "external_user_id"):
        if row.external_user_id:
            by_user[row.user_id] = row.external_user_id.strip()

    missing = [uid for uid in clean_uids if uid not in by_user]
    col = LEGACY_IDENTITY_COLUMN_MAP.get(norm_provider)
    if missing and col:
        for prof in UserNotificationProfile.objects.filter(user_id__in=missing).exclude(**{col: ""}):
            val = str(getattr(prof, col, "") or "").strip()
            if val:
                by_user[prof.user_id] = val
    return by_user


def get_users_external_ids_ordered(user_ids: list[int], provider: str) -> list[str]:
    """
    Batch-resolve external user IDs for `user_ids` in caller-preserved order using the authoritative
    `UserExternalIdentity` table (with isolated legacy-column fallback for raw-ORM fixtures).
    """
    clean_uids = [int(u) for u in (user_ids or []) if u is not None]
    if not clean_uids:
        return []
    by_user = get_users_external_id_map(clean_uids, provider)
    ordered: list[str] = []
    seen: set[str] = set()
    for uid in clean_uids:
        ext_id = by_user.get(uid, "")
        if ext_id and ext_id not in seen:
            seen.add(ext_id)
            ordered.append(ext_id)
    return ordered


def revoke_user_external_identities(user) -> None:
    """Atomically revoke all external identity bindings for `user` across authoritative table & profile."""
    uid = getattr(user, "id", None) if not isinstance(user, int) else user
    if not uid:
        return
    with transaction.atomic():
        UserExternalIdentity.objects.filter(user_id=uid).delete()
        prof = UserNotificationProfile.objects.select_for_update().filter(user_id=uid).first()
        if prof is not None:
            fields = _project_legacy_columns_from_map(prof, {})
            prof.save(update_fields=[*fields, "updated_at"], _from_identity_service=True)


def find_users_by_external_identity(
    provider: str,
    external_user_id: str,
    *,
    exclude_user_id: int | None = None,
) -> list[object]:
    """
    Indexed lookup of all Users bound to `(provider, external_user_id)` (WR-01).
    Queries the authoritative indexed `UserExternalIdentity` table plus indexed legacy columns
    on `UserNotificationProfile` (to detect legacy DB corruption), with zero Python JSON scans.
    """
    norm_provider = normalize_identity_provider(provider)
    uid = str(external_user_id or "").strip()
    if not norm_provider or not uid:
        return []

    users_by_id: dict[int, object] = {}

    auth_qs = UserExternalIdentity.objects.select_related("user").filter(
        provider=norm_provider,
        external_user_id=uid,
    )
    if exclude_user_id is not None:
        auth_qs = auth_qs.exclude(user_id=exclude_user_id)
    for row in auth_qs[:5]:
        if row.user_id:
            users_by_id[row.user_id] = row.user

    col = LEGACY_IDENTITY_COLUMN_MAP.get(norm_provider)
    if col and len(users_by_id) < 5:
        prof_qs = UserNotificationProfile.objects.select_related("user").filter(**{col: uid})
        if exclude_user_id is not None:
            prof_qs = prof_qs.exclude(user_id=exclude_user_id)
        for prof in prof_qs[:5]:
            if prof.user_id and prof.user_id not in users_by_id:
                users_by_id[prof.user_id] = prof.user

    return list(users_by_id.values())


def find_profiles_by_external_identity(
    provider: str,
    external_user_id: str,
    *,
    exclude_user_id: int | None = None,
) -> list[UserNotificationProfile]:
    """Backward-compatible helper returning profiles for users bound to `(provider, external_user_id)`."""
    users = find_users_by_external_identity(
        provider, external_user_id, exclude_user_id=exclude_user_id
    )
    if not users:
        return []
    uids = [u.id for u in users if getattr(u, "id", None) is not None]
    profs = list(UserNotificationProfile.objects.select_related("user").filter(user_id__in=uids))
    return profs


def validate_external_identity_updates(
    *,
    user_id: int | None,
    updates: dict[str, str] | None,
) -> dict[str, list[str]]:
    """
    Provider-agnostic uniqueness validator over normalized `{provider: external_user_id}` updates (WR-01).
    Returns DRF-compatible field error dict (`{}` when valid).
    """
    errors: dict[str, list[str]] = {}
    for raw_prov, raw_uid in (updates or {}).items():
        prov = LEGACY_COLUMN_TO_PROVIDER.get(str(raw_prov or "").strip()) or normalize_identity_provider(
            str(raw_prov or "")
        )
        uid = str(raw_uid or "").strip()
        if not prov or not uid:
            continue
        conflicts = find_users_by_external_identity(prov, uid, exclude_user_id=user_id)
        if conflicts:
            field_name = LEGACY_IDENTITY_COLUMN_MAP.get(prov, "external_identities")
            errors.setdefault(field_name, []).append(
                f"外部身份 `{prov}:{uid}` 已被其他账号绑定，同一外部身份禁止重复绑定。"
            )
    return errors


def validate_external_identity_uniqueness(
    *,
    user_id: int | None,
    wecom_userid: str = "",
    dingtalk_userid: str = "",
    feishu_userid: str = "",
    external_identities: dict | None = None,
) -> dict[str, list[str]]:
    """Backward-compatible wrapper delegating to `validate_external_identity_updates`."""
    merged: dict[str, str] = {}
    if isinstance(external_identities, dict):
        for k, v in external_identities.items():
            merged[str(k)] = str(v or "")
    for prov, val in (("wecom", wecom_userid), ("dingtalk", dingtalk_userid), ("feishu", feishu_userid)):
        if str(val or "").strip():
            merged[prov] = str(val).strip()
    return validate_external_identity_updates(user_id=user_id, updates=merged)


def sync_user_external_identities(
    user,
    *,
    updates: dict[str, str] | None = None,
    replace_all: bool = False,
    preferences_json: dict | None = None,
) -> UserNotificationProfile:
    """
    Single authoritative atomic write service for user external IM identities (WR-01 / S17.1-02).
    Shared by:
      - Personal profile API (`/api/v1/notifications/profiles/me/` & `/profiles/`)
      - Admin IM override API (`/api/system/user/{id}/im-binding/`)
      - Organization directory sync (`apps.identity.sync_engine.sync_user_im_profile`)

    Guarantees:
      1. Atomic uniqueness via `UserExternalIdentity` DB UniqueConstraint (raises `ExternalIdentityConflictError`).
      2. Rebinding or clearing (`""`) immediately removes the old identity from BOTH `UserExternalIdentity`
         and `UserNotificationProfile` (legacy columns + `external_identities` JSON), eliminating split-brain.
    """
    if not user or not getattr(user, "id", None):
        raise ValueError("必须提供有效的系统用户。")

    normalized_updates: dict[str, str] = {}
    for raw_k, raw_v in (updates or {}).items():
        key = str(raw_k or "").strip()
        prov = LEGACY_COLUMN_TO_PROVIDER.get(key) or normalize_identity_provider(key)
        if not prov:
            continue
        normalized_updates[prov] = str(raw_v or "").strip()[:128]

    with transaction.atomic():
        profile, _ = UserNotificationProfile.objects.select_for_update().get_or_create(user=user)
        current = get_user_external_identities_map(user.id)

        if replace_all:
            desired: dict[str, str] = {
                prov: uid for prov, uid in normalized_updates.items() if uid
            }
        else:
            desired = dict(current)
            for prov, uid in normalized_updates.items():
                if uid:
                    desired[prov] = uid
                else:
                    desired.pop(prov, None)

        # Pre-check conflicts across both authoritative table & indexed legacy columns
        errors: dict[str, list[str]] = {}
        for prov, uid in desired.items():
            conflicts = find_users_by_external_identity(prov, uid, exclude_user_id=user.id)
            if conflicts:
                field_key = LEGACY_IDENTITY_COLUMN_MAP.get(prov, "external_identities")
                errors.setdefault(field_key, []).append(
                    f"外部身份 `{prov}:{uid}` 已被其他账号绑定，同一外部身份禁止重复绑定。"
                )
        if errors:
            raise ExternalIdentityConflictError(errors)

        # Delete removed / cleared providers first so rebinding cannot collide with self
        existing_rows = {
            r.provider: r
            for r in UserExternalIdentity.objects.select_for_update().filter(user=user)
        }
        for prov, row in list(existing_rows.items()):
            if prov not in desired:
                row.delete()
                existing_rows.pop(prov, None)

        # Upsert desired authoritative rows under DB UniqueConstraint
        for prov, uid in desired.items():
            row = existing_rows.get(prov)
            try:
                with transaction.atomic():
                    if row is not None:
                        if row.external_user_id != uid:
                            row.external_user_id = uid
                            row.save(update_fields=["external_user_id", "updated_at"])
                    else:
                        UserExternalIdentity.objects.create(
                            user=user,
                            provider=prov,
                            external_user_id=uid,
                        )
            except IntegrityError:
                field_key = LEGACY_IDENTITY_COLUMN_MAP.get(prov, "external_identities")
                raise ExternalIdentityConflictError(
                    {field_key: [f"外部身份 `{prov}:{uid}` 已被其他账号绑定，同一外部身份禁止重复绑定。"]}
                )

        # Keep UserNotificationProfile legacy columns + JSON strictly projected via compatibility adapter
        update_fields = [*_project_legacy_columns_from_map(profile, desired), "updated_at"]
        if preferences_json is not None:
            profile.preferences_json = preferences_json
            update_fields.append("preferences_json")
        profile.save(update_fields=update_fields, _from_identity_service=True)
        return profile


def resolve_external_identity(provider: str, external_user_id: str) -> tuple[object | None, str]:
    """
    Fail-closed resolution of `(provider, external_user_id)` -> `(active_user, error_reason)` (WR-01):
      - Queries indexed authoritative `UserExternalIdentity` (plus legacy columns for corruption detection).
      - Never falls back to `username` / `mobile`.
      - Refuses execution on duplicate/ambiguous bindings (`len(matches) > 1`).
      - Rejects deactivated accounts (`is_active=False`).
    """
    norm_provider = normalize_identity_provider(provider)
    uid = str(external_user_id or "").strip()
    if not norm_provider or not uid:
        return None, "未提供有效的外部身份标识。"

    matches = find_users_by_external_identity(norm_provider, uid)
    if not matches:
        return (
            None,
            f"未绑定有效的 BubuSentry 账号（{uid}），无法执行操作。请先在「通知中心 → 个人通知身份」完成绑定。",
        )
    if len(matches) > 1:
        return (
            None,
            f"外部身份 `{norm_provider}:{uid}` 存在多个冲突绑定账号（歧义），已拒绝执行，请联系管理员清理重复绑定。",
        )

    user = matches[0]
    if not user or not getattr(user, "is_active", False):
        return None, f"外部身份 `{uid}` 绑定的账号已停用，无法执行操作。"
    return user, ""


def resolve_user_by_wecom_userid(wecom_userid: str):
    """Resolve an active, uniquely bound system User strictly via authoritative external identity (WR-01)."""
    user, _ = resolve_external_identity("wecom", wecom_userid)
    return user


def get_user_external_id(user, provider: str, *, fallback_username: bool = False) -> str:
    """Return user's explicitly bound external identity for `provider` (supports built-in & custom plugins)."""
    if not user:
        return ""
    norm_provider = normalize_identity_provider(provider)
    uid = getattr(user, "id", None)
    if uid and norm_provider:
        row = (
            UserExternalIdentity.objects.filter(user_id=uid, provider=norm_provider)
            .only("external_user_id")
            .first()
        )
        if row and row.external_user_id:
            return row.external_user_id
        profile = UserNotificationProfile.objects.filter(user_id=uid).first()
        if profile:
            col = LEGACY_IDENTITY_COLUMN_MAP.get(norm_provider)
            if col:
                val = str(getattr(profile, col, "") or "").strip()
                if val:
                    return val
            ext_map = profile.external_identities if isinstance(profile.external_identities, dict) else {}
            val = str(ext_map.get(norm_provider) or "").strip()
            if val:
                return val
    return user.username if fallback_username else ""


def get_user_wecom_userid(user) -> str:
    """Return user's explicitly bound WeCom UserID strictly via authoritative bindings (never guesses from username)."""
    return get_user_external_id(user, "wecom", fallback_username=False)


class NotificationTemplateEventType(models.TextChoices):
    ALL = "all", "全部事件通用"
    TRIGGERED = "incident.triggered", "故障触发 (Triggered)"
    ESCALATED = "incident.escalated", "超时升级 (Escalated)"
    ACKNOWLEDGED = "incident.acknowledged", "故障认领 (Acknowledged)"
    RESOLVED = "incident.resolved", "故障恢复/解决 (Resolved)"


class NotificationTemplate(models.Model):
    """Reusable Workspace-scoped Jinja2 notification template with online preview support."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="notification_templates",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="模板名称")
    description = models.TextField(blank=True, default="", verbose_name="模板说明")
    event_type = models.CharField(
        max_length=32,
        choices=NotificationTemplateEventType.choices,
        default=NotificationTemplateEventType.ALL,
        db_index=True,
        verbose_name="适用事件类型",
    )
    channel_type = models.CharField(
        max_length=64,
        default="all",
        verbose_name="建议适用渠道类型 (all 或具体插件类型)",
    )
    content = models.TextField(verbose_name="Jinja2 模板内容")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "notification_templates"
        verbose_name = "通知模板"
        verbose_name_plural = verbose_name
        ordering = ("-updated_at", "id")
        indexes = [
            models.Index(fields=["workspace", "event_type", "is_active"], name="idx_nt_ws_ev_act"),
        ]

    def __str__(self) -> str:
        return f"{self.name} [{self.event_type}]"


class NotificationChannel(models.Model):
    """Workspace-scoped outbound notification channel with Fernet-encrypted sensitive config."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="notification_channels",
        verbose_name="所属空间",
    )
    name = models.CharField(max_length=128, verbose_name="渠道名称")
    description = models.TextField(blank=True, default="", verbose_name="描述")
    channel_type = models.CharField(
        max_length=64,
        db_index=True,
        verbose_name="渠道插件类型",
    )
    config = models.JSONField(default=dict, blank=True, verbose_name="渠道配置（敏感字段加密存库）")
    template = models.ForeignKey(
        NotificationTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="channels",
        verbose_name="关联共享通知模板",
    )
    template_override = models.TextField(
        blank=True,
        default="",
        verbose_name="渠道专属 Jinja2 覆写模板（优先级高于关联模板）",
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="是否启用")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="创建时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "notification_channels"
        verbose_name = "通知渠道"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["workspace", "channel_type", "is_active"], name="idx_nc_ws_type_act"),
        ]

    def get_decrypted_config(self) -> dict:
        return decrypt_channel_config(self.config)

    def __str__(self) -> str:
        return f"{self.name} [{self.channel_type}]"


class NotificationLog(models.Model):
    """Outbound notification delivery audit log with retry metadata."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="notification_logs",
        verbose_name="所属空间",
    )
    incident = models.ForeignKey(
        "incidents.Incident",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notification_logs",
        verbose_name="关联故障单",
    )
    channel = models.ForeignKey(
        NotificationChannel,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="logs",
        verbose_name="通知渠道",
    )
    channel_type = models.CharField(max_length=64, blank=True, default="", verbose_name="渠道类型")
    recipient = models.CharField(max_length=255, blank=True, default="", verbose_name="接收对象")
    status = models.CharField(
        max_length=16,
        choices=NotificationLogStatus.choices,
        default=NotificationLogStatus.PENDING,
        db_index=True,
        verbose_name="发送状态",
    )
    payload = models.JSONField(default=dict, blank=True, verbose_name="发送载荷")
    response_body = models.TextField(blank=True, default="", verbose_name="响应内容/错误详情")
    external_message_id = models.CharField(
        max_length=128, blank=True, default="", db_index=True, verbose_name="外部回执/消息 ID"
    )
    delivery_evidence_json = models.JSONField(
        default=dict, blank=True, verbose_name="投递证据快照（状态依据/核对历史）"
    )
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_notification_logs",
        verbose_name="人工核对人",
    )
    verified_at = models.DateTimeField(null=True, blank=True, verbose_name="人工核对时间")
    verification_note = models.TextField(blank=True, default="", verbose_name="人工核对说明")
    retry_count = models.PositiveSmallIntegerField(default=0, verbose_name="重试次数")
    next_retry_at = models.DateTimeField(null=True, blank=True, verbose_name="下次重试时间")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="创建时间")

    class Meta:
        db_table = "notification_logs"
        verbose_name = "通知发送日志"
        verbose_name_plural = verbose_name
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["workspace", "status", "created_at"], name="idx_nl_ws_status_ct"),
            models.Index(fields=["incident", "created_at"], name="idx_nl_inc_ct"),
        ]

    def __str__(self) -> str:
        return f"NotificationLog#{self.id} [{self.status}]"


class ChannelGatewayState(models.Model):
    """Runtime status & auto-discovered sessions for long-connection IM channel plugins."""

    channel = models.OneToOneField(
        NotificationChannel,
        on_delete=models.CASCADE,
        related_name="gateway_state",
        verbose_name="关联通知渠道",
    )
    status = models.CharField(
        max_length=24,
        choices=GatewayConnectionStatus.choices,
        default=GatewayConnectionStatus.OFFLINE,
        db_index=True,
        verbose_name="连接状态",
    )
    last_heartbeat_at = models.DateTimeField(null=True, blank=True, verbose_name="最近心跳时间")
    last_error = models.TextField(blank=True, default="", verbose_name="最近错误信息")
    discovered_sessions = models.JSONField(
        default=list,
        blank=True,
        verbose_name="自动发现的会话列表 (chat_id / chat_type)",
    )
    meta = models.JSONField(default=dict, blank=True, verbose_name="运行时元数据")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        db_table = "notification_channel_gateway_states"
        verbose_name = "长连接网关状态"
        verbose_name_plural = verbose_name

    def is_online(self, max_stale_seconds: int = 90, *, at_time=None) -> bool:
        from django.utils import timezone

        if self.status != GatewayConnectionStatus.CONNECTED or not self.last_heartbeat_at:
            return False
        ref_now = at_time or timezone.now()
        if timezone.is_naive(ref_now):
            ref_now = timezone.make_aware(ref_now, timezone.get_current_timezone())
        return (ref_now - self.last_heartbeat_at).total_seconds() <= max_stale_seconds

    def __str__(self) -> str:
        return f"GatewayState(channel={self.channel_id}, status={self.status})"


class GatewayOutboundCommand(models.Model):
    """DB Outbox queue bridging stateless API/Worker processes to the stateful IM Gateway daemon."""

    channel = models.ForeignKey(
        NotificationChannel,
        on_delete=models.CASCADE,
        related_name="gateway_commands",
        verbose_name="目标渠道",
    )
    status = models.CharField(
        max_length=16,
        choices=GatewayCommandStatus.choices,
        default=GatewayCommandStatus.PENDING,
        db_index=True,
        verbose_name="命令状态",
    )
    payload = models.JSONField(default=dict, blank=True, verbose_name="标准出站命令载荷")
    recipient = models.CharField(max_length=255, blank=True, default="", verbose_name="目标会话/接收人")
    response_body = models.TextField(blank=True, default="", verbose_name="平台返回内容")
    error = models.TextField(blank=True, default="", verbose_name="错误详情")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="创建时间")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="完成时间")

    class Meta:
        db_table = "notification_gateway_commands"
        verbose_name = "长连接出站命令"
        verbose_name_plural = verbose_name
        ordering = ("created_at",)
        indexes = [
            models.Index(fields=["channel", "status", "created_at"], name="idx_gw_cmd_ch_st_ct"),
        ]

    def __str__(self) -> str:
        return f"GatewayCmd#{self.id} [ch={self.channel_id}, {self.status}]"


class CardSyncStatus(models.TextChoices):
    ACTIVE = "active", "活跃可刷新"
    SYNCED = "synced", "已原地同步"
    SKIPPED = "skipped", "已跳过"
    FAILED = "failed", "刷新失败"
    EXPIRED = "expired", "卡片已过更新窗"


class IncidentMessageReceipt(models.Model):
    """Tracks delivered IM interactive card message IDs for monotonic cross-entry in-place refresh (S19-01)."""

    workspace = models.ForeignKey(
        "workspace.Workspace",
        on_delete=models.CASCADE,
        related_name="incident_card_receipts",
        verbose_name="所属空间",
    )
    incident = models.ForeignKey(
        "incidents.Incident",
        on_delete=models.CASCADE,
        related_name="message_receipts",
        verbose_name="关联故障单",
    )
    channel = models.ForeignKey(
        NotificationChannel,
        on_delete=models.CASCADE,
        related_name="message_receipts",
        verbose_name="通知渠道",
    )
    notification_log = models.ForeignKey(
        NotificationLog,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="card_receipts",
        verbose_name="首发投递日志",
    )
    platform = models.CharField(max_length=32, db_index=True, verbose_name="IM 平台标识")
    target_kind = models.CharField(max_length=16, default="chat", verbose_name="目标类型 (chat/user/channel)")
    chat_id = models.CharField(max_length=191, blank=True, default="", verbose_name="目标会话/群 ID")
    recipient_external_id = models.CharField(max_length=191, blank=True, default="", verbose_name="外部接收人 ID")
    external_message_id = models.CharField(max_length=191, db_index=True, verbose_name="平台消息/卡片回执 ID")
    card_version = models.BigIntegerField(default=0, verbose_name="单调卡片版本号")
    last_content_hash = models.CharField(max_length=64, blank=True, default="", verbose_name="最近同步内容摘要")
    sync_status = models.CharField(
        max_length=16,
        choices=CardSyncStatus.choices,
        default=CardSyncStatus.ACTIVE,
        db_index=True,
        verbose_name="卡片同步状态",
    )
    last_sync_error = models.TextField(blank=True, default="", verbose_name="最近跳过或失败原因")
    meta = models.JSONField(default=dict, blank=True, verbose_name="非敏感平台扩展元数据")
    last_synced_at = models.DateTimeField(null=True, blank=True, verbose_name="最近同步时间")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "notification_incident_card_receipts"
        verbose_name = "故障交互卡片回执"
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "external_message_id"],
                name="uniq_card_receipt_ch_ext_msg",
            ),
        ]
        indexes = [
            models.Index(fields=["workspace", "incident", "sync_status"], name="idx_card_rcpt_ws_inc_st"),
            models.Index(fields=["incident", "channel"], name="idx_card_rcpt_inc_ch"),
        ]

    def __str__(self) -> str:
        return f"CardReceipt#{self.id} [inc={self.incident_id}, ch={self.channel_id}, {self.sync_status}]"
