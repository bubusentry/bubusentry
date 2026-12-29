"""Generic HTTP/REST CMDB connector with pagination & JMESPath field extraction."""
from __future__ import annotations

from typing import Any

import jmespath
import requests

from .base import BaseCmdbPlugin, CmdbAssetRecord, CmdbPullResult


def _as_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (list, tuple)):
        return ",".join(str(x).strip() for x in val if x is not None and str(x).strip())
    return str(val).strip()


def _extract(item: dict[str, Any], expr: str) -> Any:
    expr = (expr or "").strip()
    if not expr:
        return None
    if expr in item:
        return item.get(expr)
    try:
        return jmespath.search(expr, item)
    except Exception:
        return None


class GenericHttpCmdbPlugin(BaseCmdbPlugin):
    plugin_type = "generic_http_cmdb"
    display_name = "通用 HTTP / REST CMDB"
    description = "通过任意 JSON REST 接口拉取主机、容器或应用资产，支持分页、Token 鉴权与 JMESPath 字段映射。"
    accent_color = "#0EA5E9"
    version = "1.0.0"
    sensitive_keys = ("authorization", "api_token")
    default_field_mappings = {
        "cmdb_app": "app",
        "cmdb_biz": "biz",
        "cmdb_owner": "owner",
        "cmdb_rack": "rack",
        "cmdb_cluster": "cluster",
        "cmdb_env": "env",
    }
    config_schema = [
        {
            "key": "assets_url",
            "label": "资产列表接口 URL",
            "type": "text",
            "required": True,
            "placeholder": "https://cmdb.corp.local/api/v1/assets",
        },
        {
            "key": "method",
            "label": "请求方式",
            "type": "select",
            "required": False,
            "default": "GET",
            "options": [
                {"label": "GET", "value": "GET"},
                {"label": "POST", "value": "POST"},
            ],
        },
        {
            "key": "authorization",
            "label": "Authorization 请求头",
            "type": "password",
            "required": False,
            "placeholder": "可选，如 Bearer xxx 或 Token xxx",
        },
        {
            "key": "items_path",
            "label": "资产数组 JSON 路径",
            "type": "text",
            "required": False,
            "default": "data",
            "placeholder": "如 data / results / data.items（根数组留空）",
        },
        {
            "key": "id_field",
            "label": "唯一标识字段",
            "type": "text",
            "required": False,
            "default": "id",
            "placeholder": "如 id / asset_id / uuid",
        },
        {
            "key": "name_field",
            "label": "资产名称字段",
            "type": "text",
            "required": False,
            "default": "hostname",
            "placeholder": "如 hostname / name",
        },
        {
            "key": "ip_field",
            "label": "主 IP 字段",
            "type": "text",
            "required": False,
            "default": "ip",
            "placeholder": "如 ip / private_ip / primary_ip",
        },
        {
            "key": "hostname_field",
            "label": "主机名字段",
            "type": "text",
            "required": False,
            "default": "hostname",
            "placeholder": "如 hostname / fqdn",
        },
        {
            "key": "page_param",
            "label": "分页页码参数名",
            "type": "text",
            "required": False,
            "default": "",
            "placeholder": "留空不分页；如 page（配合每页条数自动翻页）",
        },
        {
            "key": "page_size_param",
            "label": "每页条数参数名",
            "type": "text",
            "required": False,
            "default": "page_size",
            "placeholder": "默认 page_size",
        },
        {
            "key": "page_size",
            "label": "每页条数",
            "type": "text",
            "required": False,
            "default": "200",
            "placeholder": "默认 200",
        },
    ]

    def _headers(self, config: dict[str, Any]) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        auth = str(config.get("authorization") or "").strip()
        if auth:
            headers["Authorization"] = auth
        extra = config.get("extra_headers")
        if isinstance(extra, dict):
            for k, v in extra.items():
                if str(k).strip():
                    headers[str(k).strip()] = str(v)
        return headers

    def _extract_list(self, body: Any, items_path: str) -> list[dict[str, Any]]:
        if not items_path:
            raw = body
        else:
            raw = jmespath.search(items_path, body) if isinstance(body, (dict, list)) else None
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict)]
        return []

    def test_connection(self, config: dict[str, Any]) -> tuple[bool, str]:
        self.validate_config(config)
        url = str(config["assets_url"]).strip()
        method = str(config.get("method") or "GET").upper()
        items_path = str(config.get("items_path") or "").strip()
        try:
            resp = requests.request(method, url, headers=self._headers(config), timeout=12)
            resp.raise_for_status()
            items = self._extract_list(resp.json(), items_path)
            return True, f"连接成功，首包解析到 {len(items)} 条资产记录"
        except Exception as exc:
            return False, f"连接失败：{exc}"

    def pull_assets(self, config: dict[str, Any]) -> CmdbPullResult:
        self.validate_config(config)
        url = str(config["assets_url"]).strip()
        method = str(config.get("method") or "GET").upper()
        items_path = str(config.get("items_path") or "").strip()
        id_field = str(config.get("id_field") or "id").strip()
        name_field = str(config.get("name_field") or "hostname").strip()
        ip_field = str(config.get("ip_field") or "ip").strip()
        hostname_field = str(config.get("hostname_field") or "hostname").strip()
        page_param = str(config.get("page_param") or "").strip()
        page_size_param = str(config.get("page_size_param") or "page_size").strip()
        try:
            page_size = max(1, min(1000, int(config.get("page_size") or 200)))
        except (TypeError, ValueError):
            page_size = 200

        raw_items: list[dict[str, Any]] = []
        warnings: list[str] = []
        headers = self._headers(config)

        if page_param:
            max_pages = 50
            for page in range(1, max_pages + 1):
                params = {page_param: page, page_size_param: page_size}
                if method == "POST":
                    resp = requests.post(url, json=params, headers=headers, timeout=20)
                else:
                    resp = requests.get(url, params=params, headers=headers, timeout=20)
                resp.raise_for_status()
                batch = self._extract_list(resp.json(), items_path)
                if not batch:
                    break
                raw_items.extend(batch)
                if len(batch) < page_size:
                    break
            else:
                warnings.append(f"达到单次最大翻页上限（{max_pages} 页），已截断。")
        else:
            resp = requests.request(method, url, headers=headers, timeout=20)
            resp.raise_for_status()
            raw_items = self._extract_list(resp.json(), items_path)

        assets: list[CmdbAssetRecord] = []
        for idx, row in enumerate(raw_items):
            ext_id = _as_str(_extract(row, id_field)) or _as_str(_extract(row, ip_field)) or _as_str(_extract(row, hostname_field)) or f"row-{idx + 1}"
            hostname = _as_str(_extract(row, hostname_field))
            ip = _as_str(_extract(row, ip_field))
            name = _as_str(_extract(row, name_field)) or hostname or ip or ext_id
            asset_type = _as_str(row.get("asset_type") or row.get("type") or "host") or "host"
            keys = [k for k in dict.fromkeys([ip, hostname, name, ext_id]) if k]
            assets.append(
                CmdbAssetRecord(
                    external_id=ext_id[:128],
                    asset_type=asset_type[:32],
                    name=name[:128],
                    primary_ip=ip[:64],
                    hostname=hostname[:128],
                    lookup_keys=keys,
                    attributes=row,
                )
            )

        return CmdbPullResult(assets=assets, warnings=warnings)
