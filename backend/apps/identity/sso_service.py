"""SSO User Matching, JIT Provisioning, Attribute Backfill & External Identity Sync Service (S18.8-02)."""
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db import transaction

from core.system.models import Role

from .models import ExternalUserMapping, IdentityProvider
from .plugins.base import ExternalUser
from .sync_engine import pick_unique_username, sync_user_im_profile

Users = get_user_model()


class SsoLoginError(Exception):
    """Structured domain error raised during SSO user resolution / provisioning."""

    def __init__(self, detail: str, status_code: int = 400):
        self.detail = detail
        self.status_code = int(status_code)
        super().__init__(detail)


def resolve_or_provision_sso_user(
    provider: IdentityProvider,
    ext_identity,
    *,
    im_field: str,
):
    """Resolve an existing user or JIT-provision a new user for a verified SSO identity.

    Resolution priority (fail-closed on ambiguity):
      1. Exact `ExternalUserMapping(provider, external_user_id)`
      2. Authoritative external identity match via `find_users_by_external_identity`
      3. Unique `mobile` or case-insensitive `email` match
      4. Optional JIT auto-provisioning when `provider.sso_auto_create_user` is enabled

    Atomically backfills empty mobile/email/avatar, upserts `ExternalUserMapping`,
    and syncs authoritative external identity profile.
    """
    if not getattr(ext_identity, "external_id", ""):
        raise SsoLoginError("身份源未返回有效的外部用户 ID。", status_code=400)

    user = None

    # 1. Exact external mapping
    mapping = (
        ExternalUserMapping.objects.select_related("user")
        .filter(provider=provider, external_user_id=ext_identity.external_id)
        .first()
    )
    if mapping and mapping.user:
        user = mapping.user

    # 2. Existing authoritative external identity (fail-closed on ambiguity)
    if user is None and im_field:
        from apps.notifications.models import find_users_by_external_identity

        matched_users = find_users_by_external_identity(im_field, ext_identity.external_id)
        if len(matched_users) == 1 and matched_users[0]:
            user = matched_users[0]

    # 3. Mobile / email unique match
    if user is None and ext_identity.mobile:
        matches = list(Users.objects.filter(mobile=ext_identity.mobile)[:2])
        if len(matches) == 1:
            user = matches[0]
    if user is None and ext_identity.email:
        matches = list(Users.objects.filter(email__iexact=ext_identity.email)[:2])
        if len(matches) == 1:
            user = matches[0]

    # 4. Optional JIT auto-provisioning
    if user is None and not provider.sso_auto_create_user:
        raise SsoLoginError(
            "当前企业账号尚未同步至 BubuSentry，请联系管理员执行通讯录同步或开启 SSO 自动建档。",
            status_code=403,
        )

    if user is not None and not user.is_active:
        raise SsoLoginError("该账号已被停用，请联系管理员。", status_code=403)

    with transaction.atomic():
        if user is None:
            ext_u = ExternalUser(
                external_id=ext_identity.external_id,
                name=ext_identity.name or ext_identity.external_id,
                username=ext_identity.username or ext_identity.external_id,
                mobile=ext_identity.mobile,
                email=ext_identity.email,
                avatar=ext_identity.avatar,
                union_id=ext_identity.union_id,
            )
            username = pick_unique_username(ext_u, provider)
            user = Users(
                username=username,
                name=(ext_u.name or username)[:40],
                mobile=ext_u.mobile[:255] if ext_u.mobile else "",
                email=ext_u.email[:255] if ext_u.email else "",
                avatar=ext_u.avatar[:255] if ext_u.avatar else "",
                is_active=True,
                pwd_change_count=1,
            )
            user.set_unusable_password()
            user.save()
            if provider.default_role_ids:
                user.role.add(*Role.objects.filter(id__in=provider.default_role_ids, status=True))
        else:
            backfill_fields: list[str] = []
            if ext_identity.mobile and not user.mobile:
                user.mobile = ext_identity.mobile[:255]
                backfill_fields.append("mobile")
            if ext_identity.email and not user.email:
                user.email = ext_identity.email[:255]
                backfill_fields.append("email")
            if ext_identity.avatar and not user.avatar:
                user.avatar = ext_identity.avatar[:255]
                backfill_fields.append("avatar")
            if backfill_fields:
                user.save(update_fields=backfill_fields)

        ExternalUserMapping.objects.update_or_create(
            provider=provider,
            external_user_id=ext_identity.external_id,
            defaults={
                "user": user,
                "union_id": ext_identity.union_id[:255],
                "is_departed": False,
            },
        )
        sync_user_im_profile(user, im_field, ext_identity.external_id)

    return user
