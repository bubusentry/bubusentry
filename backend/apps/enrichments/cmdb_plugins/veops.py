"""VeOps CMDB (开源 VeOps 配置管理平台) connector plugin."""
from __future__ import annotations

import hashlib
from typing import Any

import requests

from .base import BaseCmdbPlugin, CmdbAssetRecord, CmdbPullResult


class VeOpsCmdbPlugin(BaseCmdbPlugin):
    plugin_type = "veops_cmdb"
    display_name = "VeOps CMDB"
    description = "通过开源 VeOps CMDB 搜索接口（/api/v0.1/ci/s）增量拉取指定 CI 类型（如物理机/虚拟机/应用）资产，支持原生 Key+Secret SHA1 签名与 Token 鉴权。"
    accent_color = "#8B5CF6"
    version = "1.1.0"
    sensitive_keys = ("api_key", "api_secret")
    default_field_mappings = {
        "cmdb_bu": "bu",
        "cmdb_owner": "op_duty",
        "cmdb_rd": "rd_duty",
        "cmdb_env": "env",
        "cmdb_idc": "idc",
        "cmdb_os": "os_version",
    }
    config_schema = [
        {
            "key": "api_base",
            "label": "VeOps 服务地址",
            "type": "text",
            "required": True,
            "placeholder": "https://cmdb.corp.local",
        },
        {
            "key": "ci_type",
            "label": "CI 模型标识 (ci_type)",
            "type": "text",
            "required": True,
            "default": "server",
            "placeholder": "如 server / vserver / host / project",
        },
        {
            "key": "api_key",
            "label": "API Key / Access Token",
            "type": "password",
            "required": False,
            "placeholder": "VeOps 用户/角色 Key（配合 API Secret 签名）或 Access-Token",
        },
        {
            "key": "api_secret",
            "label": "API Secret（原生 Key+Secret 签名）",
            "type": "password",
            "required": False,
            "placeholder": "填写后自动按 VeOps 原生 SHA1 算法计算 _key/_secret 签名",
        },
        {
            "key": "query",
            "label": "附加筛选表达式 (q)",
            "type": "text",
            "required": False,
            "default": "",
            "placeholder": "可选，如 _type:server,env:prod",
        },
    ]

    _SEARCH_PATH = "/api/v0.1/ci/s"

    def _auth_params_and_headers(
        self,
        config: dict[str, Any],
        path: str,
        params: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, str]]:
        headers = {"Accept": "application/json"}
        signed_params = {k: str(v) for k, v in params.items()}
        key = str(config.get("api_key") or "").strip()
        secret = str(config.get("api_secret") or "").strip()
        if key and secret:
            req_args = [
                signed_params[k]
                for k in sorted(signed_params.keys())
                if k not in ("_key", "_secret")
            ]
            sig = hashlib.sha1(
                f"{path}{secret}{''.join(req_args)}".encode("utf-8")
            ).hexdigest()
            signed_params["_key"] = key
            signed_params["_secret"] = sig
        elif key:
            if " " in key:
                headers["Authorization"] = key
            else:
                headers["Access-Token"] = key
                headers["Authorization"] = f"Bearer {key}"
        return signed_params, headers

    def _build_q(self, config: dict[str, Any]) -> str:
        custom_q = str(config.get("query") or "").strip()
        if custom_q:
            return custom_q
        ci_type = str(config.get("ci_type") or "server").strip()
        return f"_type:{ci_type}"

    def test_connection(self, config: dict[str, Any]) -> tuple[bool, str]:
        self.validate_config(config)
        base = str(config["api_base"]).strip().rstrip("/")
        params, headers = self._auth_params_and_headers(
            config,
            self._SEARCH_PATH,
            {"q": self._build_q(config), "page": 1, "count": 5},
        )
        try:
            resp = requests.get(
                f"{base}{self._SEARCH_PATH}",
                params=params,
                headers=headers,
                timeout=12,
            )
            resp.raise_for_status()
            body = resp.json()
            total = body.get("total") or body.get("numfound") or len(body.get("result") or [])
            return True, f"连接成功，匹配到 {total} 条 VeOps CI 资产"
        except Exception as exc:
            return False, f"连接失败：{exc}"

    def pull_assets(self, config: dict[str, Any]) -> CmdbPullResult:
        self.validate_config(config)
        base = str(config["api_base"]).strip().rstrip("/")
        ci_type = str(config.get("ci_type") or "server").strip()
        q = self._build_q(config)
        assets: list[CmdbAssetRecord] = []
        count = 200

        for page in range(1, 51):
            params, headers = self._auth_params_and_headers(
                config,
                self._SEARCH_PATH,
                {"q": q, "page": page, "count": count},
            )
            resp = requests.get(
                f"{base}{self._SEARCH_PATH}",
                params=params,
                headers=headers,
                timeout=20,
            )
            resp.raise_for_status()
            body = resp.json()
            items = body.get("result") or body.get("data") or []
            if not isinstance(items, list) or not items:
                break
            for item in items:
                if not isinstance(item, dict):
                    continue
                ext_id = str(item.get("_id") or item.get("ci_id") or item.get("id") or "")
                ip = str(item.get("ip") or item.get("private_ip") or item.get("host_ip") or "").strip()
                hostname = str(
                    item.get("hostname")
                    or item.get("host_name")
                    or item.get("server_name")
                    or item.get("vserver_name")
                    or item.get("project_name")
                    or item.get("name")
                    or ""
                ).strip()
                ext_id = ext_id or ip or hostname
                if not ext_id:
                    continue
                keys = [k for k in dict.fromkeys([ip, hostname, ext_id]) if k]
                assets.append(
                    CmdbAssetRecord(
                        external_id=ext_id[:128],
                        asset_type=ci_type[:32],
                        name=(hostname or ip or ext_id)[:128],
                        primary_ip=ip[:64],
                        hostname=hostname[:128],
                        lookup_keys=keys,
                        attributes=item,
                    )
                )
            if len(items) < count:
                break

        return CmdbPullResult(assets=assets)
