"""Public / External Status Page Endpoints (Strictly Isolated from Internal Data)."""
from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta

from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from application.url_utils import build_web_url

from .models import (
    NoticeStatus,
    StatusComponent,
    StatusNotice,
    StatusPage,
    StatusPageAccessMode,
    StatusSubscriber,
    SubscriberChannelType,
)
from .services import (
    compute_component_90d_uptime,
    compute_overall_page_status,
    get_upcoming_maintenance_windows,
    issue_status_page_unlock_token,
    render_status_page_rss,
    verify_status_page_unlock_token,
)


def _check_public_page_access(page: StatusPage, request) -> tuple[bool, Response | None]:
    if page.access_mode == StatusPageAccessMode.PUBLIC:
        return True, None
    if page.access_mode == StatusPageAccessMode.AUTHENTICATED:
        if request.user and request.user.is_authenticated:
            return True, None
        return False, Response(
            {
                "requires_auth": True,
                "access_mode": page.access_mode,
                "slug": page.slug,
                "title": page.title,
                "subtitle": page.subtitle,
                "logo_url": page.logo_url,
                "theme_color": page.theme_color,
                "detail": "该内部状态页仅对已登录用户开放。",
            },
            status=status.HTTP_401_UNAUTHORIZED,
        )
    if page.access_mode == StatusPageAccessMode.PASSWORD:
        token = (request.headers.get("X-Status-Token") or request.query_params.get("token") or "").strip()
        raw_pw = (request.headers.get("X-Status-Password") or request.query_params.get("password") or "").strip()
        if verify_status_page_unlock_token(page, token) or (raw_pw and page.verify_access_password(raw_pw)):
            return True, None
        return False, Response(
            {
                "requires_password": True,
                "access_mode": page.access_mode,
                "slug": page.slug,
                "title": page.title,
                "subtitle": page.subtitle,
                "logo_url": page.logo_url,
                "theme_color": page.theme_color,
                "detail": "请输入状态页访问密码。",
            },
            status=status.HTTP_401_UNAUTHORIZED,
        )
    return True, None


class PublicStatusPageDetailView(APIView):
    """Public/Password/Authenticated Status Page view returning sanitized 90-day uptime & notices."""

    permission_classes = [permissions.AllowAny]

    @extend_schema(summary="对外/对内状态页只读数据接口（含 90 天可用率柱状图与维护预告）")
    def get(self, request, slug: str):
        page = StatusPage.objects.filter(slug=slug, is_active=True).first()
        if not page:
            return Response({"detail": "状态页不存在或已停用。"}, status=status.HTTP_404_NOT_FOUND)

        ok, err_resp = _check_public_page_access(page, request)
        if not ok:
            return err_resp

        now = timezone.now()
        local_now = timezone.localtime(now)
        window_start = datetime.combine(
            local_now.date() - timedelta(days=89),
            dt_time(0, 0),
            tzinfo=local_now.tzinfo,
        )

        components = list(
            StatusComponent.objects.filter(status_page=page, is_active=True).order_by(
                "sort_order", "group_name", "name", "id"
            )
        )
        uptime_notices = list(
            StatusNotice.objects.filter(
                status_page=page,
                is_published=True,
                started_at__lte=now,
            )
            .filter(Q(resolved_at__isnull=True) | Q(resolved_at__gte=window_start))
            .prefetch_related("affected_components")
            .order_by("-started_at", "-id")
        )

        overall = compute_overall_page_status(components)
        comp_payload = []
        for c in components:
            up = compute_component_90d_uptime(c, uptime_notices, days=90, now=now)
            comp_payload.append(
                {
                    "id": c.id,
                    "group_name": c.group_name,
                    "name": c.name,
                    "description": c.description,
                    "status": c.status,
                    "status_label": c.get_status_display(),
                    "uptime_90d_pct": up["uptime_90d_pct"],
                    "bars": up["bars"],
                }
            )

        def _serialize_public_notice(n: StatusNotice) -> dict:
            # Strictly sanitized notices — zero internal Incident IDs, zero internal actor emails/names
            return {
                "id": n.id,
                "title": n.title,
                "status": n.status,
                "status_label": n.get_status_display(),
                "impact": n.impact,
                "impact_label": n.get_impact_display(),
                "affected_components": [c.name for c in n.affected_components.all()],
                "started_at": n.started_at.isoformat(),
                "resolved_at": n.resolved_at.isoformat() if n.resolved_at else None,
                "updates": [
                    {
                        "id": u.id,
                        "status": u.status,
                        "status_label": u.get_status_display(),
                        "message": u.message,
                        "created_at": u.created_at.isoformat(),
                    }
                    for u in n.updates.all()
                    if getattr(u, "is_public", True)
                ],
            }

        active_notice_objs = list(
            StatusNotice.objects.filter(status_page=page, is_published=True)
            .exclude(status=NoticeStatus.RESOLVED)
            .prefetch_related("affected_components", "updates")
            .order_by("-started_at", "-id")
        )
        recent_notice_objs = list(
            StatusNotice.objects.filter(status_page=page, is_published=True)
            .prefetch_related("affected_components", "updates")
            .order_by("-started_at", "-id")[:30]
        )
        active_payload = [_serialize_public_notice(n) for n in active_notice_objs]
        recent_payload = [_serialize_public_notice(n) for n in recent_notice_objs]

        maintenance_windows = get_upcoming_maintenance_windows(page, limit=5)

        return Response(
            {
                "slug": page.slug,
                "title": page.title,
                "subtitle": page.subtitle,
                "logo_url": page.logo_url,
                "theme_color": page.theme_color,
                "footer_text": page.footer_text,
                "access_mode": page.access_mode,
                "rss_enabled": page.rss_enabled,
                "rss_url": request.build_absolute_uri(f"/api/v1/public/status/{page.slug}/rss/")
                if page.rss_enabled
                else "",
                "overall": overall,
                "components": comp_payload,
                "active_notices": active_payload,
                "recent_notices": recent_payload,
                "maintenance_windows": maintenance_windows,
                "generated_at": now.isoformat(),
            }
        )


class PublicStatusPageUnlockView(APIView):
    """Verify password for password-protected StatusPage and return a signed unlock token."""

    authentication_classes = []
    permission_classes = [permissions.AllowAny]

    def post(self, request, slug: str):
        page = StatusPage.objects.filter(slug=slug, is_active=True).first()
        if not page:
            return Response({"detail": "状态页不存在。"}, status=status.HTTP_404_NOT_FOUND)
        if page.access_mode != StatusPageAccessMode.PASSWORD:
            return Response({"ok": True, "token": ""})
        pw = str((request.data or {}).get("password") or "").strip()
        if not page.verify_access_password(pw):
            return Response({"ok": False, "detail": "访问密码不正确。"}, status=status.HTTP_403_FORBIDDEN)
        return Response({"ok": True, "token": issue_status_page_unlock_token(page)})


class PublicStatusPageSubscribeView(APIView):
    """Allow visitors of an accessible StatusPage to subscribe via Webhook or Email."""

    permission_classes = [permissions.AllowAny]

    def post(self, request, slug: str):
        page = StatusPage.objects.filter(slug=slug, is_active=True).first()
        if not page:
            return Response({"detail": "状态页不存在。"}, status=status.HTTP_404_NOT_FOUND)
        ok, err_resp = _check_public_page_access(page, request)
        if not ok:
            return err_resp
        data = request.data if isinstance(request.data, dict) else {}
        ch_type = str(data.get("channel_type") or SubscriberChannelType.EMAIL).strip()
        target = str(data.get("target") or "").strip()
        if ch_type not in SubscriberChannelType.values or not target:
            return Response({"detail": "请提供有效的订阅方式与接收地址。"}, status=status.HTTP_400_BAD_REQUEST)
        if ch_type == SubscriberChannelType.WEBHOOK and not (
            target.startswith("http://") or target.startswith("https://")
        ):
            return Response({"detail": "Webhook 地址必须以 http:// 或 https:// 开头。"}, status=status.HTTP_400_BAD_REQUEST)
        if ch_type == SubscriberChannelType.EMAIL and "@" not in target:
            return Response({"detail": "请填写有效的邮箱地址。"}, status=status.HTTP_400_BAD_REQUEST)

        sub, created = StatusSubscriber.objects.get_or_create(
            status_page=page,
            channel_type=ch_type,
            target=target,
            defaults={"workspace_id": page.workspace_id, "is_active": True},
        )
        if not created and not sub.is_active:
            sub.is_active = True
            sub.save(update_fields=["is_active"])
        return Response({"ok": True, "created": created, "id": sub.id}, status=status.HTTP_201_CREATED)


class PublicStatusPageRssView(APIView):
    """RSS 2.0 XML feed for StatusPage notices."""

    permission_classes = [permissions.AllowAny]

    def get(self, request, slug: str):
        page = StatusPage.objects.filter(slug=slug, is_active=True, rss_enabled=True).first()
        if not page:
            return Response({"detail": "RSS 订阅源未启用或状态页不存在。"}, status=status.HTTP_404_NOT_FOUND)
        ok, err_resp = _check_public_page_access(page, request)
        if not ok:
            return err_resp
        notices = list(
            StatusNotice.objects.filter(status_page=page, is_published=True)
            .prefetch_related("updates")
            .order_by("-started_at", "-id")[:30]
        )
        page_url = build_web_url(f"/status/{page.slug}", request=request)
        xml_str = render_status_page_rss(page, notices, page_url)
        return HttpResponse(xml_str, content_type="application/rss+xml; charset=utf-8")
