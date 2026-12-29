"""Built-in WeCom (企业微信) Directory Sync + OAuth2 SSO + App Login Code Plugin.

Fully compliant with WeCom contact API security upgrade (doc 96079 & post-2022-06-20 self-built app rules):
- Prioritizes Self-Built App Secret (通讯录同步 Secret only returns IDs per doc 96079).
- Automatically cascades department fetch: `department/list` -> `department/simplelist` + `department/get`.
- Automatically cascades user fetch: `user/list` -> `user/simplelist` -> `POST user/list_id` (paginated) + `user/get`.
- Supports OAuth2 `user_ticket` -> `POST auth/getuserdetail` to backfill employee-authorized mobile/email/avatar.
"""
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


def _explain_wecom_err(errcode: int, errmsg: str) -> str:
    if errcode == 60020:
        return f"企业微信 IP 白名单拦截 [60020]：请将本服务器出口 IP 加入该自建应用的「企业可信 IP」。原始信息：{errmsg}"
    if errcode in (48002, 60011):
        return (
            f"企业微信权限不足 [{errcode}]：根据企业微信 96079 规范，请使用「企业自建应用 Secret」（而非通讯录同步 Secret），"
            f"并在企微后台将需要同步的部门加入该应用的「可见范围」。原始信息：{errmsg}"
        )
    return f"[{errcode}] {errmsg}"


class WeComDirectoryPlugin(BaseIdentityPlugin):
    plugin_type = "wecom_directory"
    display_name = "企业微信（自建应用同步 + 扫码 SSO + 验证码）"
    description = (
        "适配企业微信 96079 新规：推荐使用「企业自建应用 Secret + AgentID」同步可见范围内的部门与员工（自动降级兼容 simplelist / list_id），"
        "自动绑定 wecom_userid；支持扫码 SSO（首次授权通过 getuserdetail 自动回填手机号）及自建应用推送登录验证码。"
    )
    category = "im"
    im_profile_field = "wecom_userid"
    supports_directory_sync = True
    supports_sso = True
    supports_login_code = True
    sensitive_keys = ("corp_secret",)
    config_schema = [
        {"key": "corp_id", "label": "企业 ID (CorpID)", "type": "text", "required": True, "placeholder": "wwxxxxxxxxxxxxxxxx"},
        {"key": "corp_secret", "label": "自建应用 Secret", "type": "password", "required": True, "placeholder": "请填「应用管理 -> 自建应用」Secret（96079 规范下通讯录同步 Secret 仅返回 ID）"},
        {"key": "agent_id", "label": "自建应用 AgentID", "type": "text", "required": False, "placeholder": "如 1000002（SSO 扫码与推送登录验证码必填）"},
        {"key": "root_dept_id", "label": "同步根部门 ID", "type": "text", "required": False, "default": "", "placeholder": "可选，留空按自建应用可见范围自动拉取，或指定如 1"},
        {"key": "sso_mode", "label": "扫码 / 授权登录模式", "type": "select", "required": False, "default": "wwlogin", "options": [
            {"label": "PC 浏览器二维码扫码登录（wwlogin，推荐）", "value": "wwlogin"},
            {"label": "企微客户端内嵌授权（snsapi_privateinfo，可授权手机号）", "value": "oauth2_privateinfo"},
        ]},
        {"key": "sso_redirect_uri", "label": "自定义 SSO 回调 URL", "type": "text", "required": False, "default": "", "placeholder": "留空默认取当前访问域名；若已备案可信域名可填如 https://alert.corp.com/"},
        {"key": "api_base", "label": "企微 API 地址", "type": "text", "required": False, "default": "https://qyapi.weixin.qq.com", "placeholder": "默认 https://qyapi.weixin.qq.com（私有化可改）"},
    ]

    def _api_base(self, config: dict[str, Any]) -> str:
        return str(config.get("api_base") or "https://qyapi.weixin.qq.com").strip().rstrip("/")

    def _get_token(self, config: dict[str, Any]) -> str:
        self.validate_config(config)
        url = f"{self._api_base(config)}/cgi-bin/gettoken"
        resp = requests.get(
            url,
            params={"corpid": config["corp_id"].strip(), "corpsecret": config["corp_secret"].strip()},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("errcode", 0) != 0:
            raise RuntimeError(f"企业微信获取 token 失败: {_explain_wecom_err(data.get('errcode', -1), str(data.get('errmsg', '')))}")
        return data["access_token"]

    def _fetch_departments(
        self, base: str, token: str, root_dept: str, warnings: list[str]
    ) -> list[ExternalDept]:
        params: dict[str, Any] = {"access_token": token}
        if root_dept:
            params["id"] = root_dept

        # 1. Try full department/list first
        dept_resp = requests.get(f"{base}/cgi-bin/department/list", params=params, timeout=20)
        dept_resp.raise_for_status()
        dept_data = dept_resp.json()

        raw_depts: list[dict[str, Any]] = []
        if dept_data.get("errcode", 0) == 0 and (dept_data.get("department") or []):
            raw_depts = dept_data.get("department") or []
            # Per doc 96079, contact sync secret returns objects without `name`
            if raw_depts and not any(d.get("name") for d in raw_depts):
                warnings.append(
                    "检测到企微接口未返回部门名称（符合 96079 通讯录同步 Secret 限制）；如需同步真实部门名，请改用「企业自建应用 Secret」。"
                )
        else:
            # 2. Fallback to department/simplelist + department/get (recommended under doc 96079)
            simple_resp = requests.get(f"{base}/cgi-bin/department/simplelist", params=params, timeout=20)
            simple_resp.raise_for_status()
            simple_data = simple_resp.json()
            if simple_data.get("errcode", 0) != 0:
                err_code = int(dept_data.get("errcode") or simple_data.get("errcode") or -1)
                err_msg = str(dept_data.get("errmsg") or simple_data.get("errmsg") or "")
                raise RuntimeError(f"拉取企微部门失败: {_explain_wecom_err(err_code, err_msg)}")

            warnings.append(
                f"企微 department/list 受限 ({dept_data.get('errcode')})，已自动降级为 department/simplelist + department/get。"
            )
            simple_items = simple_data.get("department_id") or []
            detail_missing_count = 0
            for item in simple_items:
                did = item.get("id")
                if did is None:
                    continue
                merged = dict(item)
                # Best-effort fetch single department name via department/get (cap at 200 to avoid rate burst)
                if len(raw_depts) < 200:
                    try:
                        g_resp = requests.get(
                            f"{base}/cgi-bin/department/get",
                            params={"access_token": token, "id": did},
                            timeout=10,
                        )
                        g_json = g_resp.json()
                        if g_json.get("errcode", 0) == 0 and isinstance(g_json.get("department"), dict):
                            merged.update(g_json["department"])
                        else:
                            detail_missing_count += 1
                    except Exception:
                        detail_missing_count += 1
                raw_depts.append(merged)
            if detail_missing_count > 0:
                warnings.append(
                    f"有 {detail_missing_count} 个部门未能读取部门名（如使用通讯录同步 Secret，96079 规范仅返回部门 ID）。"
                )

        known_ids = {str(d.get("id")) for d in raw_depts if d.get("id") is not None}
        departments: list[ExternalDept] = []
        for d in raw_depts:
            if d.get("id") is None:
                continue
            ext_id = str(d.get("id"))
            parent_id = str(d.get("parentid") or "")
            if parent_id == "0" or parent_id not in known_ids:
                parent_id = ""
            leaders = d.get("department_leader") or []
            departments.append(
                ExternalDept(
                    external_id=ext_id,
                    name=str(d.get("name") or f"部门-{ext_id}").strip(),
                    parent_external_id=parent_id,
                    sort=int(d.get("order") or 1),
                    leader_external_id=str(leaders[0]) if leaders else "",
                    raw=d,
                )
            )
        return departments

    def _fetch_users_via_list_id(
        self, base: str, token: str, warnings: list[str]
    ) -> dict[str, ExternalUser]:
        """Doc 96079 compliant paginated `POST /cgi-bin/user/list_id` + best-effort `user/get` enrichment."""
        user_depts: dict[str, list[str]] = {}
        cursor = ""
        for _ in range(50):
            payload: dict[str, Any] = {"limit": 1000}
            if cursor:
                payload["cursor"] = cursor
            resp = requests.post(
                f"{base}/cgi-bin/user/list_id",
                params={"access_token": token},
                json=payload,
                timeout=20,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errcode", 0) != 0:
                raise RuntimeError(
                    f"拉取企微成员 ID 列表 (user/list_id) 失败: {_explain_wecom_err(data.get('errcode', -1), str(data.get('errmsg', '')))}"
                )
            for row in data.get("dept_user") or []:
                uid = str(row.get("userid") or "").strip()
                if not uid:
                    continue
                did = str(row.get("department") or "").strip()
                bucket = user_depts.setdefault(uid, [])
                if did and did not in bucket:
                    bucket.append(did)
            cursor = str(data.get("next_cursor") or "").strip()
            if not cursor:
                break

        users_by_id: dict[str, ExternalUser] = {}
        enriched_ok = 0
        for idx, (uid, dids) in enumerate(user_depts.items()):
            detail: dict[str, Any] = {}
            if idx < 500:
                try:
                    u_resp = requests.get(
                        f"{base}/cgi-bin/user/get",
                        params={"access_token": token, "userid": uid},
                        timeout=10,
                    )
                    u_json = u_resp.json()
                    if u_json.get("errcode", 0) == 0 and u_json.get("name"):
                        detail = u_json
                        enriched_ok += 1
                except Exception:
                    pass
            status_val = int(detail.get("status") or 1)
            users_by_id[uid] = ExternalUser(
                external_id=uid,
                name=str(detail.get("name") or uid).strip(),
                username=uid,
                mobile=str(detail.get("mobile") or "").strip(),
                email=str(detail.get("email") or detail.get("biz_mail") or "").strip(),
                avatar=str(detail.get("avatar") or detail.get("thumb_avatar") or "").strip(),
                dept_external_ids=[str(x) for x in (detail.get("department") or dids) if str(x)],
                active=status_val not in (2, 5),
                union_id=str(detail.get("open_userid") or "").strip(),
                title=str(detail.get("position") or "").strip(),
                raw=detail or {"userid": uid, "department": dids},
            )

        if user_depts and enriched_ok == 0:
            warnings.append(
                "已通过 user/list_id 同步全量成员 UserID 与部门归属，但未能读取姓名/手机号（96079 规范下通讯录同步 Secret 仅返回 ID，建议改用自建应用 Secret）。"
            )
        return users_by_id

    def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        try:
            token = self._get_token(config)
            base = self._api_base(config)
            # Try department/simplelist first (works for both self-built apps & contact sync under doc 96079)
            s_resp = requests.get(
                f"{base}/cgi-bin/department/simplelist",
                params={"access_token": token},
                timeout=15,
            )
            s_data = s_resp.json()
            if s_data.get("errcode", 0) == 0:
                depts = s_data.get("department_id") or []
                # Probe whether full department/list (names) is also available
                d_resp = requests.get(
                    f"{base}/cgi-bin/department/list",
                    params={"access_token": token},
                    timeout=15,
                )
                d_data = d_resp.json()
                has_names = d_data.get("errcode", 0) == 0 and any(
                    d.get("name") for d in (d_data.get("department") or [])
                )
                hint = (
                    f"连接成功，可读取 {len(depts)} 个企业微信部门（含部门名称）。"
                    if has_names
                    else f"连接成功，可读取 {len(depts)} 个部门 ID（注意：当前 Secret 未返回部门名称，符合 96079 通讯录同步 Secret 限制，建议使用自建应用 Secret）。"
                )
                return {
                    "ok": True,
                    "detail": hint,
                    "meta": {"department_count": len(depts), "has_department_names": has_names},
                }

            # Fallback to user/list_id probe
            u_resp = requests.post(
                f"{base}/cgi-bin/user/list_id",
                params={"access_token": token},
                json={"limit": 10},
                timeout=15,
            )
            u_data = u_resp.json()
            if u_data.get("errcode", 0) == 0:
                cnt = len(u_data.get("dept_user") or [])
                return {
                    "ok": True,
                    "detail": f"连接成功（user/list_id 可用，首页返回 {cnt} 条成员归属记录）。",
                    "meta": {"sample_user_count": cnt},
                }

            return {
                "ok": False,
                "detail": f"Token 有效，但通讯录读取失败: {_explain_wecom_err(s_data.get('errcode', -1), str(s_data.get('errmsg', '')))}",
            }
        except Exception as exc:
            return {"ok": False, "detail": str(exc)}

    def fetch_directory(self, config: dict[str, Any]) -> IdentitySyncData:
        token = self._get_token(config)
        base = self._api_base(config)
        root_dept = str(config.get("root_dept_id") or "").strip()
        warnings: list[str] = []

        departments = self._fetch_departments(base, token, root_dept, warnings)

        # Determine root department IDs to scan when using user/list / user/simplelist
        scan_root_ids: list[str] = []
        if root_dept:
            scan_root_ids = [root_dept]
        elif departments:
            top_ids = [d.external_id for d in departments if not d.parent_external_id]
            scan_root_ids = top_ids or [departments[0].external_id]
        else:
            scan_root_ids = ["1"]

        users_by_id: dict[str, ExternalUser] = {}
        classic_ok = False
        last_err: tuple[int, str] = (0, "")

        for dept_id in scan_root_ids:
            u_resp = requests.get(
                f"{base}/cgi-bin/user/list",
                params={"access_token": token, "department_id": dept_id, "fetch_child": 1},
                timeout=30,
            )
            u_resp.raise_for_status()
            u_data = u_resp.json()
            if u_data.get("errcode", 0) != 0:
                last_err = (int(u_data.get("errcode") or -1), str(u_data.get("errmsg") or ""))
                # Try simplelist on same dept
                s_resp = requests.get(
                    f"{base}/cgi-bin/user/simplelist",
                    params={"access_token": token, "department_id": dept_id, "fetch_child": 1},
                    timeout=30,
                )
                s_resp.raise_for_status()
                u_data = s_resp.json()
                if u_data.get("errcode", 0) != 0:
                    last_err = (int(u_data.get("errcode") or -1), str(u_data.get("errmsg") or ""))
                    continue
            classic_ok = True
            for u in u_data.get("userlist") or []:
                uid = str(u.get("userid") or "").strip()
                if not uid:
                    continue
                dept_ids = [str(x) for x in (u.get("department") or []) if str(x)]
                status_val = int(u.get("status") or 1)
                users_by_id[uid] = ExternalUser(
                    external_id=uid,
                    name=str(u.get("name") or uid).strip(),
                    username=uid,
                    mobile=str(u.get("mobile") or "").strip(),
                    email=str(u.get("email") or u.get("biz_mail") or "").strip(),
                    avatar=str(u.get("avatar") or u.get("thumb_avatar") or "").strip(),
                    dept_external_ids=dept_ids,
                    active=status_val not in (2, 5),
                    union_id=str(u.get("open_userid") or "").strip(),
                    title=str(u.get("position") or "").strip(),
                    raw=u,
                )

        if not classic_ok:
            warnings.append(
                f"企微 user/list 与 simplelist 返回 [{last_err[0]}] {last_err[1]}，已自动降级为 96079 合规接口 POST user/list_id + user/get。"
            )
            users_by_id = self._fetch_users_via_list_id(base, token, warnings)

        user_list = list(users_by_id.values())
        if user_list and not any(u.mobile for u in user_list):
            warnings.append(
                "本次同步未获取到员工手机号（企业微信 2022-06-20 后新建自建应用默认不返回手机号）。"
                "员工可通过「企业微信扫码 SSO」首次授权自动回填手机号，或直接在登录页使用「企业账号/UserID + 企微验证码」登录。"
            )

        return IdentitySyncData(
            departments=departments,
            users=user_list,
            warnings=warnings,
        )

    def build_sso_authorize_url(
        self, config: dict[str, Any], *, redirect_uri: str, state: str
    ) -> str:
        corp_id = str(config.get("corp_id") or "").strip()
        agent_id = str(config.get("agent_id") or "").strip()
        if not corp_id or not agent_id:
            raise ValueError("企业微信扫码 SSO 需要同时配置 CorpID 与自建应用 AgentID。")
        effective_redirect = str(config.get("sso_redirect_uri") or "").strip() or redirect_uri
        mode = str(config.get("sso_mode") or "wwlogin").strip()
        if mode == "oauth2_privateinfo":
            # In-WeCom client OAuth2 URL supporting user_ticket -> auth/getuserdetail (mobile/email)
            params = urlencode(
                {
                    "appid": corp_id,
                    "redirect_uri": effective_redirect,
                    "response_type": "code",
                    "scope": "snsapi_privateinfo",
                    "agentid": agent_id,
                    "state": state,
                }
            )
            return f"https://open.weixin.qq.com/connect/oauth2/authorize?{params}#wechat_redirect"
        # Standard PC Web QR code login (requires configuring trusted callback domain in WeCom App settings)
        params = urlencode(
            {
                "login_type": "CorpApp",
                "appid": corp_id,
                "agentid": agent_id,
                "redirect_uri": effective_redirect,
                "state": state,
            }
        )
        return f"https://login.work.weixin.qq.com/wwlogin/sso/login?{params}"

    def exchange_sso_code(
        self, config: dict[str, Any], *, code: str, redirect_uri: str
    ) -> OAuthUserIdentity:
        token = self._get_token(config)
        base = self._api_base(config)
        resp = requests.get(
            f"{base}/cgi-bin/auth/getuserinfo",
            params={"access_token": token, "code": code},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("errcode", 0) != 0:
            raise RuntimeError(
                f"企业微信换取登录身份失败: {_explain_wecom_err(data.get('errcode', -1), str(data.get('errmsg', '')))}"
            )
        userid = str(data.get("userid") or data.get("UserId") or "").strip()
        if not userid:
            raise RuntimeError("该微信账号不属于当前企业微信组织。")

        # 1. Best-effort fetch user-authorized mobile/email/avatar via `user_ticket` (post-2022-06-20 official way!)
        private_detail: dict[str, Any] = {}
        user_ticket = str(data.get("user_ticket") or "").strip()
        if user_ticket:
            try:
                p_resp = requests.post(
                    f"{base}/cgi-bin/auth/getuserdetail",
                    params={"access_token": token},
                    json={"user_ticket": user_ticket},
                    timeout=15,
                )
                p_json = p_resp.json()
                if p_json.get("errcode", 0) == 0:
                    private_detail = p_json
            except Exception:
                pass

        # 2. Best-effort enrich basic profile (name, dept) via `user/get`
        basic_detail: dict[str, Any] = {}
        try:
            u_resp = requests.get(
                f"{base}/cgi-bin/user/get",
                params={"access_token": token, "userid": userid},
                timeout=15,
            )
            u_json = u_resp.json()
            if u_json.get("errcode", 0) == 0:
                basic_detail = u_json
        except Exception:
            pass

        merged = {**basic_detail, **private_detail}
        return OAuthUserIdentity(
            external_id=userid,
            name=str(merged.get("name") or userid),
            username=userid,
            mobile=str(merged.get("mobile") or ""),
            email=str(merged.get("email") or merged.get("biz_mail") or ""),
            avatar=str(merged.get("avatar") or ""),
            union_id=str(merged.get("open_userid") or ""),
            raw=merged or data,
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
            return False, "企业微信推送登录验证码需配置自建应用 AgentID。"
        try:
            token = self._get_token(config)
            resp = requests.post(
                f"{self._api_base(config)}/cgi-bin/message/send",
                params={"access_token": token},
                json={
                    "touser": external_user_id,
                    "msgtype": "text",
                    "agentid": int(agent_id),
                    "text": {
                        "content": f"【BubuSentry 登录验证码】您的验证码为：{code}，{expire_minutes} 分钟内有效。请勿泄露给他人。"
                    },
                },
                timeout=15,
            )
            data = resp.json()
            if data.get("errcode", 0) != 0:
                return False, f"企微发送验证码失败: {_explain_wecom_err(data.get('errcode', -1), str(data.get('errmsg', '')))}"
            return True, "已通过企业微信自建应用发送登录验证码"
        except Exception as exc:
            return False, str(exc)
