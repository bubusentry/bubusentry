import { createRouter, createWebHashHistory } from 'vue-router';
import NProgress from 'nprogress';
import 'nprogress/nprogress.css';
import pinia from '/@/stores/index';
import { storeToRefs } from 'pinia';
import { useKeepALiveNames } from '/@/stores/keepAliveNames';
import { useRoutesList } from '/@/stores/routesList';
import { useUserInfo } from '/@/stores/userInfo';
import { useWorkspaceStore } from '/@/stores/workspace';
import { Session } from '/@/utils/storage';
import { notFoundAndNoPower, staticRoutes } from '/@/router/route';
import { initAppRoutes, resetAppSession } from '/@/router/appRoutes';
import { isSuperuserOnlyPath } from '/@/router/appRouteCatalog';
import { checkVersion } from '/@/utils/upgrade';

export const router = createRouter({
	history: createWebHashHistory(),
	routes: [...notFoundAndNoPower, ...staticRoutes],
});

/**
 * Legacy helper kept for compatibility during staged migration.
 */
export function formatFlatteningRoutes(arr: any) {
	if (!Array.isArray(arr) || arr.length <= 0) return false;
	for (let i = 0; i < arr.length; i++) {
		if (arr[i].children) {
			arr = arr.slice(0, i + 1).concat(arr[i].children, arr.slice(i + 1));
		}
	}
	return arr;
}

/**
 * Legacy helper kept for compatibility during staged migration.
 */
export function formatTwoStageRoutes(arr: any) {
	if (!Array.isArray(arr) || arr.length <= 0) return false;
	const newArr: any = [];
	const cacheList: Array<string> = [];
	arr.forEach((v: any) => {
		if (v.path === '/') {
			newArr.push({
				component: v.component,
				name: v.name,
				path: v.path,
				redirect: v.redirect,
				meta: v.meta,
				children: [],
			});
		} else {
			if (v.path.indexOf('/:') > -1) {
				v.meta['isDynamic'] = true;
				v.meta['isDynamicPath'] = v.path;
			}
			newArr[0].children.push({ ...v });
			if (newArr[0].meta.isKeepAlive && v.meta.isKeepAlive && v.component_name !== '') {
				cacheList.push(v.name);
				useKeepALiveNames(pinia).setCacheKeepAlive(cacheList);
			}
		}
	});
	return newArr;
}

const frameOutRoutes = staticRoutes.map((item) => item.path);

function consumeOAuth2TokenFromUrl(): boolean {
	const urlParams = new URLSearchParams(window.location.search);
	const oauthToken = urlParams.get('_oauth2_token');
	if (!oauthToken) return false;
	resetAppSession();
	Session.set('token', oauthToken);
	const cleanUrl = window.location.pathname + window.location.hash;
	window.history.replaceState({}, '', cleanUrl);
	return true;
}

router.beforeEach(async (to, _from, next) => {
	await checkVersion();
	consumeOAuth2TokenFromUrl();
	NProgress.configure({ showSpinner: false });
	if (to.meta?.title) NProgress.start();

	// Public status pages never require authentication or session mutation
	if (to.path.startsWith('/status/') || to.meta?.isPublic) {
		next();
		NProgress.done();
		return;
	}

	const token = Session.get('token');
	if (to.path === '/login' && !token) {
		next();
		NProgress.done();
		return;
	}

	if (!token) {
		const serializedQuery = to.query && Object.keys(to.query).length > 0 ? JSON.stringify(to.query) : '';
		const redirectTarget = serializedQuery
			? `/login?redirect=${encodeURIComponent(to.path)}&params=${encodeURIComponent(serializedQuery)}`
			: `/login?redirect=${encodeURIComponent(to.path)}`;
		resetAppSession();
		next(redirectTarget);
		NProgress.done();
		return;
	}

	const userStore = useUserInfo(pinia);
	const { userInfos } = storeToRefs(userStore);

	// First-login forced password change stays on /login until password is updated
	if (to.path === '/login' && userInfos.value.pwd_change_count === 0) {
		next();
		NProgress.done();
		return;
	}

	if (to.path === '/login' && Number(userInfos.value.pwd_change_count || 0) > 0) {
		next('/home');
		NProgress.done();
		return;
	}

	if (frameOutRoutes.includes(to.path)) {
		next();
		NProgress.done();
		return;
	}

	const storesRoutesList = useRoutesList(pinia);
	const { routesList } = storeToRefs(storesRoutesList);

	if (routesList.value.length === 0) {
		const ok = await initAppRoutes();
		if (!ok) {
			next(`/login?redirect=${encodeURIComponent(to.path)}`);
			NProgress.done();
			return;
		}
		if (userStore.userInfos.pwd_change_count === 0) {
			next('/login');
			NProgress.done();
			return;
		}
		const workspaceStore = useWorkspaceStore(pinia);
		if (isSuperuserOnlyPath(to.path) && !workspaceStore.isPlatformSuperuser) {
			next({ path: '/401', replace: true });
			NProgress.done();
			return;
		}
		next({ path: to.path, query: to.query, hash: to.hash, replace: true });
		return;
	}

	// Guard direct navigation / stale tabs targeting superuser-only system routes via single authority (R6)
	const workspaceStore = useWorkspaceStore(pinia);
	if (isSuperuserOnlyPath(to.path) && !workspaceStore.isPlatformSuperuser) {
		next({ path: '/401', replace: true });
		NProgress.done();
		return;
	}

	next();
});

router.afterEach(() => {
	NProgress.done();
});

export default router;
