import { initAppRoutes, resetAppSession } from '/@/router/appRoutes';

/**
 * Compatibility shim — unified declarative routing lives in `/@/router/appRoutes`.
 */
export async function initFrontEndControlRoutes() {
	return initAppRoutes();
}

export async function frontEndsResetRoute() {
	resetAppSession();
}
