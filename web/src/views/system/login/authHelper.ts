import Cookies from 'js-cookie';
import { ElMessage } from 'element-plus';
import type { RouteLocationNormalizedLoaded, Router } from 'vue-router';
import { i18n } from '/@/i18n/index';
import { Session } from '/@/utils/storage';
import { NextLoading } from '/@/utils/loading';
import { useUserInfo } from '/@/stores/userInfo';
import { initAppRoutes, resetAppSession } from '/@/router/appRoutes';

const tr = (key: string, params?: Record<string, any>): string =>
	String((i18n.global as any).t(key, params || {}));

export function getLocalizedGreeting(date: Date = new Date()): string {
	const hour = date.getHours();
	if (hour < 12) return tr('message.bubu.sysMisc.login.greetingMorning');
	if (hour < 18) return tr('message.bubu.sysMisc.login.greetingAfternoon');
	return tr('message.bubu.sysMisc.login.greetingEvening');
}

export function buildPostLoginTarget(
	route: Pick<RouteLocationNormalizedLoaded, 'query'>,
	defaultPath = '/home'
): { path: string; query?: Record<string, any> } {
	const rawRedirect = route.query?.redirect ? String(route.query.redirect) : '';
	if (!rawRedirect || rawRedirect === '/login') {
		return { path: defaultPath || '/home' };
	}
	const rawParams = route.query?.params ? String(route.query.params) : '';
	let parsedQuery: Record<string, any> | undefined = undefined;
	if (rawParams) {
		try {
			const parsed = JSON.parse(rawParams);
			if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
				parsedQuery = parsed;
			}
		} catch {
			parsedQuery = undefined;
		}
	}
	return parsedQuery ? { path: rawRedirect, query: parsedQuery } : { path: rawRedirect };
}

export async function finalizeJwtLogin(
	res: any,
	router: Router,
	route: RouteLocationNormalizedLoaded,
	defaultPath = '/home'
) {
	if (!res || res.code !== 2000 || !res.data?.access) {
		throw new Error(res?.msg || res?.detail || tr('message.bubu.sysMisc.login.loginFailed'));
	}
	const { data } = res;
	resetAppSession();
	Cookies.set('username', data.username);
	Session.set('token', data.access);
	useUserInfo().setPwdChangeCount(data.pwd_change_count ?? 1);

	if (data.pwd_change_count === 0) {
		await router.push('/login');
		return;
	}

	const ok = await initAppRoutes();
	if (!ok) {
		throw new Error(tr('message.bubu.sysMisc.login.loginFailed'));
	}

	const greeting = getLocalizedGreeting(new Date());
	const target = buildPostLoginTarget(route, defaultPath || '/home');
	await router.push(target);
	ElMessage.success(tr('message.bubu.sysMisc.login.welcomeBack', { greeting }));
	NextLoading.start();
}
