"""Public Multi-Method Auth Endpoints (Sprint 8.2):
- GET  /api/v1/identity/auth/options/
- POST /api/v1/identity/auth/send-code/
- POST /api/v1/identity/auth/mobile-code-login/
- GET  /api/v1/identity/auth/sso/<provider_id>/authorize/
- POST /api/v1/identity/auth/sso/<provider_id>/callback/
"""
from __future__ import annotations

import logging
import secrets
import time
from typing import Any
from urllib.parse import urlparse

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import Q
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from apps.notifications.models import UserNotificationProfile
from core.utils.request_util import save_login_log

from .models import ExternalUserMapping, IdentityProvider, SystemLoginPolicy
from .plugins.registry import identity_plugin_registry
from .sso_service import SsoLoginError, resolve_or_provision_sso_user
from .sync_engine import resolve_im_profile_field

logger = logging.getLogger(__name__)
Users = get_user_model()


def build_jwt_login_response(user, request) -> dict[str, Any]:
    """Build exact bubusentry-compatible SimpleJWT login response payload."""
    refresh = RefreshToken.for_user(user)
    data: dict[str, Any] = {
        "refresh": str(refresh),
        "access": str(refresh.access_token),
        "username": user.username,
        "name": user.name or user.username,
        "userId": user.id,
        "avatar": user.avatar,
        "user_type": user.user_type,
        # Avoid forcing password change for SSO / mobile-code users
        "pwd_change_count": max(1, int(user.pwd_change_count or 1)),
    }
    dept = getattr(user, "dept", None)
    if dept:
        data["dept_info"] = {"dept_id": dept.id, "dept_name": dept.name}
    role = getattr(user, "role", None)
    if role is not None:
        data["role_info"] = list(role.values("id", "name", "key"))

    try:
        request.user = user
        save_login_log(request=request)
    except Exception:
        logger.warning("Failed to record identity login audit log for user=%s", user.id, exc_info=True)

    if user.login_error_count:
        user.login_error_count = 0
        user.save(update_fields=["login_error_count"])

    return {"code": 2000, "msg": "请求成功", "data": data}


def _resolve_user_login_code_target(user, provider_id: int | None = None):
    """Find an active login_code_enabled IdentityProvider and external_user_id for `user`."""
    qs = IdentityProvider.objects.filter(is_active=True, login_code_enabled=True)
    if provider_id:
        qs = qs.filter(pk=provider_id)
    providers = list(qs.order_by("id"))
    if not providers:
        return None, ""

    # 1. Prioritize ExternalUserMapping
    mappings = {
        m.provider_id: m.external_user_id
        for m in ExternalUserMapping.objects.filter(user=user, provider__in=providers, is_departed=False)
    }
    for p in providers:
        if p.id in mappings and mappings[p.id]:
            return p, mappings[p.id]

    # 2. Fallback to authoritative external identity matching plugin's identity provider
    from apps.notifications.models import get_user_external_id

    for p in providers:
        try:
            plugin = identity_plugin_registry.get(p.plugin_type)
        except KeyError:
            continue
        im_field = resolve_im_profile_field(p, plugin, p.get_decrypted_config())
        if im_field:
            val = get_user_external_id(user, im_field)
            if val:
                return p, val

    # 3. Fallback for generic_http_directory using mobile/username directly if webhook configured
    for p in providers:
        if p.plugin_type == "generic_http_directory":
            cfg = p.get_decrypted_config()
            if (cfg.get("login_code_webhook_url") or "").strip():
                return p, (user.mobile or user.username)

    return None, ""


class PublicAuthOptionsView(APIView):
    """Return enabled login methods & SSO providers for the login page (no auth required)."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    @extend_schema(summary="获取登录页可用登录方式（账号/手机号/邮箱、验证码、企微/飞书/钉钉 SSO）")
    def get(self, request):
        policy = SystemLoginPolicy.get_solo()
        active_providers = list(IdentityProvider.objects.filter(is_active=True).order_by("id"))

        sso_providers: list[dict[str, Any]] = []
        code_providers: list[dict[str, Any]] = []
        for p in active_providers:
            try:
                plugin = identity_plugin_registry.get(p.plugin_type)
            except KeyError:
                continue
            if p.sso_enabled and plugin.supports_sso:
                sso_providers.append(
                    {
                        "id": p.id,
                        "name": p.name,
                        "plugin_type": p.plugin_type,
                        "display_name": plugin.display_name,
                    }
                )
            if p.login_code_enabled and plugin.supports_login_code:
                code_providers.append(
                    {
                        "id": p.id,
                        "name": p.name,
                        "plugin_type": p.plugin_type,
                        "display_name": plugin.display_name,
                    }
                )

        return Response(
            {
                "allow_password_login": policy.allow_password_login,
                "allow_mobile_password_login": policy.allow_mobile_password_login,
                "allow_email_password_login": policy.allow_email_password_login,
                "allow_mobile_code_login": bool(policy.allow_mobile_code_login and len(code_providers) > 0),
                "login_code_cooldown_seconds": policy.login_code_cooldown_seconds,
                "sso_default_redirect_path": policy.sso_default_redirect_path or "/home",
                "sso_providers": sso_providers,
                "code_providers": code_providers,
            }
        )


class MobileCodeSendView(APIView):
    """Send 6-digit one-time login code to employee via configured IM app / webhook."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    @extend_schema(summary="发送手机号登录验证码（通过已启用的企微/飞书/钉钉应用推送，免短信费）")
    def post(self, request):
        policy = SystemLoginPolicy.get_solo()
        if not policy.allow_mobile_code_login:
            return Response({"detail": "系统未开启手机号验证码登录。"}, status=status.HTTP_403_FORBIDDEN)

        ident = str(request.data.get("mobile") or request.data.get("identifier") or "").strip()
        if not ident:
            return Response({"detail": "请输入手机号或企业账号 / IM UserID。"}, status=status.HTTP_400_BAD_REQUEST)

        ident_norm = ident.lower()
        cd_ident_key = f"bubusentry:login_code_cd:{ident_norm}"
        if cache.get(cd_ident_key):
            return Response(
                {"detail": f"验证码发送过于频繁，请在 {policy.login_code_cooldown_seconds} 秒后重试。"},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        # Match by mobile, username, email, or synced external IM UserID (handles WeCom 2022+ apps without mobile)
        matches = list(Users.objects.filter(Q(mobile=ident) | Q(username=ident) | Q(email__iexact=ident), is_active=True)[:2])
        if not matches:
            ext_m = (
                ExternalUserMapping.objects.select_related("user")
                .filter(external_user_id=ident, is_departed=False, user__is_active=True)
                .first()
            )
            if ext_m and ext_m.user:
                matches = [ext_m.user]
        if not matches:
            prof = (
                UserNotificationProfile.objects.select_related("user")
                .filter(
                    Q(wecom_userid=ident) | Q(feishu_userid=ident) | Q(dingtalk_userid=ident),
                    user__is_active=True,
                )
                .first()
            )
            if prof and prof.user:
                matches = [prof.user]
        if not matches:
            return Response({"detail": "未找到该手机号或账号对应的有效用户，请联系管理员同步通讯录。"}, status=status.HTTP_404_NOT_FOUND)
        if len(matches) > 1:
            return Response({"detail": "该标识关联了多个账号，请联系管理员检查账号或手机号唯一性。"}, status=status.HTTP_400_BAD_REQUEST)
        user = matches[0]

        cd_user_key = f"bubusentry:login_code_cd:uid:{user.id}"
        if cache.get(cd_user_key):
            return Response(
                {"detail": f"验证码发送过于频繁，请在 {policy.login_code_cooldown_seconds} 秒后重试。"},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        raw_pid = request.data.get("provider_id")
        provider_id = int(raw_pid) if str(raw_pid or "").isdigit() else None
        provider, ext_uid = _resolve_user_login_code_target(user, provider_id=provider_id)
        if not provider or not ext_uid:
            return Response(
                {"detail": "当前账号尚未绑定已启用验证码推送的企业 IM 身份源，请先完成通讯录同步。"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        code = f"{secrets.randbelow(1000000):06d}"
        ttl = max(60, int(policy.login_code_ttl_seconds or 300))
        expire_minutes = max(1, ttl // 60)

        try:
            plugin = identity_plugin_registry.get(provider.plugin_type)
            ok, detail = plugin.send_login_code(
                provider.get_decrypted_config(),
                external_user_id=ext_uid,
                code=code,
                expire_minutes=expire_minutes,
            )
        except Exception as exc:
            logger.warning("Failed to send login code via provider %s: %s", provider.id, exc)
            return Response({"detail": f"验证码推送异常：{exc}"}, status=status.HTTP_502_BAD_GATEWAY)
        if not ok:
            return Response({"detail": detail or "验证码推送失败。"}, status=status.HTTP_502_BAD_GATEWAY)

        cooldown_ttl = max(15, int(policy.login_code_cooldown_seconds or 60))
        cache.set(
            f"bubusentry:login_code:{ident_norm}",
            {"code": code, "user_id": user.id, "attempts": 0, "expires_at": int(time.time()) + ttl},
            timeout=ttl,
        )
        cache.set(cd_ident_key, "1", timeout=cooldown_ttl)
        cache.set(cd_user_key, "1", timeout=cooldown_ttl)

        return Response(
            {
                "sent": True,
                "provider_name": provider.name,
                "plugin_type": provider.plugin_type,
                "expire_seconds": ttl,
                "cooldown_seconds": policy.login_code_cooldown_seconds,
                "detail": detail,
            }
        )


class MobileCodeLoginView(APIView):
    """Verify 6-digit one-time login code and issue SimpleJWT tokens."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    @extend_schema(summary="手机号 + 验证码登录并签发 JWT")
    def post(self, request):
        policy = SystemLoginPolicy.get_solo()
        if not policy.allow_mobile_code_login:
            return Response({"detail": "系统未开启手机号验证码登录。"}, status=status.HTTP_403_FORBIDDEN)

        ident = str(request.data.get("mobile") or request.data.get("identifier") or "").strip()
        code = str(request.data.get("code") or "").strip()
        if not ident or not code:
            return Response({"detail": "请填写手机号/企业账号和 6 位验证码。"}, status=status.HTTP_400_BAD_REQUEST)

        cache_key = f"bubusentry:login_code:{ident.lower()}"
        entry = cache.get(cache_key)
        if not isinstance(entry, dict):
            return Response({"detail": "验证码已过期或未发送，请重新获取。"}, status=status.HTTP_400_BAD_REQUEST)

        expires_at = int(entry.get("expires_at") or 0)
        remaining_ttl = (expires_at - int(time.time())) if expires_at else max(60, int(policy.login_code_ttl_seconds or 300))
        if remaining_ttl <= 0:
            cache.delete(cache_key)
            return Response({"detail": "验证码已过期，请重新获取。"}, status=status.HTTP_400_BAD_REQUEST)

        if not secrets.compare_digest(str(entry.get("code") or ""), code):
            attempts = int(entry.get("attempts") or 0) + 1
            if attempts >= 5:
                cache.delete(cache_key)
                return Response({"detail": "验证码错误次数过多，已作废，请重新获取。"}, status=status.HTTP_400_BAD_REQUEST)
            entry["attempts"] = attempts
            cache.set(cache_key, entry, timeout=remaining_ttl)
            return Response({"detail": f"验证码错误，还可尝试 {5 - attempts} 次。"}, status=status.HTTP_400_BAD_REQUEST)

        cache.delete(cache_key)
        user = Users.objects.filter(pk=entry.get("user_id"), is_active=True).first()
        if not user:
            return Response({"detail": "账号不存在或已被停用。"}, status=status.HTTP_403_FORBIDDEN)

        return Response(build_jwt_login_response(user, request))


class SsoAuthorizeView(APIView):
    """Generate state-protected OAuth2 authorize URL for WeCom / Feishu / DingTalk SSO."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    @extend_schema(summary="获取指定企业身份源的 OAuth2 扫码/一键登录授权地址")
    def get(self, request, provider_id: int):
        provider = IdentityProvider.objects.filter(pk=provider_id, is_active=True, sso_enabled=True).first()
        if not provider:
            return Response({"detail": "该 SSO 身份源未启用或不存在。"}, status=status.HTTP_404_NOT_FOUND)

        cfg = provider.get_decrypted_config()
        custom_redirect = str(cfg.get("sso_redirect_uri") or "").strip()
        query_redirect = str(request.query_params.get("redirect_uri") or "").strip()
        if custom_redirect:
            redirect_uri = custom_redirect
        elif query_redirect:
            from django.conf import settings as django_settings
            from application.url_utils import get_web_base_url

            parsed = urlparse(query_redirect)
            allowed_hosts = {request.get_host().lower()}
            for hdr in ("HTTP_ORIGIN", "HTTP_REFERER"):
                hdr_val = (request.META.get(hdr) or "").strip()
                if hdr_val:
                    h_netloc = urlparse(hdr_val).netloc.lower()
                    if h_netloc:
                        allowed_hosts.add(h_netloc)
            web_base = get_web_base_url(request)
            if web_base:
                w_host = urlparse(web_base).netloc.lower()
                if w_host:
                    allowed_hosts.add(w_host)
            netloc_lower = parsed.netloc.lower()
            host_only = (parsed.hostname or "").lower()
            is_allowed_dev_loopback = bool(
                getattr(django_settings, "DEBUG", False)
                and host_only in ("localhost", "127.0.0.1")
            )
            if parsed.scheme not in ("http", "https") or (
                netloc_lower not in allowed_hosts and not is_allowed_dev_loopback
            ):
                return Response(
                    {"detail": "无效的 SSO 回调地址 redirect_uri（域名不在允许范围内，请在身份源配置中显式设置自定义 SSO 回调 URL）。"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            redirect_uri = query_redirect
        else:
            from application.url_utils import get_web_base_url

            origin = get_web_base_url(request) or f"{request.scheme}://{request.get_host()}"
            redirect_uri = f"{origin}/?sso_provider={provider.id}"
        if "sso_provider=" not in redirect_uri:
            sep = "&" if "?" in redirect_uri else "?"
            redirect_uri = f"{redirect_uri}{sep}sso_provider={provider.id}"

        state = secrets.token_urlsafe(24)
        plugin = identity_plugin_registry.get(provider.plugin_type)
        try:
            authorize_url = plugin.build_sso_authorize_url(
                cfg,
                redirect_uri=redirect_uri,
                state=state,
            )
        except Exception as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        cache.set(
            f"bubusentry:sso_state:{state}",
            {"provider_id": provider.id, "redirect_uri": redirect_uri},
            timeout=600,
        )
        return Response(
            {
                "provider_id": provider.id,
                "provider_name": provider.name,
                "plugin_type": provider.plugin_type,
                "state": state,
                "authorize_url": authorize_url,
            }
        )


class SsoCallbackView(APIView):
    """Verify OAuth2 state + exchange authorization code + issue JWT (with optional JIT user provisioning)."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    @extend_schema(summary="校验企业 IM OAuth2 回调 code 并签发 JWT")
    def post(self, request, provider_id: int):
        provider = IdentityProvider.objects.filter(pk=provider_id, is_active=True, sso_enabled=True).first()
        if not provider:
            return Response({"detail": "该 SSO 身份源未启用或不存在。"}, status=status.HTTP_404_NOT_FOUND)

        code = str(request.data.get("code") or "").strip()
        state = str(request.data.get("state") or "").strip()
        if not code or not state:
            return Response({"detail": "缺少 OAuth 回调参数 code 或 state。"}, status=status.HTTP_400_BAD_REQUEST)

        state_key = f"bubusentry:sso_state:{state}"
        state_entry = cache.get(state_key)
        if not isinstance(state_entry, dict) or int(state_entry.get("provider_id") or 0) != provider.id:
            return Response({"detail": "SSO 登录 state 无效或已过期，请重新发起扫码登录。"}, status=status.HTTP_400_BAD_REQUEST)
        cache.delete(state_key)

        redirect_uri = str(request.data.get("redirect_uri") or state_entry.get("redirect_uri") or "").strip()
        plugin = identity_plugin_registry.get(provider.plugin_type)
        cfg = provider.get_decrypted_config()
        try:
            ext_identity = plugin.exchange_sso_code(cfg, code=code, redirect_uri=redirect_uri)
        except Exception as exc:
            return Response({"detail": f"换取企业身份失败：{exc}"}, status=status.HTTP_400_BAD_REQUEST)

        im_field = resolve_im_profile_field(provider, plugin, cfg)
        try:
            user = resolve_or_provision_sso_user(provider, ext_identity, im_field=im_field)
        except SsoLoginError as exc:
            return Response({"detail": exc.detail}, status=exc.status_code)

        return Response(build_jwt_login_response(user, request))
