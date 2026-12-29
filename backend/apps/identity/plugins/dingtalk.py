"""Built-in DingTalk (钉钉) Directory Sync + OAuth2 SSO + Work Notice Login Code Plugin."""
from __future__ import annotations

from collections import deque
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


class DingTalkDirectoryPlugin(BaseIdentityPlugin):
    plugin_type = "dingtalk_directory"
    display_name = "钉钉（组织架构同步 + 扫码 SSO + 验证码）"
    description = (
        "自动同步钉钉部门树与员工并绑定 dingtalk_userid；"
        "支持钉钉 OAuth2 扫码登录，以及通过工作通知推送登录验证码。"
    )
    category = "im"
    im_profile_field = "dingtalk_userid"
    supports_directory_sync = True
    supports_sso = True
    supports_login_code = True
    sensitive_keys = ("app_secret",)
    config_schema = [
        {"key": "app_key", "label": "AppKey / ClientId", "type": "text", "required": True, "placeholder": "dingxxxxxxxxxxxxxxxx"},
        {"key": "app_secret", "label": "AppSecret / Secret", "type": "password", "required": True, "placeholder": "钉钉应用 AppSecret"},
        {"key": "agent_id", "label": "应用 AgentId", "type": "text", "required": False, "placeholder": "推送工作通知验证码必填"},
        {"key": "root_dept_id", "label": "同步根部门 ID", "type": "text", "required": False, "default": "1", "placeholder": "默认 1（根部门）"},
        {"key": "sso_redirect_uri", "label": "自定义 SSO 回调 URL", "type": "text", "required": False, "default": "", "placeholder": "留空默认取当前访问域名（须加入钉钉「登录与分享 -> 回调域名」）"},
        {"key": "api_base", "label": "开放平台 API 地址", "type": "text", "required": False, "default": "https://oapi.dingtalk.com", "placeholder": "https://oapi.dingtalk.com"},
    ]

    def _api_base(self, config: dict[str, Any]) -> str:
        return str(config.get("api_base") or "https://oapi.dingtalk.com").strip().rstrip("/")

    def _get_token(self, config: dict[str, Any]) -> str:
        self.validate_config(config)
        resp = requests.get(
            f"{self._api_base(config)}/gettoken",
            params={"appkey": config["app_key"].strip(), "appsecret": config["app_secret"].strip()},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("errcode", 0) != 0:
            raise RuntimeError(f"钉钉获取 access_token 失败: [{data.get('errcode')}] {data.get('errmsg')}")
        return data["access_token"]

    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        try:
            token = self._get_token(config)
            resp = requests.post(
                f"{self._api_base(config)}/topapi/v2/department/listsub",
                params={"access_token": token},
                json={"dept_id": int(config.get("root_dept_id") or 1)},
                timeout=15,
            )
            data = resp.json()
            if data.get("errcode", 0) != 0:
                return {"ok": False, "detail": f"Token 有效，但读取部门失败: [{data.get('errcode')}] {data.get('errmsg')}"}
            items = data.get("result") or []
            return {
                "ok": True,
                "detail": f"钉钉通讯录连接成功，根部门下包含 {len(items)} 个直属子部门。",
                "meta": {"sub_dept_count": len(items)},
            }
        except Exception as exc:
            return {"ok": False, "detail": str(exc)}

    def fetch_directory(self, config: dict[str, Any]) -> IdentitySyncData:
        token = self._get_token(config)
        base = self._api_base(config)
        root_id = int(config.get("root_dept_id") or 1)

        departments: list[ExternalDept] = []
        visited_depts: set[int] = set()
        queue: deque[int] = deque([root_id])

        while queue:
            cur_id = queue.popleft()
            if cur_id in visited_depts:
                continue
            visited_depts.add(cur_id)
            resp = requests.post(
                f"{base}/topapi/v2/department/listsub",
                params={"access_token": token},
                json={"dept_id": cur_id},
                timeout=20,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errcode", 0) != 0:
                raise RuntimeError(f"拉取钉钉部门失败: [{data.get('errcode')}] {data.get('errmsg')}")
            for d in data.get("result") or []:
                did = int(d["dept_id"])
                parent_id = str(d.get("parent_id") or "")
                if parent_id == str(root_id):
                    parent_id = ""
                departments.append(
                    ExternalDept(
                        external_id=str(did),
                        name=str(d.get("name") or f"部门-{did}").strip(),
                        parent_external_id=parent_id,
                        sort=int(d.get("order") or 1),
                        raw=d,
                    )
                )
                queue.append(did)

        users_by_id: dict[str, ExternalUser] = {}
        for dept_id in list(visited_depts):
            cursor = 0
            while True:
                u_resp = requests.post(
                    f"{base}/topapi/v2/user/list",
                    params={"access_token": token},
                    json={"dept_id": dept_id, "cursor": cursor, "size": 100},
                    timeout=20,
                )
                u_resp.raise_for_status()
                u_data = u_resp.json()
                if u_data.get("errcode", 0) != 0:
                    break
                result = u_data.get("result") or {}
                for u in result.get("list") or []:
                    uid = str(u.get("userid") or "").strip()
                    if not uid:
                        continue
                    users_by_id[uid] = ExternalUser(
                        external_id=uid,
                        name=str(u.get("name") or uid).strip(),
                        username=uid,
                        mobile=str(u.get("mobile") or "").strip(),
                        email=str(u.get("email") or u.get("org_email") or "").strip(),
                        avatar=str(u.get("avatar") or "").strip(),
                        dept_external_ids=[str(x) for x in (u.get("dept_id_list") or []) if str(x) != str(root_id)],
                        active=bool(u.get("active", True)),
                        union_id=str(u.get("unionid") or ""),
                        title=str(u.get("title") or ""),
                        raw=u,
                    )
                if not result.get("has_more"):
                    break
                cursor = int(result.get("next_cursor") or 0)
                if cursor <= 0:
                    break

        return IdentitySyncData(departments=departments, users=list(users_by_id.values()))

    def build_sso_authorize_url(
        self, config: dict[str, Any], *, redirect_uri: str, state: str
    ) -> str:
        app_key = str(config.get("app_key") or "").strip()
        if not app_key:
            raise ValueError("钉钉扫码 SSO 需要配置 AppKey / ClientId。")
        params = urlencode(
            {
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "client_id": app_key,
                "scope": "openid",
                "state": state,
                "prompt": "consent",
            }
        )
        return f"https://login.dingtalk.com/oauth2/auth?{params}"

    def exchange_sso_code(
        self, config: dict[str, Any], *, code: str, redirect_uri: str
    ) -> OAuthUserIdentity:
        t_resp = requests.post(
            "https://api.dingtalk.com/v1.0/oauth2/userAccessToken",
            json={
                "clientId": config["app_key"].strip(),
                "clientSecret": config["app_secret"].strip(),
                "code": code,
                "grantType": "authorization_code",
            },
            timeout=15,
        )
        t_resp.raise_for_status()
        user_token = t_resp.json().get("accessToken")
        if not user_token:
            raise RuntimeError("钉钉换取用户访问令牌失败。")

        me_resp = requests.get(
            "https://api.dingtalk.com/v1.0/contact/users/me",
            headers={"x-acs-dingtalk-access-token": user_token},
            timeout=15,
        )
        me_resp.raise_for_status()
        me = me_resp.json()
        union_id = str(me.get("unionId") or "").strip()
        ext_uid = union_id

        # Map unionId -> enterprise userid
        try:
            corp_token = self._get_token(config)
            u_resp = requests.post(
                f"{self._api_base(config)}/topapi/user/getbyunionid",
                params={"access_token": corp_token},
                json={"unionid": union_id},
                timeout=15,
            )
            u_json = u_resp.json()
            if u_json.get("errcode", 0) == 0 and (u_json.get("result") or {}).get("userid"):
                ext_uid = str(u_json["result"]["userid"])
        except Exception:
            pass

        return OAuthUserIdentity(
            external_id=ext_uid,
            name=str(me.get("nick") or ext_uid),
            username=ext_uid,
            mobile=str(me.get("mobile") or ""),
            email=str(me.get("email") or ""),
            avatar=str(me.get("avatarUrl") or ""),
            union_id=union_id,
            raw=me,
        )

    def send_login_code(
        self,
        config: dict[str, Any],
        *,
        external_user_id: str,
        code: str,
        expire_minutes: int = 5,
    ) -> tuple[bool, str]:
        agent_id = str(config.get("agent_id") or "").strip()
        if not agent_id:
            return False, "钉钉推送工作通知验证码需配置 AgentId。"
        try:
            token = self._get_token(config)
            resp = requests.post(
                f"{self._api_base(config)}/topapi/message/corpconversation/asyncsend_v2",
                params={"access_token": token},
                json={
                    "agent_id": int(agent_id),
                    "userid_list": external_user_id,
                    "msg": {
                        "msgtype": "text",
                        "text": {
                            "content": f"【BubuSentry 登录验证码】您的验证码为：{code}，{expire_minutes} 分钟内有效。请勿泄露给他人。"
                        },
                    },
                },
                timeout=15,
            )
            data = resp.json()
            if data.get("errcode", 0) != 0:
                return False, f"钉钉发送验证码失败: [{data.get('errcode')}] {data.get('errmsg')}"
            return True, "已通过钉钉工作通知发送登录验证码"
        except Exception as exc:
            return False, str(exc)
