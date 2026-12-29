# BubuSentry CMDB Sync Plugins (`bubusentry.cmdb_plugins`)

Drop custom CMDB connector Python files here (or set `BUBUSENTRY_CMDB_PLUGINS_DIR`, or publish a wheel with `[project.entry-points."bubusentry.cmdb_plugins"]`).

## Quick Example

```python
from apps.enrichments.cmdb_plugins.base import BaseCmdbPlugin, CmdbAssetRecord, CmdbPullResult

class CustomCmdbPlugin(BaseCmdbPlugin):
    plugin_type = "my_custom_cmdb"
    display_name = "自研 CMDB"
    description = "从企业内部 CMDB 拉取主机/应用资产并同步至本地缓存表"
    sensitive_keys = ("api_token",)
    config_schema = [
        {"key": "api_url", "label": "接口地址", "type": "text", "required": True},
        {"key": "api_token", "label": "访问令牌", "type": "password", "required": True},
    ]
    default_field_mappings = {"cmdb_app": "app_name", "cmdb_owner": "owner"}

    def test_connection(self, config):
        return True, "连接成功"

    def pull_assets(self, config):
        return CmdbPullResult(assets=[
            CmdbAssetRecord(
                external_id="srv-01",
                name="pay-node-01",
                primary_ip="10.0.1.10",
                hostname="pay-node-01",
                lookup_keys=["10.0.1.10", "pay-node-01"],
                attributes={"app_name": "payment-api", "owner": "sre-team"},
            )
        ])
```
