import { initAppRoutes } from '/@/router/appRoutes';

/**
 * Compatibility shim — retired `/api/system/menu/web_router/` and `menu_button_all_permission`
 * have been replaced by unified declarative routing in `/@/router/appRoutes`.
 */
export async function initBackEndControlRoutes() {
	return initAppRoutes();
}

export async function setRouters() {
	return initAppRoutes();
}

export function setBackEndControlRefreshRoutes() {
	return initAppRoutes();
}
