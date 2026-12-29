# BubuSentry AI 模型 / Agent 离线插件投放目录

除内置的 4 大提供方插件（`openai_compatible`、`anthropic`、`dify_workflow`、`custom_http_agent`）及 Python 包 `entry_points(group="bubusentry.ai_plugins")` 外，现场实施工程师可直接将自定义 `.py` 插件文件投放到本目录（或通过环境变量 `BUBUSENTRY_AI_PLUGINS_DIR` 指定自定义路径），重启后端后即自动挂载并出现在控制台「开放集成 → 智能关联与 AI 研判」插件市场卡片中。

## 插件编写示例

```python
from apps.aiops.plugins.base import AiInvokeResult, BaseAiProviderPlugin

class CorpAgentPlugin(BaseAiProviderPlugin):
    plugin_type = "corp_internal_agent"
    display_name = "企业自研 AIOps 平台"
    description = "对接企业内部自研告警研判 Agent 服务"
    category = "agent"
    accent_color = "#0EA5E9"
    sensitive_keys = ("api_key",)
    config_schema = [
        {"key": "endpoint_url", "label": "接口地址", "type": "text", "required": True},
        {"key": "api_key", "label": "访问密钥", "type": "password", "required": True},
    ]

    def invoke(self, config, *, system_prompt, user_prompt, context, scenario="alert_triage",
               timeout_seconds=45, temperature=0.2, max_tokens=1800) -> AiInvokeResult:
        # 调用内部接口并返回 AiInvokeResult
        return AiInvokeResult(content="...", model="corp-agent-v1", latency_ms=120)
```
