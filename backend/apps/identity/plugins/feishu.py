"""Built-in Feishu / Lark (飞书) Directory Sync + OAuth2 SSO + Bot Login Code Plugin."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

import requests

from .base import (
    BaseIdentityPlugin,
    ExternalDept,
    ExternalUser,
    IdentitySyncData,
    OAuthUserIdentity,
)


class FeishuDirectoryPlugin(BaseIdentityPlugin):
    plugin_type = "feishu_directory"
    display_name = "飞书（组织架构同步 + 扫码 SSO + 验证码）"
    description = (
        "自动同步飞书通讯录部门树与员工并绑定 feishu_userid (open_id)；"
        "支持飞书 OAuth2 扫码一键登录，以及通过飞书应用机器人私聊推送登录验证码。"
    )
    category = "im"
    im_profile_field = "feishu_userid"
    supports_directory_sync = True
    supports_sso = True
    supports_login_code = True
    sensitive_keys = ("app_secret",)
    config_schema = [
        {"key": "app_id", "label": "应用 App ID", "type": "text", "required": True, "placeholder": "cli_xxxxxxxxxxxxxxxx"},
        {"key": "app_secret", "label": "应用 App Secret", "type": "password", "required": True, "placeholder": "飞书企业自建应用 App Secret"},
        {"key": "root_dept_id", "label": "同步根部门 ID", "type": "text", "required": False, "default": "0", "placeholder": "默认 0（根组织）"},
        {"key": "sso_redirect_uri", "label": "自定义 SSO 回调 URL", "type": "text", "required": False, "default": "", "placeholder": "留空默认取当前访问域名（须加入飞书「安全设置 -> 重定向 URL」）"},
        {"key": "api_base", "label": "开放平台 API 地址", "type": "text", "required": False, "default": "https://open.feishu.cn", "placeholder": "https://open.feishu.cn（国际版 Lark 可改 open.larksuite.com）"},
    ]

    def _api_base(self, config: dict[str, Any]) -> str:
        return str(config.get("api_base") or "https://open.feishu.cn").strip().rstrip("/")

    def _get_tenant_token(self, config: dict[str, Any]) -> str:
        from apps.notifications.plugins.feishu_ws import get_feishu_tenant_access_token

        self.validate_config(config)
        token, err = get_feishu_tenant_access_token(
            self._api_base(config),
            config["app_id"].strip(),
            config["app_secret"].strip(),
        )
        if not token:
            raise RuntimeError(err or "飞书获取 tenant_access_token 失败")
        return token

    def _parse_json(self, resp: requests.Response) -> dict[str, Any]:
        try:
            data = resp.json()
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        resp.raise_for_status()
        return {}

    def _fetch_authorized_scopes(self, base: str, headers: dict[str, str]) -> tuple[list[str], list[str]]:
        """Query /open-apis/contact/v3/scopes for apps granted partial Contacts scope (not root dept 0)."""
        dept_ids: list[str] = []
        user_ids: list[str] = []
        page_token = ""
        while True:
            params: dict[str, Any] = {
                "department_id_type": "open_department_id",
                "user_id_type": "open_id",
                "page_size": 50,
            }
            if page_token:
                params["page_token"] = page_token
            resp = requests.get(
                f"{base}/open-apis/contact/v3/scopes",
                headers=headers,
                params=params,
                timeout=15,
            )
            data = self._parse_json(resp)
            if data.get("code", 0) != 0:
                raise RuntimeError(f"读取飞书通讯录授权范围失败: [{data.get('code')}] {data.get('msg')}")
            payload = data.get("data") or {}
            for d in payload.get("department_ids") or []:
                ds = str(d).strip()
                if ds and ds not in dept_ids:
                    dept_ids.append(ds)
            for u in payload.get("user_ids") or []:
                us = str(u).strip()
                if us and us not in user_ids:
                    user_ids.append(us)
            if not payload.get("has_more"):
                break
            page_token = str(payload.get("page_token") or "")
            if not page_token:
                break
        return dept_ids, user_ids

    @staticmethod
    def _build_external_dept(d: dict[str, Any]) -> ExternalDept | None:
        ext_id = str(d.get("open_department_id") or d.get("department_id") or "").strip()
        if not ext_id:
            return None
        parent_id = str(d.get("parent_department_id") or "").strip()
        if parent_id == "0":
            parent_id = ""
        return ExternalDept(
            external_id=ext_id,
            name=str(d.get("name") or f"部门-{ext_id}").strip(),
            parent_external_id=parent_id,
            sort=int(d.get("order") or 1),
            leader_external_id=str(d.get("leader_user_id") or ""),
            raw=d,
        )

    @staticmethod
    def _build_external_user(u: dict[str, Any]) -> ExternalUser | None:
        open_id = str(u.get("open_id") or "").strip()
        if not open_id:
            return None
        mobile = str(u.get("mobile") or "").strip()
        if mobile.startswith("+86"):
            mobile = mobile[3:].strip()
        status_obj = u.get("status") or {}
        is_active = not bool(status_obj.get("is_resigned")) and not bool(status_obj.get("is_frozen"))
        avatar_obj = u.get("avatar") or {}
        return ExternalUser(
            external_id=open_id,
            name=str(u.get("name") or open_id).strip(),
            username=str(u.get("user_id") or u.get("employee_no") or open_id).strip(),
            mobile=mobile,
            email=str(u.get("email") or u.get("enterprise_email") or "").strip(),
            avatar=str(avatar_obj.get("avatar_240") or avatar_obj.get("avatar_origin") or ""),
            dept_external_ids=[str(x) for x in (u.get("department_ids") or []) if str(x) and str(x) != "0"],
            active=is_active,
            union_id=str(u.get("union_id") or ""),
            title=str(u.get("job_title") or ""),
            raw=u,
        )

    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        try:
            base = self._api_base(config)
            token = self._get_tenant_token(config)
            headers = {"Authorization": f"Bearer {token}"}
            root_dept = str(config.get("root_dept_id") or "0").strip() or "0"
            resp = requests.get(
                f"{base}/open-apis/contact/v3/departments/{root_dept}/children",
                headers=headers,
                params={"department_id_type": "open_department_id", "page_size": 10, "fetch_child": "true"},
                timeout=15,
            )
            data = self._parse_json(resp)
            if data.get("code", 0) == 40004 and root_dept == "0":
                scope_depts, scope_users = self._fetch_authorized_scopes(base, headers)
                if scope_depts or scope_users:
                    return {
                        "ok": True,
                        "detail": (
                            f"飞书通讯录连接成功（按应用授权范围同步：已授权 {len(scope_depts)} 个部门、"
                            f"{len(scope_users)} 名直属可见成员；如需同步全公司部门请在飞书开放平台扩大通讯录权限范围）。"
                        ),
                        "meta": {
                            "scope_mode": "partial",
                            "authorized_dept_count": len(scope_depts),
                            "authorized_user_count": len(scope_users),
                        },
                    }
            if data.get("code", 0) != 0:
                return {"ok": False, "detail": f"Token 有效，但读取部门失败: [{data.get('code')}] {data.get('msg')}"}
            items = (data.get("data") or {}).get("items") or []
            return {
                "ok": True,
                "detail": f"飞书通讯录连接成功，已发现至少 {len(items)} 个部门。",
                "meta": {"scope_mode": "full", "sample_dept_count": len(items)},
            }
        except Exception as exc:
            return {"ok": False, "detail": str(exc)}

    def _fetch_dept_children(
        self, base: str, headers: dict[str, str], parent_dept: str
    ) -> tuple[list[ExternalDept], dict[str, Any] | None]:
        depts: list[ExternalDept] = []
        page_token = ""
        while True:
            params: dict[str, Any] = {
                "department_id_type": "open_department_id",
                "fetch_child": "true",
                "page_size": 50,
            }
            if page_token:
                params["page_token"] = page_token
            resp = requests.get(
                f"{base}/open-apis/contact/v3/departments/{parent_dept}/children",
                headers=headers,
                params=params,
                timeout=20,
            )
            data = self._parse_json(resp)
            if data.get("code", 0) != 0:
                return depts, data
            payload = data.get("data") or {}
            for d in payload.get("items") or []:
                ext_d = self._build_external_dept(d)
                if ext_d:
                    depts.append(ext_d)
            if not payload.get("has_more"):
                break
            page_token = str(payload.get("page_token") or "")
            if not page_token:
                break
        return depts, None

    def fetch_directory(self, config: dict[str, Any]) -> IdentitySyncData:
        token = self._get_tenant_token(config)
        base = self._api_base(config)
        headers = {"Authorization": f"Bearer {token}"}
        root_dept = str(config.get("root_dept_id") or "0").strip() or "0"

        warnings: list[str] = []
        departments_by_id: dict[str, ExternalDept] = {}
        dept_ids_to_scan: list[str] = []
        direct_user_ids: list[str] = []

        root_children, err_data = self._fetch_dept_children(base, headers, root_dept)
        if err_data is not None:
            if err_data.get("code") == 40004 and root_dept == "0":
                scope_depts, scope_users = self._fetch_authorized_scopes(base, headers)
                warnings.append(
                    f"飞书应用无根部门(0)权限（[40004]），已自动按应用授权范围拉取 "
                    f"{len(scope_depts)} 个授权部门与 {len(scope_users)} 名直属授权成员。"
                )
                direct_user_ids = scope_users
                for s_dept_id in scope_depts:
                    dept_ids_to_scan.append(s_dept_id)
                    d_resp = requests.get(
                        f"{base}/open-apis/contact/v3/departments/{s_dept_id}",
                        headers=headers,
                        params={"department_id_type": "open_department_id"},
                        timeout=15,
                    )
                    d_data = self._parse_json(d_resp)
                    if d_data.get("code", 0) == 0:
                        ext_d = self._build_external_dept((d_data.get("data") or {}).get("department") or {})
                        if ext_d:
                            departments_by_id[ext_d.external_id] = ext_d
                    sub_depts, sub_err = self._fetch_dept_children(base, headers, s_dept_id)
                    if sub_err is None:
                        for sd in sub_depts:
                            departments_by_id[sd.external_id] = sd
                            if sd.external_id not in dept_ids_to_scan:
                                dept_ids_to_scan.append(sd.external_id)
            else:
                raise RuntimeError(f"拉取飞书部门失败: [{err_data.get('code')}] {err_data.get('msg')}")
        else:
            for d in root_children:
                departments_by_id[d.external_id] = d
            dept_ids_to_scan = [root_dept] + list(departments_by_id.keys())

        users_by_id: dict[str, ExternalUser] = {}
        for dept_id in dept_ids_to_scan:
            u_page_token = ""
            while True:
                u_params: dict[str, Any] = {
                    "department_id": dept_id,
                    "department_id_type": "open_department_id",
                    "user_id_type": "open_id",
                    "page_size": 50,
                }
                if u_page_token:
                    u_params["page_token"] = u_page_token
                u_resp = requests.get(
                    f"{base}/open-apis/contact/v3/users/find_by_department",
                    headers=headers,
                    params=u_params,
                    timeout=20,
                )
                u_data = self._parse_json(u_resp)
                if u_data.get("code", 0) != 0:
                    warnings.append(
                        f"拉取部门 {dept_id} 成员跳过: [{u_data.get('code')}] {u_data.get('msg')}"
                    )
                    break
                u_payload = u_data.get("data") or {}
                for u in u_payload.get("items") or []:
                    ext_u = self._build_external_user(u)
                    if ext_u:
                        users_by_id[ext_u.external_id] = ext_u
                if not u_payload.get("has_more"):
                    break
                u_page_token = str(u_payload.get("page_token") or "")
                if not u_page_token:
                    break

        for open_id in direct_user_ids:
            if open_id in users_by_id:
                continue
            u_resp = requests.get(
                f"{base}/open-apis/contact/v3/users/{open_id}",
                headers=headers,
                params={"user_id_type": "open_id", "department_id_type": "open_department_id"},
                timeout=15,
            )
            u_data = self._parse_json(u_resp)
            if u_data.get("code", 0) == 0:
                ext_u = self._build_external_user((u_data.get("data") or {}).get("user") or {})
                if ext_u:
                    users_by_id[ext_u.external_id] = ext_u
            else:
                warnings.append(
                    f"拉取直属授权成员 {open_id} 跳过: [{u_data.get('code')}] {u_data.get('msg')}"
                )

        return IdentitySyncData(
            departments=list(departments_by_id.values()),
            users=list(users_by_id.values()),
            warnings=warnings,
        )

    def build_sso_authorize_url(
        self, config: dict[str, Any], *, redirect_uri: str, state: str
    ) -> str:
        app_id = str(config.get("app_id") or "").strip()
        if not app_id:
            raise ValueError("飞书扫码 SSO 需要配置 App ID。")
        params = urlencode(
            {
                "app_id": app_id,
                "redirect_uri": redirect_uri,
                "state": state,
            }
        )
        return f"{self._api_base(config)}/open-apis/authen/v1/authorize?{params}"

    def exchange_sso_code(
        self, config: dict[str, Any], *, code: str, redirect_uri: str
    ) -> OAuthUserIdentity:
        base = self._api_base(config)
        token = self._get_tenant_token(config)
        resp = requests.post(
            f"{base}/open-apis/authen/v1/oidc/access_token",
            headers={"Authorization": f"Bearer {token}"},
            json={"grant_type": "authorization_code", "code": code},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("code", 0) != 0:
            raise RuntimeError(f"飞书换取 OIDC Token 失败: [{data.get('code')}] {data.get('msg')}")
        user_token = (data.get("data") or {}).get("access_token")
        u_resp = requests.get(
            f"{base}/open-apis/authen/v1/user_info",
            headers={"Authorization": f"Bearer {user_token}"},
            timeout=15,
        )
        u_resp.raise_for_status()
        u_json = u_resp.json()
        if u_json.get("code", 0) != 0:
            raise RuntimeError(f"飞书获取用户信息失败: [{u_json.get('code')}] {u_json.get('msg')}")
        info = u_json.get("data") or {}
        open_id = str(info.get("open_id") or "").strip()
        mobile = str(info.get("mobile") or "").strip()
        if mobile.startswith("+86"):
            mobile = mobile[3:].strip()
        return OAuthUserIdentity(
            external_id=open_id,
            name=str(info.get("name") or open_id),
            username=str(info.get("user_id") or open_id),
            mobile=mobile,
            email=str(info.get("email") or info.get("enterprise_email") or ""),
            avatar=str(info.get("avatar_url") or ""),
            union_id=str(info.get("union_id") or ""),
            raw=info,
        )

    def send_login_code(
        self,
        config: dict[str, Any],
        *,
        external_user_id: str,
        code: str,
        expire_minutes: int = 5,
    ) -> tuple[bool, str]:
        import json

        try:
            token = self._get_tenant_token(config)
            resp = requests.post(
                f"{self._api_base(config)}/open-apis/im/v1/messages",
                headers={"Authorization": f"Bearer {token}"},
                params={"receive_id_type": "open_id"},
                json={
                    "receive_id": external_user_id,
                    "msg_type": "text",
                    "content": json.dumps(
                        {
                            "text": f"【BubuSentry 登录验证码】您的验证码为：{code}，{expire_minutes} 分钟内有效。请勿泄露给他人。"
                        },
                        ensure_ascii=False,
                    ),
                },
                timeout=15,
            )
            data = resp.json()
            if data.get("code", 0) != 0:
                return False, f"飞书发送验证码失败: [{data.get('code')}] {data.get('msg')}"
            return True, "已通过飞书应用机器人发送登录验证码"
        except Exception as exc:
            return False, str(exc)
