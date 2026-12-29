"""NetBox DCIM/IPAM connector plugin (devices + virtual machines)."""
from __future__ import annotations

from typing import Any

import requests

from .base import BaseCmdbPlugin, CmdbAssetRecord, CmdbPullResult


def _strip_cidr(ip_val: Any) -> str:
    if isinstance(ip_val, dict):
        ip_val = ip_val.get("address") or ""
    s = str(ip_val or "").strip()
    return s.split("/")[0].strip()


class NetBoxCmdbPlugin(BaseCmdbPlugin):
    plugin_type = "netbox"
    display_name = "NetBox DCIM / IPAM"
    description = "通过 NetBox REST API 拉取物理设备（Devices）与虚拟机（Virtual Machines）的站点、机柜、角色与租户属性。"
    accent_color = "#10B981"
    version = "1.0.0"
    sensitive_keys = ("api_token",)
    default_field_mappings = {
        "cmdb_site": "site.name",
        "cmdb_rack": "rack.name",
        "cmdb_role": "role.name",
        "cmdb_tenant": "tenant.name",
        "cmdb_cluster": "cluster.name",
        "cmdb_status": "status.value",
    }
    config_schema = [
        {
            "key": "api_base",
            "label": "NetBox 服务地址",
            "type": "text",
            "required": True,
            "placeholder": "https://netbox.corp.local",
        },
        {
            "key": "api_token",
            "label": "NetBox API Token",
            "type": "password",
            "required": True,
            "placeholder": "NetBox 只读 API Token",
        },
        {
            "key": "sync_scope",
            "label": "同步资源范围",
            "type": "select",
            "required": False,
            "default": "both",
            "options": [
                {"label": "物理设备 + 虚拟机（推荐）", "value": "both"},
                {"label": "仅物理设备 (dcim/devices)", "value": "devices"},
                {"label": "仅虚拟机 (virtualization/virtual-machines)", "value": "vms"},
            ],
        },
        {
            "key": "site_slug",
            "label": "按站点过滤 (site slug)",
            "type": "text",
            "required": False,
            "default": "",
            "placeholder": "可选，留空同步全部站点",
        },
    ]

    def _headers(self, config: dict[str, Any]) -> dict[str, str]:
        return {
            "Authorization": f"Token {str(config['api_token']).strip()}",
            "Accept": "application/json",
        }

    def test_connection(self, config: dict[str, Any]) -> tuple[bool, str]:
        self.validate_config(config)
        base = str(config["api_base"]).strip().rstrip("/")
        try:
            resp = requests.get(f"{base}/api/dcim/devices/?limit=1", headers=self._headers(config), timeout=12)
            resp.raise_for_status()
            data = resp.json()
            return True, f"连接成功，NetBox 共发现 {data.get('count', 0)} 台物理设备"
        except Exception as exc:
            return False, f"连接失败：{exc}"

    def _pull_endpoint(
        self, base: str, path: str, asset_type: str, headers: dict[str, str], site_slug: str
    ) -> list[CmdbAssetRecord]:
        url: str | None = f"{base}{path}?limit=200"
        if site_slug:
            url += f"&site={site_slug}"
        records: list[CmdbAssetRecord] = []
        for _ in range(50):
            if not url:
                break
            resp = requests.get(url, headers=headers, timeout=20)
            resp.raise_for_status()
            body = resp.json()
            for item in body.get("results") or []:
                if not isinstance(item, dict):
                    continue
                ext_id = f"{asset_type}:{item.get('id')}"
                name = str(item.get("name") or ext_id).strip()
                ip = _strip_cidr(item.get("primary_ip4") or item.get("primary_ip") or item.get("primary_ip6"))
                keys = [k for k in dict.fromkeys([ip, name, ext_id]) if k]
                records.append(
                    CmdbAssetRecord(
                        external_id=ext_id[:128],
                        asset_type=asset_type,
                        name=name[:128],
                        primary_ip=ip[:64],
                        hostname=name[:128],
                        lookup_keys=keys,
                        attributes=item,
                    )
                )
            url = body.get("next")
        return records

    def pull_assets(self, config: dict[str, Any]) -> CmdbPullResult:
        self.validate_config(config)
        base = str(config["api_base"]).strip().rstrip("/")
        headers = self._headers(config)
        scope = str(config.get("sync_scope") or "both").strip()
        site_slug = str(config.get("site_slug") or "").strip()

        assets: list[CmdbAssetRecord] = []
        if scope in ("both", "devices"):
            assets.extend(self._pull_endpoint(base, "/api/dcim/devices/", "device", headers, site_slug))
        if scope in ("both", "vms"):
            assets.extend(
                self._pull_endpoint(base, "/api/virtualization/virtual-machines/", "vm", headers, site_slug)
            )
        return CmdbPullResult(assets=assets)
