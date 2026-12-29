export default {
	bubu: {
		hub: {
			pageTitle: '集成中心 · 外部生态与插件总览',
			pageDesc:
				'统一管理当前协作空间的全部外部系统连接器与探测生态（告警接入、心跳探测、通知 IM、CMDB 资产、出站集成与 OpenAPI、AI 模型与 MCP 工具），与业务治理规则解耦。',
			registeredPlugins: '已注册插件',
			activeInstances: '已配置连接实例',
			refreshBtn: '刷新状态',

			catAll: '全部生态 (7)',
			catInbound: '事件接入',
			catHeartbeat: '心跳探测',
			catNotify: '协同通知',
			catSync: '资产同步',
			catOutbound: '出站与 API',
			catAi: 'AI 与 MCP',
			catIdentity: '全局身份',

			scopeWorkspace: '空间级',
			scopeGlobalSystem: '全局级 · 系统管理',
			identityAdminOnlyWarn: '「企业组织与身份源」仅系统管理员可访问',

			integrationsTitle: '告警接入源',
			integrationsDesc:
				'按已加载适配器插件目录统一接入多源监控与自定义 Webhook 告警，支持元数据驱动的鉴权配置、字段映射与在线 Dry-Run 试跑调试。',
			integrationsPrimary: '{count} 个已配实例',
			integrationsSecondary: '{count} 个内置/扩展适配器',
			integrationsAction: '管理告警接入源',

			heartbeatsTitle: '心跳监控',
			heartbeatsDesc:
				'反向监测 Prometheus Watchdog、Zabbix 与定时备份任务存活状态，超时未收到 Ping 自动合成告警并走降噪派单闭环。',
			heartbeatsPrimary: '{count} 个心跳监测',
			heartbeatsFiring: '{count} 个失联告警中',
			heartbeatsHealthy: '全部运行正常 / 待上报',
			tagCronLiveness: '定时任务存活',
			heartbeatsAction: '管理心跳监控',

			notificationsTitle: '通知通道与模板',
			notificationsDesc:
				'配置企业微信（含长连接智能机器人与双向交互卡片）、飞书、钉钉、邮件与 Webhook 渠道及 Jinja2 模板。',
			notificationsPrimary: '{count} 个通知渠道',
			notificationsSecondary: '{count} 个渠道插件',
			notificationsAction: '管理通知通道',

			cmdbTitle: 'CMDB 资产同步',
			cmdbDesc:
				'通过插件定时同步蓝鲸 CMDB、NetBox、维易 CMDB 或自定义 HTTP CMDB 资产至本地缓存，低延迟富化告警并支持 AI 只读查询。',
			cmdbPrimary: '{count} 个资产数据源',
			cmdbSecondary: '{count} 条本地同步资产',
			cmdbAction: '管理 CMDB 同步',
			cmdbSecondaryLink: '富化规则',

			outboundTitle: '出站集成与 OpenAPI',
			outboundDesc:
				'将告警与故障事件自动联动至 Jira、GitLab CI、Jenkins 或自定义 Webhook，统一管理出站审计、空间级 OpenAPI 密钥 (AK) 与 MCP Server 接入。',
			outboundPrimary: '{count} 个出站连接器',
			outboundSecondary: '{count} 个 OpenAPI 密钥',
			outboundAction: '管理出站与 OpenAPI',

			aiTitle: 'AI 模型与 MCP 工具',
			aiDesc:
				'接入 DeepSeek、OpenAI、Anthropic、本地 Ollama、Dify 或企业 Agent，并挂载只读 MCP Server / HTTP 查询工具。',
			aiPrimary: '{count} 个模型提供方',
			aiSecondary: '{count} 个外部只读工具',
			aiAction: '管理模型与工具',
			aiSecondaryLink: '研判策略',

			identityTitle: '企业组织与身份源',
			identityDesc:
				'同步企业微信、飞书、钉钉、LDAP/AD 或 HR 目录组织架构，自动回填员工 IM UserID 并支持扫码 SSO 与 IM 验证码登录。',
			identityPrimary: '{count} 个身份源',
			identityAdminOnlyMetric: '仅系统管理员可见',
			identitySecondary: '{count} 个身份源插件',
			identityAction: '前往组织与身份源',
			identityTagWecom: '企业微信',
			identityTagFeishu: '飞书',
			identityTagDingtalk: '钉钉',
			identityTagHttp: '通用 HTTP',

			extensionNoticeTitle: '插件扩展与凭证安全：',
			extensionNoticeBody:
				'插件体系支持 Python {entryPoints} 与本地扩展目录（{pluginDir}）启动时自动发现（Web API 与 Celery Worker 需挂载同一份插件并在变更后同步重启生效）；配置凭证统一采用 Fernet 加密脱敏存储。',
		},
	},
};
