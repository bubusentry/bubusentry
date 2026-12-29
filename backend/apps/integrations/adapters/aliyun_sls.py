"""Aliyun Simple Log Service (SLS) Alert Webhook Adapter."""
from typing import Any

from ._aliyun_common import base_aliyun_mapping, enrich_sls_alert, is_cms2_payload, split_cms2_events
from .base import BaseAlertAdapter


class AliyunSLSAdapter(BaseAlertAdapter):
    adapter_type = "aliyun_sls"
    display_name = "阿里云日志服务 (SLS)"
    description = (
        "适配阿里云 SLS 日志告警自定义 Webhook（支持内置中文模板 sls.builtin.cn 及原始 sls_alert JSON，"
        "自动映射 2/4/6/8/10 严重度并防重复评估去重，推荐 Token Header 鉴权）。"
    )
    category = "云厂商监控"
    icon_key = "cloud"
    accent_color = "#F97316"
    capabilities = ("webhook_ingest", "dry_run", "batch_split")

    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            items = [item for item in payload if isinstance(item, dict)]
        elif isinstance(payload, dict):
            if is_cms2_payload(payload) and payload.get("alert_type") != "sls_alert":
                return split_cms2_events(payload, mode_tag="sls_template")
            items = [payload]
        else:
            return []

        return [enrich_sls_alert(item) for item in items]

    def default_mapping(self) -> dict[str, Any]:
        return base_aliyun_mapping(source_label="aliyun_sls")

    def sample_payload(self) -> dict[str, Any]:
        return {
            "阿里云账号": "1637730056424026",
            "告警规则名称": "支付服务 ERROR 日志突增",
            "告警严重度": 8,
            "告警标题": "SLS 支付服务 ERROR 日志告警 (payment-api)",
            "告警内容": "实例 172.24.21.183:8080 最近 2 分钟发现 3 条 ERROR 日志",
            "告警首次触发时间": "2026-12-02 23:22:13",
            "此次评估的触发时间": "2026-12-02 23:26:13",
            "触发告警的实例ID": "1c7aed3b50eb78b9-661a843601728-41e3cbe",
            "告警规则所在Project": "prod-payment-logs-cn-beijing",
            "告警状态": "firing",
        }
