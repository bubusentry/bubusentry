import type { RouteRecordRaw } from 'vue-router';
import pinia from '/@/stores/index';
import { router } from '/@/router/index';
import { notFoundAndNoPower } from '/@/router/route';
import {
	APP_ROUTE_CATALOG,
	filterRouteCatalog,
	flattenLeafRoutes,
	normalizeRoutePath,
	type AppRouteNode,
} from '/@/router/appRouteCatalog';
import { Session } from '/@/utils/storage';
import { NextLoading } from '/@/utils/loading';
import { useUserInfo } from '/@/stores/userInfo';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRoutesList } from '/@/stores/routesList';
import { useTagsViewRoutes } from '/@/stores/tagsViewRoutes';
import { useKeepALiveNames } from '/@/stores/keepAliveNames';
import { SystemConfigStore } from '/@/stores/systemConfig';

const ROUTE_COMPONENTS: Record<string, () => Promise<any>> = {
	'bubusentry/home/index': () => import('/@/views/bubusentry/home/index.vue'),
	'bubusentry/analytics/index': () => import('/@/views/bubusentry/analytics/index.vue'),
	'bubusentry/alerts/index': () => import('/@/views/bubusentry/alerts/index.vue'),
	'bubusentry/incidents/index': () => import('/@/views/bubusentry/incidents/index.vue'),
	'bubusentry/changes/index': () => import('/@/views/bubusentry/changes/index.vue'),
	'bubusentry/topology/index': () => import('/@/views/bubusentry/topology/index.vue'),
	'bubusentry/postmortems/index': () => import('/@/views/bubusentry/postmortems/index.vue'),
	'bubusentry/statuspage/index': () => import('/@/views/bubusentry/statuspage/index.vue'),
	'bubusentry/oncall/index': () => import('/@/views/bubusentry/oncall/index.vue'),
	'bubusentry/enrichments/index': () => import('/@/views/bubusentry/enrichments/index.vue'),
	'bubusentry/silences/index': () => import('/@/views/bubusentry/silences/index.vue'),
	'bubusentry/inhibits/index': () => import('/@/views/bubusentry/inhibits/index.vue'),
	'bubusentry/routing/index': () => import('/@/views/bubusentry/routing/index.vue'),
	'bubusentry/workflows/index': () => import('/@/views/bubusentry/workflows/index.vue'),
	'bubusentry/runbooks/index': () => import('/@/views/bubusentry/runbooks/index.vue'),
	'bubusentry/aiops/runs': () => import('/@/views/bubusentry/aiops/runs.vue'),
	'bubusentry/aiops/config': () => import('/@/views/bubusentry/aiops/config.vue'),
	'bubusentry/hub/index': () => import('/@/views/bubusentry/hub/index.vue'),
	'bubusentry/integrations/index': () => import('/@/views/bubusentry/integrations/index.vue'),
	'bubusentry/heartbeats/index': () => import('/@/views/bubusentry/heartbeats/index.vue'),
	'bubusentry/notifications/index': () => import('/@/views/bubusentry/notifications/index.vue'),
	'bubusentry/cmdb/index': () => import('/@/views/bubusentry/cmdb/index.vue'),
	'bubusentry/openplatform/index': () => import('/@/views/bubusentry/openplatform/index.vue'),
	'bubusentry/aiops/providers': () => import('/@/views/bubusentry/aiops/providers.vue'),
	'bubusentry/workspaces/index': () => import('/@/views/bubusentry/workspaces/index.vue'),
	'bubusentry/identity/index': () => import('/@/views/bubusentry/identity/index.vue'),
	'system/personal/index': () => import('/@/views/system/personal/index.vue'),
	'system/user/index': () => import('/@/views/system/user/index.vue'),
	'system/dept/index': () => import('/@/views/system/dept/index.vue'),
	'system/role/index': () => import('/@/views/system/role/index.vue'),
	'system/config/index': () => import('/@/views/system/config/index.vue'),
	'system/log/loginLog/index': () => import('/@/views/system/log/loginLog/index.vue'),
	'system/log/operationLog/index': () => import('/@/views/system/log/operationLog/index.vue'),
};

function toVueRouteRecord(node: AppRouteNode): RouteRecordRaw {
	const record: any = {
		path: node.path,
		name: node.name,
		meta: { ...node.meta },
	};
	if (node.redirect) {
		record.redirect = node.redirect;
	}
	if (node.componentPath && ROUTE_COMPONENTS[node.componentPath]) {
		record.component = ROUTE_COMPONENTS[node.componentPath];
	}
	return record as RouteRecordRaw;
}

function sanitizeCachedTagsView(allowedPaths: Set<string>) {
	const cached = Session.get('tagsViewList');
	if (!Array.isArray(cached)) return;
	const filtered = cached.filter((item: any) => allowedPaths.has(normalizeRoutePath(item?.path)));
	if (filtered.length !== cached.length) {
		if (filtered.length > 0) {
			Session.set('tagsViewList', filtered);
		} else {
			Session.remove('tagsViewList');
		}
	}
}

let inFlightInit: Promise<boolean> | null = null;

/**
 * Clears all auth, navigation, workspace, and tab state cleanly on logout,
 * password change, token expiration, or account switch.
 */
export function resetAppSession() {
	inFlightInit = null;
	Session.clear();
	if (router.hasRoute('/')) {
		router.removeRoute('/');
	}
	useRoutesList(pinia).setRoutesList([]);
	useTagsViewRoutes(pinia).setTagsViewRoutes([]);
	useKeepALiveNames(pinia).delAllCachedViews();
	useUserInfo(pinia).resetUserInfos();
	useWorkspaceStore(pinia).reset();
}

/**
 * Single unified route & permission initializer.
 *
 * 1. Fetches fresh user profile (`/api/system/user/user_info/`) to establish platform superuser identity.
 * 2. Awaits workspace permissions (`/api/v1/workspaces/my-permissions/`) before rendering any business view,
 *    preventing unauthorized button flicker during load or after privilege revocation.
 * 3. Registers filtered declarative routes into Vue Router, routesList, tagsViewRoutes, and keepAliveNames.
 * 4. Never invokes retired `/api/system/menu/web_router/` or `menu_button_all_permission` endpoints.
 */
export async function initAppRoutes(): Promise<boolean> {
	if (!Session.get('token')) return false;
	if (inFlightInit) return inFlightInit;

	inFlightInit = (async () => {
		if (window.nextLoading === undefined) NextLoading.start();
		const userStore = useUserInfo(pinia);
		const workspaceStore = useWorkspaceStore(pinia);

		try {
			await userStore.getApiUserInfo();
		} catch {
			resetAppSession();
			return false;
		}

		// Load workspace capabilities and shared settings concurrently BEFORE evaluating platform superuser
		await Promise.allSettled([
			workspaceStore.fetchPermissions(),
			SystemConfigStore(pinia).getSystemConfigs(),
		]);

		// Single authoritative frontend platform superuser source (fail-closed when my-permissions fails; R6)
		const isSuperuser = workspaceStore.isPlatformSuperuser;

		const filteredTree = filterRouteCatalog(APP_ROUTE_CATALOG, { isSuperuser });
		const leafNodes = flattenLeafRoutes(filteredTree);
		const leafRecords = leafNodes.map(toVueRouteRecord);

		// Rebuild root layout route cleanly so switching from superuser -> regular user removes /system/* routes
		if (router.hasRoute('/')) {
			router.removeRoute('/');
		}
		const rootRoute: RouteRecordRaw = {
			path: '/',
			name: '/',
			component: () => import('/@/layout/index.vue'),
			redirect: '/home',
			meta: {
				isKeepAlive: true,
			},
			children: [...leafRecords, ...(notFoundAndNoPower as RouteRecordRaw[])],
		};
		router.addRoute(rootRoute);

		// Sync KeepAlive cache names
		const cacheNames = leafNodes
			.filter((n) => n.meta.isKeepAlive && n.name)
			.map((n) => n.name);
		useKeepALiveNames(pinia).setCacheKeepAlive(cacheNames);

		// Update sidebar & tagsView stores from the same filtered declarative tree
		await useRoutesList(pinia).setRoutesList(filteredTree as any);
		await useTagsViewRoutes(pinia).setTagsViewRoutes(leafNodes as any);

		const allowedPaths = new Set(leafNodes.map((n) => normalizeRoutePath(n.path)));
		sanitizeCachedTagsView(allowedPaths);

		return true;
	})().finally(() => {
		inFlightInit = null;
	});

	return inFlightInit;
}
