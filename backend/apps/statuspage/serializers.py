"""DRF Serializers & optimistic-concurrency exceptions for Status Pages."""
from __future__ import annotations

from django.db.models import Count
from rest_framework import serializers

from application.url_utils import build_web_url
from apps.notifications.models import NotificationChannel
from apps.workspace.mixins import validate_workspace_fk_fields

from .commands import (  # noqa: F401 - NoticeRevisionConflictError re-exported for compatibility
    UNSET as _UNSET,
    NoticeRevisionConflictError,
    create_status_notice,
    update_status_notice,
)
from .models import (
    NoticeStatus,
    StatusComponent,
    StatusNotice,
    StatusNoticeUpdate,
    StatusPage,
    StatusPageAccessMode,
    StatusSubscriber,
)


class StatusPageSerializer(serializers.ModelSerializer):
    has_password = serializers.SerializerMethodField()
    access_password = serializers.CharField(write_only=True, required=False, allow_blank=True, default="")
    clear_password = serializers.BooleanField(write_only=True, required=False, default=False)
    email_channel = serializers.PrimaryKeyRelatedField(
        queryset=NotificationChannel.objects.all(),
        required=False,
        allow_null=True,
    )
    email_channel_name = serializers.CharField(source="email_channel.name", read_only=True, default="")
    public_url = serializers.SerializerMethodField()
    rss_url = serializers.SerializerMethodField()
    component_count = serializers.SerializerMethodField()
    active_notice_count = serializers.SerializerMethodField()
    subscriber_count = serializers.SerializerMethodField()

    class Meta:
        model = StatusPage
        fields = (
            "id",
            "workspace",
            "name",
            "slug",
            "title",
            "subtitle",
            "logo_url",
            "theme_color",
            "footer_text",
            "access_mode",
            "has_password",
            "access_password",
            "clear_password",
            "auto_show_maintenance",
            "email_channel",
            "email_channel_name",
            "rss_enabled",
            "is_active",
            "public_url",
            "rss_url",
            "component_count",
            "active_notice_count",
            "subscriber_count",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "has_password",
            "email_channel_name",
            "public_url",
            "rss_url",
            "component_count",
            "active_notice_count",
            "subscriber_count",
            "created_at",
            "updated_at",
        )

    def get_has_password(self, obj: StatusPage) -> bool:
        return bool(obj.password_hash)

    def get_public_url(self, obj: StatusPage) -> str:
        return build_web_url(f"/status/{obj.slug}", request=self.context.get("request"))

    def get_rss_url(self, obj: StatusPage) -> str:
        req = self.context.get("request")
        path = f"/api/v1/public/status/{obj.slug}/rss/"
        return req.build_absolute_uri(path) if req else path

    def get_component_count(self, obj: StatusPage) -> int:
        ann = getattr(obj, "component_count_ann", None)
        return int(ann) if ann is not None else obj.components.count()

    def get_active_notice_count(self, obj: StatusPage) -> int:
        ann = getattr(obj, "active_notice_count_ann", None)
        return (
            int(ann)
            if ann is not None
            else obj.notices.exclude(status=NoticeStatus.RESOLVED).count()
        )

    def get_subscriber_count(self, obj: StatusPage) -> int:
        ann = getattr(obj, "subscriber_count_ann", None)
        return int(ann) if ann is not None else obj.subscribers.filter(is_active=True).count()

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"email_channel": "邮件发信通道"})
        email_ch = attrs.get("email_channel")
        if email_ch is not None:
            from apps.notifications.plugins import channel_plugin_registry

            plugin = channel_plugin_registry.get_or_none(email_ch.channel_type)
            if not plugin or not plugin.has_capability("push_email"):
                raise serializers.ValidationError(
                    {"email_channel": "邮件发信通道必须选择声明了邮件发送能力 (push_email) 的通知通道。"}
                )
        mode = attrs.get("access_mode", getattr(self.instance, "access_mode", StatusPageAccessMode.PUBLIC))
        raw_pw = (attrs.get("access_password") or "").strip()
        clear_pw = bool(attrs.get("clear_password", False))
        has_existing = bool(getattr(self.instance, "password_hash", ""))
        if mode == StatusPageAccessMode.PASSWORD:
            if clear_pw and not raw_pw:
                raise serializers.ValidationError({"access_password": "密码访问模式下不能清空密码而不设置新密码。"})
            if not raw_pw and not has_existing:
                raise serializers.ValidationError({"access_password": "密码访问模式请设置访问密码。"})
        return attrs

    def create(self, validated_data):
        raw_pw = validated_data.pop("access_password", "")
        validated_data.pop("clear_password", False)
        obj = StatusPage(**validated_data)
        if raw_pw and "****" not in raw_pw:
            obj.set_access_password(raw_pw)
        obj.save()
        return obj

    def update(self, instance, validated_data):
        raw_pw = validated_data.pop("access_password", "")
        clear_pw = validated_data.pop("clear_password", False)
        for k, v in validated_data.items():
            setattr(instance, k, v)
        if clear_pw:
            instance.clear_access_password()
        elif raw_pw and "****" not in raw_pw:
            instance.set_access_password(raw_pw)
        instance.save()
        return instance


class StatusComponentSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = StatusComponent
        fields = (
            "id",
            "workspace",
            "status_page",
            "group_name",
            "name",
            "description",
            "status",
            "status_label",
            "sort_order",
            "is_active",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "workspace", "status_label", "created_at", "updated_at")

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"status_page": "所属状态页"})
        return attrs


class StatusNoticeUpdateSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = StatusNoticeUpdate
        fields = ("id", "status", "status_label", "message", "is_public", "created_by_name", "created_at")
        read_only_fields = fields

    def get_created_by_name(self, obj: StatusNoticeUpdate) -> str:
        if not obj.created_by:
            return "system"
        return getattr(obj.created_by, "name", "") or obj.created_by.username


class StatusNoticeSerializer(serializers.ModelSerializer):
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    impact_label = serializers.CharField(source="get_impact_display", read_only=True)
    linked_incident_no = serializers.CharField(source="linked_incident.incident_no", read_only=True, default="")
    affected_component_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        write_only=True,
        required=False,
    )
    affected_components_info = serializers.SerializerMethodField()
    initial_message = serializers.CharField(write_only=True, required=False, allow_blank=True, default="")
    publish_update_id = serializers.IntegerField(write_only=True, required=False, allow_null=True, min_value=1)
    republish_existing = serializers.BooleanField(write_only=True, required=False, default=False)
    expected_revision = serializers.IntegerField(write_only=True, required=False, allow_null=True, min_value=1)
    sync_component_status = serializers.BooleanField(write_only=True, required=False, default=True)
    notify_subscribers = serializers.BooleanField(write_only=True, required=False, default=True)
    updates = StatusNoticeUpdateSerializer(many=True, read_only=True)
    public_updates = serializers.SerializerMethodField()
    delivery_summary = serializers.SerializerMethodField()

    class Meta:
        model = StatusNotice
        fields = (
            "id",
            "workspace",
            "status_page",
            "linked_incident",
            "linked_incident_no",
            "title",
            "status",
            "status_label",
            "impact",
            "impact_label",
            "affected_component_ids",
            "affected_components_info",
            "is_published",
            "revision",
            "publish_version",
            "started_at",
            "resolved_at",
            "initial_message",
            "publish_update_id",
            "republish_existing",
            "expected_revision",
            "sync_component_status",
            "notify_subscribers",
            "updates",
            "public_updates",
            "delivery_summary",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "status_label",
            "impact_label",
            "linked_incident_no",
            "affected_components_info",
            "revision",
            "publish_version",
            "updates",
            "public_updates",
            "delivery_summary",
            "created_at",
            "updated_at",
        )

    def get_public_updates(self, obj: StatusNotice):
        pub = [u for u in obj.updates.all() if getattr(u, "is_public", True)]
        return StatusNoticeUpdateSerializer(pub, many=True).data

    def get_delivery_summary(self, obj: StatusNotice):
        ver = int(getattr(obj, "publish_version", 0) or 0)
        if ver <= 0:
            return {"publish_version": 0, "pending": 0, "sending": 0, "success": 0, "failed": 0, "skipped": 0, "unknown": 0}
        precomputed = self.context.get("delivery_summaries")
        if isinstance(precomputed, dict):
            return precomputed.get(
                (obj.id, ver),
                {"publish_version": ver, "pending": 0, "sending": 0, "success": 0, "failed": 0, "skipped": 0, "unknown": 0},
            )
        rows = obj.subscriber_deliveries.filter(publish_version=ver).values("status").annotate(c=Count("id"))
        counts = {"publish_version": ver, "pending": 0, "sending": 0, "success": 0, "failed": 0, "skipped": 0, "unknown": 0}
        for r in rows:
            if r["status"] in counts:
                counts[r["status"]] = int(r["c"])
        return counts

    def get_affected_components_info(self, obj: StatusNotice):
        return [
            {"id": c.id, "name": c.name, "group_name": c.group_name, "status": c.status}
            for c in obj.affected_components.all()
        ]

    def validate(self, attrs):
        validate_workspace_fk_fields(
            self,
            attrs,
            {"status_page": "所属状态页", "linked_incident": "关联内部故障单"},
        )
        page = attrs.get("status_page") or getattr(self.instance, "status_page", None)
        comp_ids = attrs.get("affected_component_ids")
        if comp_ids and page is not None:
            valid_ids = set(
                StatusComponent.objects.filter(status_page=page, id__in=comp_ids).values_list("id", flat=True)
            )
            bad = set(comp_ids) - valid_ids
            if bad:
                raise serializers.ValidationError({"affected_component_ids": f"组件不属于当前状态页: {sorted(bad)}"})
        pub_upd_id = attrs.get("publish_update_id")
        init_msg = (attrs.get("initial_message") or "").strip()
        republish_existing = bool(attrs.get("republish_existing", False))
        if pub_upd_id is not None and init_msg:
            raise serializers.ValidationError(
                {"publish_update_id": "不能同时提供对外正文 (initial_message) 与草稿修订 ID (publish_update_id)，请二选一。"}
            )
        if pub_upd_id is not None:
            if self.instance is None:
                raise serializers.ValidationError({"publish_update_id": "新建通报时不支持指定已有草稿版本 ID。"})
            if not self.instance.updates.filter(pk=pub_upd_id).exists():
                raise serializers.ValidationError({"publish_update_id": f"指定的进展版本 #{pub_upd_id} 不属于当前通报。"})

        if self.instance is not None:
            was_pub = bool(self.instance.is_published)
            target_pub = bool(attrs.get("is_published", was_pub))
            if not was_pub and target_pub and not init_msg and pub_upd_id is None:
                has_prev_public = self.instance.updates.filter(is_public=True).exists()
                if not (republish_existing and has_prev_public):
                    raise serializers.ValidationError(
                        {
                            "initial_message": (
                                "草稿转为公开发布前，必须明确填写最终对外正文或指定要公开的草稿修订 ID"
                                "（如需恢复此前已公开的历史版本，请显式传入 republish_existing=true）。"
                            )
                        }
                    )
        return attrs

    def create(self, validated_data):
        comp_ids = validated_data.pop("affected_component_ids", None) or []
        init_msg = (validated_data.pop("initial_message", "") or "").strip()
        validated_data.pop("publish_update_id", None)
        validated_data.pop("republish_existing", False)
        validated_data.pop("expected_revision", None)
        sync_comp = validated_data.pop("sync_component_status", True)
        do_notify = validated_data.pop("notify_subscribers", True)
        req = self.context.get("request")
        actor = req.user if req and req.user.is_authenticated else None

        return create_status_notice(
            validated_data=validated_data,
            comp_ids=comp_ids,
            init_msg=init_msg,
            sync_comp=sync_comp,
            do_notify=do_notify,
            actor=actor,
        )

    def update(self, instance, validated_data):
        comp_ids = validated_data.pop("affected_component_ids", _UNSET)
        init_msg = (validated_data.pop("initial_message", "") or "").strip()
        publish_update_id = validated_data.pop("publish_update_id", None)
        republish_existing = bool(validated_data.pop("republish_existing", False))
        expected_revision = validated_data.pop("expected_revision", None)
        sync_comp = validated_data.pop("sync_component_status", True)
        do_notify = validated_data.pop("notify_subscribers", True)
        req = self.context.get("request")
        actor = req.user if req and req.user.is_authenticated else None

        return update_status_notice(
            instance,
            validated_data=validated_data,
            comp_ids=comp_ids,
            init_msg=init_msg,
            publish_update_id=publish_update_id,
            republish_existing=republish_existing,
            expected_revision=expected_revision,
            sync_comp=sync_comp,
            do_notify=do_notify,
            actor=actor,
        )


class StatusNoticeAddUpdateSerializer(serializers.Serializer):
    """Strict input validation for `add-update` before entering transaction (R6 #08)."""

    status = serializers.ChoiceField(choices=NoticeStatus.choices, required=False)
    message = serializers.CharField(
        required=True,
        allow_blank=False,
        trim_whitespace=True,
        error_messages={"blank": "请填写对外通报进展正文。", "required": "请填写对外通报进展正文。"},
    )
    sync_component_status = serializers.BooleanField(required=False, default=True)
    notify_subscribers = serializers.BooleanField(required=False, default=True)
    expected_revision = serializers.IntegerField(min_value=1, required=False, allow_null=True)


class StatusNoticeListSerializer(StatusNoticeSerializer):
    """Lightweight list serializer (#12): strips heavy `updates`/`public_updates` arrays & uses batched delivery counts."""

    update_count = serializers.SerializerMethodField()
    latest_update_message = serializers.SerializerMethodField()

    class Meta(StatusNoticeSerializer.Meta):
        fields = (
            "id",
            "workspace",
            "status_page",
            "linked_incident",
            "linked_incident_no",
            "title",
            "status",
            "status_label",
            "impact",
            "impact_label",
            "affected_components_info",
            "is_published",
            "revision",
            "publish_version",
            "started_at",
            "resolved_at",
            "update_count",
            "latest_update_message",
            "delivery_summary",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields

    def get_update_count(self, obj: StatusNotice) -> int:
        ann = getattr(obj, "update_count_ann", None)
        return int(ann) if ann is not None else obj.updates.count()

    def get_latest_update_message(self, obj: StatusNotice) -> str:
        val = getattr(obj, "latest_update_msg_ann", None)
        return str(val or "")[:300]


class StatusSubscriberSerializer(serializers.ModelSerializer):
    secret = serializers.CharField(write_only=True, required=False, allow_blank=True, default="")
    clear_secret = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = StatusSubscriber
        fields = (
            "id",
            "workspace",
            "status_page",
            "channel_type",
            "target",
            "secret",
            "clear_secret",
            "secret_preview",
            "is_active",
            "created_at",
        )
        read_only_fields = ("id", "workspace", "secret_preview", "created_at")

    def validate(self, attrs):
        validate_workspace_fk_fields(self, attrs, {"status_page": "所属状态页"})
        return attrs

    def create(self, validated_data):
        raw_secret = validated_data.pop("secret", "")
        validated_data.pop("clear_secret", False)
        obj = StatusSubscriber(**validated_data)
        if raw_secret and "****" not in raw_secret:
            obj.set_secret(raw_secret)
        obj.save()
        return obj

    def update(self, instance, validated_data):
        raw_secret = validated_data.pop("secret", "")
        clear_sec = bool(validated_data.pop("clear_secret", False))
        for k, v in validated_data.items():
            setattr(instance, k, v)
        if clear_sec:
            instance.secret_encrypted = ""
            instance.secret_preview = ""
        elif raw_secret and "****" not in raw_secret:
            instance.set_secret(raw_secret)
        instance.save()
        return instance
