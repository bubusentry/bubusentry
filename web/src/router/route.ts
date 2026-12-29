import { RouteRecordRaw } from 'vue-router';

/**
 * Root layout shell definition (routes are populated from `APP_ROUTE_CATALOG` in `appRoutes.ts`).
 */
export const dynamicRoutes: Array<RouteRecordRaw> = [
	{
		path: '/',
		name: '/',
		component: () => import('/@/layout/index.vue'),
		redirect: '/home',
		meta: {
			isKeepAlive: true,
		},
		children: [],
	},
];

/**
 * Fallback 404 and 401 routes mounted inside layout (and at top level before auth init).
 */
export const notFoundAndNoPower = [
	{
		path: '/:path(.*)*',
		name: 'notFound',
		component: () => import('/@/views/system/error/404.vue'),
		meta: {
			title: 'message.staticRoutes.notFound',
			isHide: true,
		},
	},
	{
		path: '/401',
		name: 'noPower',
		component: () => import('/@/views/system/error/401.vue'),
		meta: {
			title: 'message.staticRoutes.noPower',
			isHide: true,
		},
	},
];

/**
 * Public / frame-out static routes.
 */
export const staticRoutes: Array<RouteRecordRaw> = [
	{
		path: '/login',
		name: 'login',
		component: () => import('/@/views/system/login/index.vue'),
		meta: {
			title: '登录',
		},
	},
	{
		path: '/status/:slug',
		name: 'publicStatusPage',
		component: () => import('/@/views/bubusentry/statuspage/public.vue'),
		meta: {
			title: '服务状态页',
			isPublic: true,
		},
	},
];
