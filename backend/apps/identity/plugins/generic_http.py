"""Built-in Generic HTTP Directory Sync + Optional Webhook Login Code Plugin."""
from __future__ import annotations

from typing import Any

import requests

from .base import BaseIdentityPlugin, ExternalDept, ExternalUser, IdentitySyncData


def _dig(obj: Any, dotted_path: str) -> Any:
    if not dotted_path:
        return obj
    cur = obj
    for part in dotted_path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


class GenericHttpDirectoryPlugin(BaseIdentityPlugin):
    plugin_type = "generic_http_directory"
    display_name = "通用 HTTP / REST 企业目录（HR / IAM）"
    description = (
        "对接任意企业内部 HR、IAM、IDaaS 或自研通讯录 HTTP JSON 接口，支持自定义字段路径与鉴权 Header；"
        "可选配置登录验证码 Webhook 回调地址。"
    )
    category = "directory"
    im_profile_field = ""
    supports_directory_sync = True
    supports_sso = False
    supports_login_code = True
    sensitive_keys = ("api_token", "authorization")
    config_schema = [
        {"key": "departments_url", "label": "部门列表接口 URL", "type": "text", "required": True, "placeholder": "https://iam.corp.local/api/departments"},
        {"key": "users_url", "label": "员工列表接口 URL", "type": "text", "required": True, "placeholder": "https://iam.corp.local/api/users"},
        {"key": "authorization", "label": "Authorization 请求头", "type": "password", "required": False, "placeholder": "可选，如 Bearer xxx"},
        {"key": "departments_data_path", "label": "部门数组 JSON 路径", "type": "text", "required": False, "default": "data", "placeholder": "如 data 或 items（根数组留空）"},
        {"key": "users_data_path", "label": "员工数组 JSON 路径", "type": "text", "required": False, "default": "data", "placeholder": "如 data 或 items（根数组留空）"},
        {"key": "im_profile_field_override", "label": "回填 IM 外部身份提供方", "type": "select", "required": False, "options": [
            {"label": "不回填 IM 外部身份", "value": ""},
        ]},
        {"key": "login_code_webhook_url", "label": "验证码推送 Webhook", "type": "text", "required": False, "placeholder": "可选，POST {external_user_id, code, expire_minutes}"},
    ]

    def describe(self) -> dict[str, Any]:
        """Populate `im_profile_field_override` select options dynamically from registered notification plugins."""
        meta = super().describe()
        schema = [dict(f) for f in (meta.get("config_schema") or [])]
        try:
            from apps.notifications.plugins.registry import channel_plugin_registry

            dynamic_opts = [{"label": "不回填 IM 外部身份", "value": ""}]
            for prov in channel_plugin_registry.list_identity_providers():
                dynamic_opts.append(
                    {
                        "label": f"回填至 {prov['label']}",
                        "value": prov["provider"],
                    }
                )
            for field in schema:
                if field.get("key") == "im_profile_field_override":
                    field["options"] = dynamic_opts
        except Exception:
            pass
        meta["config_schema"] = schema
        return meta

    def _headers(self, config: dict[str, Any]) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        auth = str(config.get("authorization") or "").strip()
        if auth:
            headers["Authorization"] = auth
        return headers

    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        try:
            self.validate_config(config)
            r1 = requests.get(config["departments_url"].strip(), headers=self._headers(config), timeout=15)
            r1.raise_for_status()
            r2 = requests.get(config["users_url"].strip(), headers=self._headers(config), timeout=15)
            r2.raise_for_status()
            depts = _dig(r1.json(), str(config.get("departments_data_path") or "").strip())
            users = _dig(r2.json(), str(config.get("users_data_path") or "").strip())
            return {
                "ok": True,
                "detail": f"连接成功，接口返回 {len(depts or [])} 个部门、{len(users or [])} 名员工。",
                "meta": {"department_count": len(depts or []), "user_count": len(users or [])},
            }
        except Exception as exc:
            return {"ok": False, "detail": str(exc)}

    def fetch_directory(self, config: dict[str, Any]) -> IdentitySyncData:
        self.validate_config(config)
        headers = self._headers(config)
        d_resp = requests.get(config["departments_url"].strip(), headers=headers, timeout=20)
        d_resp.raise_for_status()
        u_resp = requests.get(config["users_url"].strip(), headers=headers, timeout=20)
        u_resp.raise_for_status()

        raw_depts = _dig(d_resp.json(), str(config.get("departments_data_path") or "").strip())
        raw_users = _dig(u_resp.json(), str(config.get("users_data_path") or "").strip())
        if not isinstance(raw_depts, list):
            raw_depts = []
        if not isinstance(raw_users, list):
            raw_users = []

        departments: list[ExternalDept] = []
        for d in raw_depts:
            if not isinstance(d, dict):
                continue
            ext_id = str(d.get("id") or d.get("external_id") or "").strip()
            if not ext_id:
                continue
            departments.append(
                ExternalDept(
                    external_id=ext_id,
                    name=str(d.get("name") or ext_id).strip(),
                    parent_external_id=str(d.get("parent_id") or d.get("parent_external_id") or "").strip(),
                    sort=int(d.get("sort") or d.get("order") or 1),
                    raw=d,
                )
            )

        users: list[ExternalUser] = []
        for u in raw_users:
            if not isinstance(u, dict):
                continue
            ext_id = str(u.get("id") or u.get("external_id") or u.get("userid") or "").strip()
            if not ext_id:
                continue
            dept_ids_raw = u.get("dept_ids") or u.get("department_ids") or u.get("departments") or []
            if isinstance(dept_ids_raw, (str, int)):
                dept_ids = [str(dept_ids_raw)]
            else:
                dept_ids = [str(x) for x in dept_ids_raw if str(x)]
            users.append(
                ExternalUser(
                    external_id=ext_id,
                    name=str(u.get("name") or ext_id).strip(),
                    username=str(u.get("username") or ext_id).strip(),
                    mobile=str(u.get("mobile") or u.get("phone") or "").strip(),
                    email=str(u.get("email") or "").strip(),
                    avatar=str(u.get("avatar") or "").strip(),
                    dept_external_ids=dept_ids,
                    active=bool(u.get("active", True)),
                    union_id=str(u.get("union_id") or ""),
                    title=str(u.get("title") or ""),
                    raw=u,
                )
            )

        return IdentitySyncData(departments=departments, users=users)

    def send_login_code(
        self,
        config: dict[str, Any],
        *,
        external_user_id: str,
        code: str,
        expire_minutes: int = 5,
    ) -> tuple[bool, str]:
        url = str(config.get("login_code_webhook_url") or "").strip()
        if not url:
            return False, "该通用 HTTP 身份源未配置登录验证码推送 Webhook URL。"
        try:
            resp = requests.post(
                url,
                headers=self._headers(config),
                json={
                    "external_user_id": external_user_id,
                    "code": code,
                    "expire_minutes": expire_minutes,
                },
                timeout=15,
            )
            if resp.status_code >= 400:
                return False, f"验证码 Webhook 返回 HTTP {resp.status_code}"
            return True, "已通过自定义 Webhook 发送登录验证码"
        except Exception as exc:
            return False, str(exc)
