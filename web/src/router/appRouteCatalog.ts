/**
 * Single declarative route catalog for BubuSentry (Sprint 18.5 · Stage C1).
 *
 * Drives router registration, sidebar navigation, breadcrumb trail, tagsView,
 * bilingual menu titles, and superuser access guards from one source of truth.
 *
 * Kept free of Vue component imports and browser globals so both the Vite app
 * and Node behavioral contract tests can import and verify it directly.
 */

export interface AppRouteMeta {
	title: string;
	icon: string;
	isLink: string;
	isHide: boolean;
	isKeepAlive: boolean;
	isAffix: boolean;
	isIframe: boolean;
	requiresSuperuser?: boolean;
}

export interface AppRouteNode {
	path: string;
	name: string;
	componentPath?: string;
	redirect?: string;
	isCatalog?: boolean;
	meta: AppRouteMeta;
	children?: AppRouteNode[];
}

export interface RouteFilterContext {
	isSuperuser: boolean;
}

const makeMeta = (
	title: string,
	icon: string,
	overrides: Partial<AppRouteMeta> = {}
): AppRouteMeta => ({
	title,
	icon,
	isLink: '',
	isHide: false,
	isKeepAlive: false,
	isAffix: false,
	isIframe: false,
	...overrides,
});

export const APP_ROUTE_CATALOG: AppRouteNode[] = [
	// 0. Responder Workbench (affixed landing page)
	{
		path: '/home',
		name: 'home',
		componentPath: 'bubusentry/home/index',
		meta: makeMeta('message.router.home', 'ele-House', {
			isKeepAlive: true,
			isAffix: true,
		}),
	},

	// 1. Alerts & Response
	{
		path: '/bubusentry/ops',
		name: 'bubusentryOps',
		isCatalog: true,
		redirect: '/bubusentry/alerts',
		meta: makeMeta('告警与响应', 'ele-Bell'),
		children: [
			{
				path: '/bubusentry/alerts',
				name: 'bubusentryAlerts',
				componentPath: 'bubusentry/alerts/index',
				meta: makeMeta('实时告警台', 'ele-Warning'),
			},
			{
				path: '/bubusentry/incidents',
				name: 'bubusentryIncidents',
				componentPath: 'bubusentry/incidents/index',
				meta: makeMeta('故障响应中心', 'ele-Tickets'),
			},
			{
				path: '/bubusentry/changes',
				name: 'bubusentryChanges',
				componentPath: 'bubusentry/changes/index',
				meta: makeMeta('变更事件', 'ele-Promotion'),
			},
			{
				path: '/bubusentry/topology',
				name: 'bubusentryTopology',
				componentPath: 'bubusentry/topology/index',
				meta: makeMeta('服务拓扑', 'ele-Compass'),
			},
			{
				path: '/bubusentry/postmortems',
				name: 'bubusentryPostmortems',
				componentPath: 'bubusentry/postmortems/index',
				meta: makeMeta('故障复盘', 'ele-Document'),
			},
			{
				path: '/bubusentry/status-pages',
				name: 'bubusentryStatusPages',
				componentPath: 'bubusentry/statuspage/index',
				meta: makeMeta('对外状态页', 'ele-Monitor'),
			},
		],
	},

	// 2. On-Call (top-level 1-click item)
	{
		path: '/bubusentry/oncall',
		name: 'bubusentryOncall',
		componentPath: 'bubusentry/oncall/index',
		meta: makeMeta('On-Call 值班', 'ele-Calendar'),
	},

	// 3. Analytics & Reports (top-level 1-click item right after operational response)
	{
		path: '/bubusentry/analytics',
		name: 'bubusentryAnalytics',
		componentPath: 'bubusentry/analytics/index',
		meta: makeMeta('治理与报表', 'ele-DataAnalysis', {
			isKeepAlive: true,
		}),
	},

	// 3. Governance & Policies
	{
		path: '/bubusentry/governance',
		name: 'bubusentryGovernance',
		isCatalog: true,
		redirect: '/bubusentry/enrichments',
		meta: makeMeta('策略与治理', 'ele-Filter'),
		children: [
			{
				path: '/bubusentry/enrichments',
				name: 'bubusentryEnrichments',
				componentPath: 'bubusentry/enrichments/index',
				meta: makeMeta('标签与富化', 'ele-PriceTag'),
			},
			{
				path: '/bubusentry/silences',
				name: 'bubusentrySilences',
				componentPath: 'bubusentry/silences/index',
				meta: makeMeta('静默与维护', 'ele-MuteNotification'),
			},
			{
				path: '/bubusentry/inhibits',
				name: 'bubusentryInhibits',
				componentPath: 'bubusentry/inhibits/index',
				meta: makeMeta('根因抑制', 'ele-Switch'),
			},
			{
				path: '/bubusentry/routing',
				name: 'bubusentryRouting',
				componentPath: 'bubusentry/routing/index',
				meta: makeMeta('路由规则', 'ele-Share'),
			},
		],
	},

	// 4. Automation & AI
	{
		path: '/bubusentry/aiops',
		name: 'bubusentryAiops',
		isCatalog: true,
		redirect: '/bubusentry/workflows',
		meta: makeMeta('AI 智能研判', 'ele-MagicStick'),
		children: [
			{
				path: '/bubusentry/workflows',
				name: 'bubusentryWorkflows',
				componentPath: 'bubusentry/workflows/index',
				meta: makeMeta('响应自动化', 'ele-SetUp'),
			},
			{
				path: '/bubusentry/runbooks',
				name: 'bubusentryRunbooks',
				componentPath: 'bubusentry/runbooks/index',
				meta: makeMeta('排查手册 (Runbook)', 'ele-Notebook'),
			},
			{
				path: '/bubusentry/aiops/runs',
				name: 'bubusentryAiRuns',
				componentPath: 'bubusentry/aiops/runs',
				meta: makeMeta('AI 研判与评测', 'ele-Collection'),
			},
			{
				path: '/bubusentry/aiops/config',
				name: 'bubusentryAiConfig',
				componentPath: 'bubusentry/aiops/config',
				meta: makeMeta('研判策略', 'ele-Operation'),
			},
		],
	},

	// 5. Integration Hub
	{
		path: '/bubusentry/hub',
		name: 'bubusentryHubCatalog',
		isCatalog: true,
		redirect: '/bubusentry/hub/overview',
		meta: makeMeta('集成中心', 'ele-Connection'),
		children: [
			{
				path: '/bubusentry/hub/overview',
				name: 'bubusentryHub',
				componentPath: 'bubusentry/hub/index',
				meta: makeMeta('集成总览', 'ele-Grid'),
			},
			{
				path: '/bubusentry/integrations',
				name: 'bubusentryIntegrations',
				componentPath: 'bubusentry/integrations/index',
				meta: makeMeta('告警接入源', 'ele-Download'),
			},
			{
				path: '/bubusentry/heartbeats',
				name: 'bubusentryHeartbeats',
				componentPath: 'bubusentry/heartbeats/index',
				meta: makeMeta('心跳监控', 'ele-Odometer'),
			},
			{
				path: '/bubusentry/notifications',
				name: 'bubusentryNotifications',
				componentPath: 'bubusentry/notifications/index',
				meta: makeMeta('通知渠道', 'ele-ChatDotRound'),
			},
			{
				path: '/bubusentry/cmdb',
				name: 'bubusentryCmdb',
				componentPath: 'bubusentry/cmdb/index',
				meta: makeMeta('CMDB 资产同步', 'ele-Coin'),
			},
			{
				path: '/bubusentry/openplatform',
				name: 'bubusentryOpenplatform',
				componentPath: 'bubusentry/openplatform/index',
				meta: makeMeta('开放集成与 MCP', 'ele-Link'),
			},
			{
				path: '/bubusentry/aiops/providers',
				name: 'bubusentryAiProviders',
				componentPath: 'bubusentry/aiops/providers',
				meta: makeMeta('模型与 MCP 工具', 'ele-Cpu'),
			},
		],
	},

	// 6. Workspaces (top-level 1-click item)
	{
		path: '/bubusentry/workspaces',
		name: 'bubusentryWorkspaces',
		componentPath: 'bubusentry/workspaces/index',
		meta: makeMeta('协作空间', 'ele-OfficeBuilding'),
	},

	// 7. Personal Center (hidden from sidebar; accessible to every authenticated human user)
	{
		path: '/personal',
		name: 'personal',
		componentPath: 'system/personal/index',
		meta: makeMeta('message.router.personal', 'ele-User', {
			isHide: true,
			isKeepAlive: true,
		}),
	},

	// 99. System Management (strictly platform superuser only — 7 entries, zero legacy scaffolding)
	{
		path: '/system',
		name: 'systemCatalog',
		isCatalog: true,
		redirect: '/user',
		meta: makeMeta('系统管理', 'ele-Setting', { requiresSuperuser: true }),
		children: [
			{
				path: '/user',
				name: 'user',
				componentPath: 'system/user/index',
				meta: makeMeta('用户管理', 'ele-User', { requiresSuperuser: true }),
			},
			{
				path: '/dept',
				name: 'dept',
				componentPath: 'system/dept/index',
				meta: makeMeta('部门管理', 'ele-OfficeBuilding', { requiresSuperuser: true }),
			},
			{
				path: '/role',
				name: 'role',
				componentPath: 'system/role/index',
				meta: makeMeta('角色管理', 'ele-UserFilled', { requiresSuperuser: true }),
			},
			{
				path: '/system/identity',
				name: 'bubusentryIdentity',
				componentPath: 'bubusentry/identity/index',
				meta: makeMeta('组织与身份同步', 'ele-Key', { requiresSuperuser: true }),
			},
			{
				path: '/config',
				name: 'config',
				componentPath: 'system/config/index',
				meta: makeMeta('系统配置', 'ele-Tools', { requiresSuperuser: true }),
			},
			{
				path: '/loginLog',
				name: 'loginLog',
				componentPath: 'system/log/loginLog/index',
				meta: makeMeta('登录日志', 'ele-Memo', { requiresSuperuser: true }),
			},
			{
				path: '/operationLog',
				name: 'operationLog',
				componentPath: 'system/log/operationLog/index',
				meta: makeMeta('操作日志', 'ele-Document', { requiresSuperuser: true }),
			},
		],
	},
];

export function normalizeRoutePath(path?: string): string {
	if (!path) return '';
	const clean = path.split('?')[0].split('#')[0].replace(/\/+$/, '');
	return clean || '/';
}

/**
 * Recursively filters the declarative route tree based on platform superuser status.
 * Non-superusers retain full business navigation and Personal Center regardless of
 * whether they hold any organization Role or Workspace membership.
 */
export function filterRouteCatalog(
	nodes: AppRouteNode[],
	ctx: RouteFilterContext
): AppRouteNode[] {
	const result: AppRouteNode[] = [];
	for (const node of nodes) {
		if (node.meta.requiresSuperuser && !ctx.isSuperuser) {
			continue;
		}
		if (node.children && node.children.length > 0) {
			const children = filterRouteCatalog(node.children, ctx);
			if (children.length === 0) continue;
			result.push({ ...node, meta: { ...node.meta }, children });
		} else {
			result.push({ ...node, meta: { ...node.meta } });
		}
	}
	return result;
}

/**
 * Returns every leaf/redirect route node for flat two-stage router registration and tagsView.
 */
export function flattenLeafRoutes(nodes: AppRouteNode[]): AppRouteNode[] {
	const leaves: AppRouteNode[] = [];
	const walk = (list: AppRouteNode[]) => {
		for (const node of list) {
			if (node.children && node.children.length > 0) {
				walk(node.children);
			} else {
				leaves.push({ ...node, meta: { ...node.meta } });
			}
		}
	};
	walk(nodes);
	return leaves;
}

/**
 * Returns whether a path corresponds to a platform superuser-only route in the catalog.
 */
export function isSuperuserOnlyPath(
	path: string,
	nodes: AppRouteNode[] = APP_ROUTE_CATALOG
): boolean {
	const target = normalizeRoutePath(path);
	if (!target) return false;
	const walk = (list: AppRouteNode[], inheritedSuperuser: boolean): boolean => {
		for (const node of list) {
			const reqSuper = inheritedSuperuser || Boolean(node.meta.requiresSuperuser);
			if (normalizeRoutePath(node.path) === target) {
				return reqSuper;
			}
			if (node.children && node.children.length > 0) {
				if (walk(node.children, reqSuper)) return true;
			}
		}
		return false;
	};
	return walk(nodes, false);
}

/**
 * Finds the full ancestor chain (catalog -> leaf) matching targetPath for breadcrumbs.
 */
export function findRouteBreadcrumbTrail<T extends { path: string; children?: T[] }>(
	routes: T[],
	targetPath: string
): T[] {
	const target = normalizeRoutePath(targetPath);
	if (!target) return [];
	const dfs = (list: T[], trail: T[]): T[] | null => {
		for (const node of list) {
			const nextTrail = [...trail, node];
			if (normalizeRoutePath(node.path) === target) {
				return nextTrail;
			}
			if (node.children && node.children.length > 0) {
				const found = dfs(node.children, nextTrail);
				if (found) return found;
			}
		}
		return null;
	};
	return dfs(routes, []) || [];
}
