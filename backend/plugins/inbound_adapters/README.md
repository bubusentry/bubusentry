# BubuSentry 入站告警适配器插件开发与挂载说明

现场实施 / 私有化交付时，无需修改 BubuSentry 核心业务模块、映射引擎、前端页面或公共测试，即可通过以下**任意一种方式**扩展新的告警接入源（如华为云 CES、Grafana Alerting、Nightingale、Datadog、自研监控系统等）：

> **重要生效条件（Web 与 Worker 一致性）**
> - 当前插件机制为**进程启动时加载，不提供跨进程热更新**。新增、修改或移除插件后，必须**同步重启 Web API（`backend`）与 Celery Worker（`celery-worker`）**方可生效。
> - Web API 负责入站鉴权（`verify_signature` / `verify_custom_auth`）与在线试跑（`/dry-run/`），Celery Worker 负责异步拆包（`split_events`）与规则映射；因此 **Web 与 Worker 必须挂载同一份 `BUBUSENTRY_ADAPTER_PLUGINS_DIR` 目录或安装相同版本的 Python 插件包**，否则会出现入站成功但异步消费找不到适配器的情况。

---

## 方式一：本地 Drop-in 目录（单文件或目录包）

将插件放入本目录（或环境变量 `BUBUSENTRY_ADAPTER_PLUGINS_DIR` 指定的宿主机挂载目录），支持两种组织形态：

1. **单文件模块**：例如 `huawei_ces.py`。
2. **多文件目录包**：例如 `huawei_ces/__init__.py` + `huawei_ces/impl.py` + `huawei_ces/helpers.py`，支持包内相对导入（`from .impl import HuaweiCESAdapter`）。

两种形态均支持：
- **自动发现**：在模块或包 `__init__.py` 中导出 `BaseAlertAdapter` 子类（含从同包相对子模块重导出的子类）；
- **显式注册**：在模块或包 `__init__.py` 中定义 `def register(registry): registry.register(MyAdapter())`。

单个插件加载失败会被隔离记录告警日志，不会影响其他内置或扩展插件启动。

### 示例 A：基础单文件插件（复用平台通用鉴权）

```python
from typing import Any
from apps.integrations.adapters.base import BaseAlertAdapter


class HuaweiCESAdapter(BaseAlertAdapter):
    adapter_type = "huawei_ces"
    display_name = "华为云云监控 (CES)"
    description = "适配华为云 SMN Webhook 告警推送，自动提取指标维度与恢复状态。"
    category = "公有云监控"
    icon_key = "cloud"          # 可选通用语义图标：radar / server / cloud / cloud_alt / shield / webhook / cpu
    accent_color = "#CF0A2C"
    version = "1.0.0"
    capabilities = ("webhook_ingest", "dry_run", "batch_split")

    def split_events(self, payload: Any, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [x for x in payload if isinstance(x, dict)]
        return [payload] if isinstance(payload, dict) else []

    def default_mapping(self) -> dict[str, Any]:
        return {
            "fields": {
                "title": "alarm_name || subject",
                "description": "message",
                "host": "resource_id",
                "severity": "alarm_level",
                "status": "alarm_status",
            },
            "severity_map": {"1": "P0", "2": "P1", "3": "P2", "4": "P3"},
            "status_map": {"alarm": "firing", "ok": "resolved"},
        }

    def sample_payload(self) -> dict[str, Any]:
        return {
            "alarm_name": "ECS CPU 使用率超阈值",
            "alarm_level": "2",
            "alarm_status": "alarm",
            "resource_id": "ecs-prod-01",
            "message": "CPU 使用率达到 92.4%",
        }
```

### 示例 B：声明自定义鉴权方式与多字段加密凭证

插件可通过 `supported_auth_modes()` 与 `config_schema()` 向 API 和前端声明专有鉴权模式与配置字段；标记 `sensitive=True` 或 `field_type="password"` 的字段将由平台自动 Fernet 加密落库、接口脱敏展示，并在同一适配器、同一鉴权模式下的常规编辑留空/传入脱敏值时自动保留原密文。

> **凭证作用域与轮换说明**
> - **插件扩展配置（`auth_config`）**：严格按 `(adapter_type, auth_mode)` 作用域隔离，切换适配器或存在同名覆盖的鉴权模式时不会继承旧值，目标模式若缺必填字段将返回 `400` 且保留原记录不变。
> - **接入源顶层共享密钥（`Secret Token`）**：归属于接入源路由端点本身（供平台通用的 `token_header` / `token_query` / `hmac_sha256` 鉴权复用），切换同为通用鉴权的内置适配器时默认保留不强制轮换；如需更换密钥，可在列表「凭证/密钥」中显式轮换。
> - **自动参与公共契约测试**：声明专有鉴权模式的插件应同时实现 `build_contract_ingest_request()`（必要时可覆写 `sample_auth_config()`），即可零修改自动纳入全仓公共契约测试。

```python
import hashlib
import hmac
from apps.integrations.adapters.base import BaseAlertAdapter, builtin_auth_mode_spec


class CustomSignedAdapter(BaseAlertAdapter):
    adapter_type = "custom_signed"
    display_name = "自定义签名监控"
    icon_key = "shield"
    capabilities = ("webhook_ingest", "dry_run", "custom_auth")
    default_auth_mode = "vendor_hmac"

    def supported_auth_modes(self):
        return [
            {
                "key": "vendor_hmac",
                "label": "厂商 HMAC 签名 (X-Vendor-Sig)",
                "description": "使用 App ID 与 Signing Key 校验请求体签名。",
                "requires_secret": False,
                "builtin": False,
                "config_fields": [
                    {"key": "app_id", "label": "App ID", "field_type": "text", "required": True},
                    {"key": "signing_key", "label": "Signing Key", "field_type": "password", "required": True, "sensitive": True},
                ],
            },
            builtin_auth_mode_spec("token_header"),  # 可按需复用平台通用鉴权
        ]

    def sensitive_header_names(self):
        return {"x-vendor-sig"}

    def verify_custom_auth(self, request, integration, raw_secret, auth_config):
        if integration.auth_mode != "vendor_hmac":
            return False
        app_id = auth_config.get("app_id", "")
        signing_key = auth_config.get("signing_key", "")
        if request.headers.get("X-Vendor-App") != app_id or not signing_key:
            return False
        expected = hmac.new(signing_key.encode(), request.body or b"", hashlib.sha256).hexdigest()
        return hmac.compare_digest(request.headers.get("X-Vendor-Sig", ""), expected)

    def build_contract_ingest_request(
        self,
        *,
        auth_mode: str,
        payload,
        body_bytes: bytes,
        raw_secret: str,
        auth_config: dict,
        valid: bool,
    ):
        if auth_mode == "vendor_hmac":
            app_id = str(auth_config.get("app_id") or "")
            signing_key = str(auth_config.get("signing_key") or "")
            sig = (
                hmac.new(signing_key.encode(), body_bytes, hashlib.sha256).hexdigest()
                if valid
                else "invalid-vendor-sig"
            )
            return {"headers": {"X-Vendor-App": app_id, "X-Vendor-Sig": sig}}
        return super().build_contract_ingest_request(
            auth_mode=auth_mode,
            payload=payload,
            body_bytes=body_bytes,
            raw_secret=raw_secret,
            auth_config=auth_config,
            valid=valid,
        )

    def split_events(self, payload, headers=None):
        return [payload] if isinstance(payload, dict) else []

    def default_mapping(self):
        return {"fields": {"title": "title", "severity": "severity", "status": "status"}}

    def sample_payload(self):
        return {"title": "Custom Signed Alert", "severity": "P1", "status": "firing"}
```

---

## 方式二：安装独立 Python Wheel 包（`entry_points`）

在插件包的 `pyproject.toml` 中声明：

```toml
[project.entry-points."bubusentry.inbound_adapters"]
huawei_ces = "bubusentry_adapter_huawei_ces:HuaweiCESAdapter"
```

在 **Web API 与 Celery Worker 相同的运行环境/镜像** 中执行 `pip install bubusentry_adapter_huawei_ces-1.0.0-py3-none-any.whl`，并同步重启 Web API 与 Celery Worker 后即自动加载并展示为「扩展包」。
