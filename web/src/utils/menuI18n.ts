import { i18n } from '/@/i18n/index';

export interface BilingualMenuEntry {
	'zh-cn': string;
	en: string;
	aliases?: string[];
}

/**
 * Route-path bilingual menu dictionary.
 * Only translates built-in default menu titles or explicit i18n keys (`message.*`),
 * preserving any custom menu title configured by an administrator.
 */
export const MENU_PATH_I18N: Record<string, BilingualMenuEntry> = {
	'/home': {
		'zh-cn': '工作台',
		en: 'Workbench',
		aliases: ['概览看板', '概览与治理报表', '概览与报表', '首页', '控制台', 'Overview', 'Overview & Reports'],
	},
	'/bubusentry/analytics': {
		'zh-cn': '治理与报表',
		en: 'Analytics & Reports',
		aliases: ['概览看板', '概览与报表', '运营分析', 'Overview & Reports'],
	},
	'/login': { 'zh-cn': '登录', en: 'Sign In', aliases: ['登录页'] },
	'/personal': { 'zh-cn': '个人中心', en: 'Profile', aliases: ['个人信息'] },
	'/versionUpgradeLog': { 'zh-cn': '更新日志', en: 'Changelog' },

	// 1. Alerts & Response
	'/bubusentry/ops': { 'zh-cn': '告警与响应', en: 'Alerts & Response', aliases: ['故障与响应'] },
	'/bubusentry/alerts': { 'zh-cn': '实时告警台', en: 'Live Alerts', aliases: ['实时告警'] },
	'/bubusentry/incidents': { 'zh-cn': '故障响应中心', en: 'Incidents', aliases: ['故障事件台', '故障事件'] },
	'/bubusentry/changes': { 'zh-cn': '变更事件', en: 'Changes' },
	'/bubusentry/topology': { 'zh-cn': '服务拓扑', en: 'Topology', aliases: ['业务依赖拓扑', '依赖拓扑'] },
	'/bubusentry/postmortems': { 'zh-cn': '故障复盘', en: 'Postmortems', aliases: ['故障复盘与改进项'] },
	'/bubusentry/status-pages': { 'zh-cn': '对外状态页', en: 'Status Pages', aliases: ['状态页管理'] },
	'/bubusentry/oncall': { 'zh-cn': 'On-Call 值班', en: 'On-Call', aliases: ['值班排班与升级', '值班与升级', '值班中心'] },

	// 2. Governance & Policies
	'/bubusentry/governance': { 'zh-cn': '策略与治理', en: 'Governance', aliases: ['告警治理'] },
	'/bubusentry/enrichments': { 'zh-cn': '标签与富化', en: 'Enrichments', aliases: ['标签与富化规则'] },
	'/bubusentry/silences': { 'zh-cn': '静默与维护', en: 'Silences', aliases: ['静默与维护窗口'] },
	'/bubusentry/inhibits': { 'zh-cn': '根因抑制', en: 'Inhibitions', aliases: ['抑制与丢弃规则', '抑制与丢弃'] },
	'/bubusentry/routing': { 'zh-cn': '路由规则', en: 'Routing Rules', aliases: ['聚合与路由规则', '聚合与分派路由'] },
	'/bubusentry/workflows': { 'zh-cn': '响应自动化', en: 'Automation', aliases: ['事件编排工作流'] },

	// 3. AI Diagnosis
	'/bubusentry/aiops': { 'zh-cn': 'AI 智能研判', en: 'AI Diagnosis', aliases: ['自动化与 AI'] },
	'/bubusentry/runbooks': { 'zh-cn': '排查手册 (Runbook)', en: 'Runbooks', aliases: ['排查手册'] },
	'/bubusentry/aiops/runs': { 'zh-cn': 'AI 研判与评测', en: 'AI Runs & Evals', aliases: ['研判记录与采纳库'] },
	'/bubusentry/aiops/config': { 'zh-cn': '研判策略', en: 'AI Policies', aliases: ['研判与脱敏策略', 'AI 策略与脱敏'] },

	// 4. Integration Hub
	'/bubusentry/hub': { 'zh-cn': '集成中心', en: 'Integration Hub' },
	'/bubusentry/hub/overview': { 'zh-cn': '集成总览', en: 'Hub Overview' },
	'/bubusentry/integrations': { 'zh-cn': '告警接入源', en: 'Inbound Sources' },
	'/bubusentry/heartbeats': { 'zh-cn': '心跳监控', en: 'Heartbeats' },
	'/bubusentry/notifications': { 'zh-cn': '通知渠道', en: 'Notifications', aliases: ['通知通道与模板'] },
	'/bubusentry/cmdb': { 'zh-cn': 'CMDB 资产同步', en: 'CMDB Sync' },
	'/bubusentry/openplatform': { 'zh-cn': '开放集成与 MCP', en: 'Open Platform & MCP', aliases: ['出站集成与 OpenAPI'] },
	'/bubusentry/aiops/providers': { 'zh-cn': '模型与 MCP 工具', en: 'Models & MCP', aliases: ['AI 模型与 MCP 工具'] },
	'/bubusentry/workspaces': { 'zh-cn': '协作空间', en: 'Workspaces', aliases: ['协作空间与值班团队'] },

	// 5. System Management
	'/system': { 'zh-cn': '系统管理', en: 'System' },
	'/user': { 'zh-cn': '用户管理', en: 'Users' },
	'/dept': { 'zh-cn': '部门管理', en: 'Departments' },
	'/role': { 'zh-cn': '角色管理', en: 'Roles' },
	'/system/identity': { 'zh-cn': '组织与身份同步', en: 'Directory & SSO', aliases: ['企业组织与身份源同步', '组织与身份源'] },
	'/config': { 'zh-cn': '系统配置', en: 'Settings', aliases: ['常规配置'] },
	'/loginLog': { 'zh-cn': '登录日志', en: 'Login Logs' },
	'/operationLog': { 'zh-cn': '操作日志', en: 'Audit Logs' },
	'/menu': { 'zh-cn': '菜单管理', en: 'Menus' },
	'/dictionary': { 'zh-cn': '字典管理', en: 'Dictionaries' },
	'/area': { 'zh-cn': '地区管理', en: 'Regions' },
	'/file': { 'zh-cn': '附件管理', en: 'Attachments' },
	'/apiWhiteList': { 'zh-cn': '接口白名单', en: 'API Allowlist' },
	'/messageCenter': { 'zh-cn': '消息中心', en: 'Messages' },
};

function normalizePath(path?: string): string {
	if (!path) return '';
	const clean = path.split('?')[0].replace(/\/+$/, '');
	return clean || '/';
}

function isBuiltInDefaultTitle(entry: BilingualMenuEntry, title: string): boolean {
	if (!title) return true;
	if (title === entry['zh-cn'] || title === entry.en) return true;
	if (entry.aliases && entry.aliases.includes(title)) return true;
	return false;
}

export function resolveMenuTitle(
	itemOrPath: string | { path?: string; meta?: { title?: string } } | null | undefined,
	fallbackTitle?: string,
	localeOverride?: string
): string {
	const locale = (localeOverride || String((i18n.global.locale as any).value || 'zh-cn')).toLowerCase() === 'en' ? 'en' : 'zh-cn';
	const rawPath = typeof itemOrPath === 'string' ? itemOrPath : itemOrPath?.path;
	const rawTitle = (fallbackTitle ?? (typeof itemOrPath === 'object' ? itemOrPath?.meta?.title : '') ?? '').trim();
	const normalizedPath = normalizePath(rawPath);

	// 1. Explicit i18n message key always translates via vue-i18n
	if (rawTitle.startsWith('message.')) {
		const translated = String((i18n.global as any).t(rawTitle) || '');
		if (translated && translated !== rawTitle) return translated;
	}

	// 2. Built-in route path: ONLY translate when title is empty or matches built-in default/alias.
	//    Custom admin renames (e.g. /user -> "人员目录") are preserved verbatim!
	if (normalizedPath && MENU_PATH_I18N[normalizedPath]) {
		const entry = MENU_PATH_I18N[normalizedPath];
		if (isBuiltInDefaultTitle(entry, rawTitle)) {
			return entry[locale];
		}
		return rawTitle;
	}

	return rawTitle || normalizedPath;
}
