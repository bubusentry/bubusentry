"""BlueKing CMDB (bk-cmdb / 蓝鲸配置平台) connector plugin."""
from __future__ import annotations

from typing import Any

import requests

from .base import BaseCmdbPlugin, CmdbAssetRecord, CmdbPullResult


class BlueKingCmdbPlugin(BaseCmdbPlugin):
    plugin_type = "blueking_cmdb"
    display_name = "蓝鲸 CMDB (bk-cmdb)"
    description = "支持蓝鲸 PaaS 网关（ESB / APIGW）与开源版 bk-cmdb 直连（CC v3 API）两种接入模式，拉取主机与业务集群拓扑属性。"
    accent_color = "#3A84FF"
    version = "1.1.0"
    sensitive_keys = ("bk_app_secret", "bk_token")
    default_field_mappings = {
        "cmdb_biz": "bk_biz_name",
        "cmdb_set": "bk_set_name",
        "cmdb_module": "bk_module_name",
        "cmdb_owner": "operator",
        "cmdb_os": "bk_os_name",
        "cmdb_idc": "bk_cloud_name",
    }
    config_schema = [
        {
            "key": "api_mode",
            "label": "接入协议模式",
            "type": "select",
            "required": False,
            "default": "esb",
            "options": [
                {"label": "蓝鲸 PaaS 网关 (ESB / APIGW)", "value": "esb"},
                {"label": "开源版 bk-cmdb 直连 (CC v3 API)", "value": "direct_v3"},
            ],
        },
        {
            "key": "api_base",
            "label": "CMDB / 网关地址",
            "type": "text",
            "required": True,
            "placeholder": "ESB 填 https://bkapi.corp.local/api/c/compapi/v2/cc；直连填 http://cmdb-api:8080",
        },
        {
            "key": "bk_app_code",
            "label": "应用编码 (bk_app_code)",
            "type": "text",
            "required": False,
            "placeholder": "ESB / APIGW 模式必填；直连模式可留空",
        },
        {
            "key": "bk_app_secret",
            "label": "应用密钥 (bk_app_secret)",
            "type": "password",
            "required": False,
            "placeholder": "ESB / APIGW 模式必填；直连模式可留空",
        },
        {
            "key": "bk_username",
            "label": "调用用户名 (bk_username / BK_USER)",
            "type": "text",
            "required": False,
            "default": "admin",
            "placeholder": "默认 admin",
        },
        {
            "key": "bk_supplier_account",
            "label": "开发商账号 (bk_supplier_account)",
            "type": "text",
            "required": False,
            "default": "0",
            "placeholder": "默认 0（直连 CC v3 模式使用）",
        },
        {
            "key": "bk_biz_id",
            "label": "业务 ID (bk_biz_id)",
            "type": "text",
            "required": False,
            "default": "",
            "placeholder": "留空拉取全局主机；填业务 ID 可同步该业务集群/模块拓扑",
        },
    ]

    def _api_mode(self, config: dict[str, Any]) -> str:
        mode = str((config or {}).get("api_mode") or "esb").strip().lower()
        return mode or "esb"

    def _supplier(self, config: dict[str, Any]) -> str:
        return str((config or {}).get("bk_supplier_account") or "0").strip() or "0"

    def _v3_root(self, config: dict[str, Any]) -> str:
        base = str(config["api_base"]).strip().rstrip("/")
        if base.endswith("/api/v3"):
            return base
        return f"{base}/api/v3"

    def _v3_headers(self, config: dict[str, Any]) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "BK_USER": str(config.get("bk_username") or "admin").strip() or "admin",
            "HTTP_BLUEKING_SUPPLIER_ID": self._supplier(config),
        }

    def validate_config(self, config: dict[str, Any]) -> None:
        super().validate_config(config)
        cfg = config or {}
        mode = self._api_mode(cfg)
        if mode not in ("esb", "direct_v3"):
            raise ValueError(f"不支持的蓝鲸 CMDB 接入协议模式：{mode}（可选 esb / direct_v3）")
        if mode == "esb":
            if not str(cfg.get("bk_app_code") or "").strip():
                raise ValueError("ESB / APIGW 模式缺少必填配置项：应用编码 (bk_app_code)")
            if not str(cfg.get("bk_app_secret") or "").strip():
                raise ValueError("ESB / APIGW 模式缺少必填配置项：应用密钥 (bk_app_secret)")
        biz_id_raw = str(cfg.get("bk_biz_id") or "").strip()
        if biz_id_raw:
            try:
                int(biz_id_raw)
            except ValueError as exc:
                raise ValueError("业务 ID (bk_biz_id) 必须为整数") from exc

    def _auth_body(self, config: dict[str, Any]) -> dict[str, Any]:
        return {
            "bk_app_code": str(config["bk_app_code"]).strip(),
            "bk_app_secret": str(config["bk_app_secret"]).strip(),
            "bk_username": str(config.get("bk_username") or "admin").strip() or "admin",
        }

    @staticmethod
    def _extract_error(data: dict[str, Any]) -> str | None:
        if data.get("result") is False:
            return str(data.get("bk_error_msg") or data.get("message") or data)
        for code_key in ("bk_error_code", "code"):
            if code_key in data and data.get(code_key) not in (0, None, "0"):
                return str(data.get("bk_error_msg") or data.get("message") or data)
        return None

    def _fetch_biz_names(self, config: dict[str, Any]) -> dict[str, str]:
        mode = self._api_mode(config)
        try:
            if mode == "direct_v3":
                url = f"{self._v3_root(config)}/biz/search/{self._supplier(config)}"
                resp = requests.post(
                    url,
                    json={"page": {"start": 0, "limit": 200}},
                    headers=self._v3_headers(config),
                    timeout=10,
                )
            else:
                base = str(config["api_base"]).strip().rstrip("/")
                resp = requests.post(
                    f"{base}/search_business/",
                    json={**self._auth_body(config), "page": {"start": 0, "limit": 200}},
                    timeout=10,
                )
            resp.raise_for_status()
            data = resp.json()
            if self._extract_error(data):
                return {}
            info = (data.get("data") or {}).get("info") or []
            return {
                str(b.get("bk_biz_id")): str(b.get("bk_biz_name") or "").strip()
                for b in info
                if isinstance(b, dict) and b.get("bk_biz_id") is not None
            }
        except Exception:
            return {}

    def test_connection(self, config: dict[str, Any]) -> tuple[bool, str]:
        self.validate_config(config)
        mode = self._api_mode(config)
        try:
            if mode == "direct_v3":
                url = f"{self._v3_root(config)}/biz/search/{self._supplier(config)}"
                resp = requests.post(
                    url,
                    json={"page": {"start": 0, "limit": 5}},
                    headers=self._v3_headers(config),
                    timeout=12,
                )
            else:
                base = str(config["api_base"]).strip().rstrip("/")
                payload = {**self._auth_body(config), "page": {"start": 0, "limit": 5}}
                resp = requests.post(f"{base}/search_business/", json=payload, timeout=12)
            resp.raise_for_status()
            data = resp.json()
            err = self._extract_error(data)
            if err:
                return False, f"蓝鲸 CMDB 返回错误：{err}"
            count = (data.get("data") or {}).get("count", 0)
            mode_label = "CC v3 直连" if mode == "direct_v3" else "ESB/APIGW"
            return True, f"连接成功（{mode_label}），可访问 {count} 个业务空间"
        except Exception as exc:
            return False, f"连接失败：{exc}"

    def pull_assets(self, config: dict[str, Any]) -> CmdbPullResult:
        self.validate_config(config)
        mode = self._api_mode(config)
        base = str(config["api_base"]).strip().rstrip("/")
        biz_id_raw = str(config.get("bk_biz_id") or "").strip()
        biz_names = self._fetch_biz_names(config) if biz_id_raw else {}
        assets: list[CmdbAssetRecord] = []
        warnings: list[str] = []
        limit = 200
        start = 0
        fields = [
            "bk_host_id",
            "bk_host_innerip",
            "bk_host_name",
            "operator",
            "bk_bak_operator",
            "bk_os_name",
            "bk_cloud_id",
        ]

        for _ in range(50):
            if mode == "direct_v3":
                v3_root = self._v3_root(config)
                headers = self._v3_headers(config)
                if biz_id_raw:
                    endpoint = f"{v3_root}/hosts/app/{int(biz_id_raw)}/list_hosts_topo"
                else:
                    endpoint = f"{v3_root}/findmany/hosts/search/noauth"
                payload = {"page": {"start": start, "limit": limit}, "fields": fields}
                resp = requests.post(endpoint, json=payload, headers=headers, timeout=20)
            else:
                auth = self._auth_body(config)
                if biz_id_raw:
                    endpoint = f"{base}/list_biz_hosts_topo/"
                    payload = {
                        **auth,
                        "bk_biz_id": int(biz_id_raw),
                        "page": {"start": start, "limit": limit},
                        "fields": fields,
                    }
                else:
                    endpoint = f"{base}/list_hosts_without_biz/"
                    payload = {
                        **auth,
                        "page": {"start": start, "limit": limit},
                        "fields": fields,
                    }
                resp = requests.post(endpoint, json=payload, timeout=20)

            resp.raise_for_status()
            body = resp.json()
            err = self._extract_error(body)
            if err:
                raise RuntimeError(err)
            info = (body.get("data") or {}).get("info") or []
            if not info:
                break
            for item in info:
                if not isinstance(item, dict):
                    continue
                host = item.get("host") if isinstance(item.get("host"), dict) else item
                topo = item.get("topo") if isinstance(item.get("topo"), list) else []
                set_names = [t.get("bk_set_name") for t in topo if isinstance(t, dict) and t.get("bk_set_name")]
                mod_names: list[str] = []
                for t in topo:
                    for m in (t.get("module") or []) if isinstance(t, dict) else []:
                        if isinstance(m, dict) and m.get("bk_module_name"):
                            mod_names.append(m["bk_module_name"])
                # Also support search/noauth shape: {"biz": [...], "set": [...], "module": [...]}
                if not set_names and isinstance(item.get("set"), list):
                    set_names = [s.get("bk_set_name") for s in item["set"] if isinstance(s, dict) and s.get("bk_set_name")]
                if not mod_names and isinstance(item.get("module"), list):
                    mod_names = [m.get("bk_module_name") for m in item["module"] if isinstance(m, dict) and m.get("bk_module_name")]
                biz_name = biz_names.get(biz_id_raw, "")
                if not biz_name and isinstance(item.get("biz"), list):
                    biz_name = ",".join(
                        dict.fromkeys(
                            str(b.get("bk_biz_name")).strip()
                            for b in item["biz"]
                            if isinstance(b, dict) and b.get("bk_biz_name")
                        )
                    )
                cloud_raw = host.get("bk_cloud_id")
                cloud_name = str(host.get("bk_cloud_name") or "").strip()
                if not cloud_name and isinstance(cloud_raw, list) and cloud_raw:
                    first_cloud = cloud_raw[0]
                    if isinstance(first_cloud, dict):
                        cloud_name = str(first_cloud.get("bk_inst_name") or first_cloud.get("id") or "").strip()
                elif not cloud_name and cloud_raw is not None:
                    cloud_name = str(cloud_raw)

                ip = str(host.get("bk_host_innerip") or "").split(",")[0].strip()
                hostname = str(host.get("bk_host_name") or "").strip()
                ext_id = str(host.get("bk_host_id") or ip or hostname)
                attrs = {
                    **host,
                    "bk_biz_id": biz_id_raw,
                    "bk_biz_name": biz_name,
                    "bk_set_name": ",".join(dict.fromkeys(set_names)),
                    "bk_module_name": ",".join(dict.fromkeys(mod_names)),
                    "bk_cloud_name": cloud_name,
                }
                keys = [k for k in dict.fromkeys([ip, hostname, ext_id]) if k]
                assets.append(
                    CmdbAssetRecord(
                        external_id=ext_id[:128],
                        asset_type="host",
                        name=(hostname or ip or ext_id)[:128],
                        primary_ip=ip[:64],
                        hostname=hostname[:128],
                        lookup_keys=keys,
                        attributes=attrs,
                    )
                )
            if len(info) < limit:
                break
            start += limit

        return CmdbPullResult(assets=assets, warnings=warnings)
