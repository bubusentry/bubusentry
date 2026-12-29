export default {
	bubu: {
		hub: {
			pageTitle: 'Integration Hub · Ecosystem & Plugins',
			pageDesc:
				'Manage all external connectors and plugin ecosystems in this workspace (Inbound Alerts, Heartbeats, IM Notifications, CMDB Sync, Outbound/OpenAPI, AI & MCP), cleanly decoupled from governance rules.',
			registeredPlugins: 'Registered Plugins',
			activeInstances: 'Active Instances',
			refreshBtn: 'Refresh',

			catAll: 'All (7)',
			catInbound: 'Inbound',
			catHeartbeat: 'Heartbeats',
			catNotify: 'Notifications',
			catSync: 'CMDB Sync',
			catOutbound: 'Outbound & API',
			catAi: 'AI & MCP',
			catIdentity: 'Directory',

			scopeWorkspace: 'Workspace',
			scopeGlobalSystem: 'Global · System',
			identityAdminOnlyWarn: 'Enterprise Directory & SSO is accessible to system administrators only',

			integrationsTitle: 'Inbound Alert Sources',
			integrationsDesc:
				'Ingest multi-source monitoring alerts and webhooks via pluggable adapters with schema-driven auth, field mapping, and online Dry-Run.',
			integrationsPrimary: '{count} configured sources',
			integrationsSecondary: '{count} adapters',
			integrationsAction: 'Manage Inbound Sources',

			heartbeatsTitle: 'Heartbeat Monitors',
			heartbeatsDesc:
				"Dead-man's-switch monitoring for Prometheus Watchdog, Zabbix, and cron jobs; missed pings synthesize alerts automatically.",
			heartbeatsPrimary: '{count} monitors',
			heartbeatsFiring: '{count} firing',
			heartbeatsHealthy: 'All healthy / pending',
			tagCronLiveness: 'Cron Liveness',
			heartbeatsAction: 'Manage Heartbeats',

			notificationsTitle: 'Notification Channels & Templates',
			notificationsDesc:
				'Configure WeCom, Feishu, DingTalk (including long-connection interactive cards), Email, SMS, Voice, and Webhook channels with Jinja2 templates.',
			notificationsPrimary: '{count} channels',
			notificationsSecondary: '{count} channel plugins',
			notificationsAction: 'Manage Channels',

			cmdbTitle: 'CMDB Asset Sync',
			cmdbDesc:
				'Periodically sync BlueKing CMDB, NetBox, VeOps, or HTTP CMDB assets into local cache for low-latency alert enrichment and read-only AI queries.',
			cmdbPrimary: '{count} CMDB sources',
			cmdbSecondary: '{count} cached assets',
			cmdbAction: 'Manage CMDB Sync',
			cmdbSecondaryLink: 'Enrichments',

			outboundTitle: 'Outbound Integrations & OpenAPI',
			outboundDesc:
				'Trigger Jira, GitLab CI, Jenkins, or custom webhooks from incidents, and manage scoped Workspace API Keys (AK) and MCP Server access.',
			outboundPrimary: '{count} connectors',
			outboundSecondary: '{count} API keys',
			outboundAction: 'Manage Outbound & API',

			aiTitle: 'AI Models & MCP Tools',
			aiDesc:
				'Connect DeepSeek, OpenAI, Anthropic, Ollama, Dify, or custom Agents and mount read-only MCP Servers / HTTP query tools.',
			aiPrimary: '{count} model providers',
			aiSecondary: '{count} read-only tools',
			aiAction: 'Manage Models & Tools',
			aiSecondaryLink: 'AI Policies',

			identityTitle: 'Enterprise Directory & SSO',
			identityDesc:
				'Sync org trees, members, and IM UserIDs from WeCom, Feishu, DingTalk, LDAP/AD, or HR directories with QR SSO and IM code login.',
			identityPrimary: '{count} directories',
			identityAdminOnlyMetric: 'System Admin Only',
			identitySecondary: '{count} directory plugins',
			identityAction: 'Manage Directory & SSO',
			identityTagWecom: 'WeCom',
			identityTagFeishu: 'Feishu',
			identityTagDingtalk: 'DingTalk',
			identityTagHttp: 'Generic HTTP',

			extensionNoticeTitle: 'Plugin Extension & Credential Security: ',
			extensionNoticeBody:
				'Plugins are discovered on startup via Python {entryPoints} and local extension folders ({pluginDir}). Mount identical plugins on Web API and Celery Worker and restart both after updates; credentials are encrypted with Fernet and masked in responses.',
		},
	},
};
