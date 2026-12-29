"""Plugin SDK for BubuSentry Enterprise Identity & Directory Sync (`bubusentry.identity_plugins`)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ExternalDept:
    external_id: str
    name: str
    parent_external_id: str = ""
    sort: int = 1
    leader_external_id: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExternalUser:
    external_id: str
    name: str
    username: str = ""
    mobile: str = ""
    email: str = ""
    avatar: str = ""
    dept_external_ids: list[str] = field(default_factory=list)
    active: bool = True
    union_id: str = ""
    title: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class OAuthUserIdentity:
    external_id: str
    name: str = ""
    username: str = ""
    mobile: str = ""
    email: str = ""
    avatar: str = ""
    union_id: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class IdentitySyncData:
    departments: list[ExternalDept] = field(default_factory=list)
    users: list[ExternalUser] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class BaseIdentityPlugin(ABC):
    """Base interface for all built-in and third-party identity/directory plugins."""

    plugin_type: str = ""
    display_name: str = ""
    description: str = ""
    category: str = "im"
    # Which field on UserNotificationProfile to auto-populate during sync / SSO:
    # "wecom_userid" | "feishu_userid" | "dingtalk_userid" | ""
    im_profile_field: str = ""
    supports_directory_sync: bool = True
    supports_sso: bool = False
    supports_login_code: bool = False
    sensitive_keys: tuple[str, ...] = ()
    config_schema: list[dict[str, Any]] = []

    def validate_config(self, config: dict[str, Any]) -> None:
        cfg = config or {}
        for field_spec in self.config_schema:
            if field_spec.get("required"):
                key = field_spec["key"]
                val = cfg.get(key)
                if val is None or (isinstance(val, str) and not val.strip()):
                    raise ValueError(f"缺少必填配置项：{field_spec.get('label', key)} ({key})")

    @abstractmethod
    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        """Verify credentials and return {ok: bool, detail: str, meta?: dict}."""

    @abstractmethod
    def fetch_directory(self, config: dict[str, Any]) -> IdentitySyncData:
        """Fetch full or scoped org departments & users from external directory."""

    def build_sso_authorize_url(
        self, config: dict[str, Any], *, redirect_uri: str, state: str
    ) -> str:
        raise NotImplementedError(f"身份源插件 {self.plugin_type} 暂不支持 SSO 授权登录。")

    def exchange_sso_code(
        self, config: dict[str, Any], *, code: str, redirect_uri: str
    ) -> OAuthUserIdentity:
        raise NotImplementedError(f"身份源插件 {self.plugin_type} 暂不支持 SSO 回调换取身份。")

    def send_login_code(
        self,
        config: dict[str, Any],
        *,
        external_user_id: str,
        code: str,
        expire_minutes: int = 5,
    ) -> tuple[bool, str]:
        return False, f"身份源插件 {self.plugin_type} 暂不支持推送登录验证码。"

    def describe(self) -> dict[str, Any]:
        return {
            "plugin_type": self.plugin_type,
            "display_name": self.display_name,
            "description": self.description,
            "category": self.category,
            "im_profile_field": self.im_profile_field,
            "supports_directory_sync": self.supports_directory_sync,
            "supports_sso": self.supports_sso,
            "supports_login_code": self.supports_login_code,
            "sensitive_keys": list(self.sensitive_keys),
            "config_schema": self.config_schema,
        }
