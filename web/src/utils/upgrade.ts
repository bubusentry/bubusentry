import axios from 'axios';
import { Local, Session } from '/@/utils/storage';
import { ElNotification } from 'element-plus';

// 是否显示升级提示信息框
const IS_SHOW_UPGRADE_SESSION_KEY = 'isShowUpgrade';
const VERSION_KEY = 'BUBUSENTRY_VERSION';
const VERSION_FILE_NAME = 'version-build';
const VERSION_CHECK_TIMEOUT_MS = 3000;

const META_ENV = (import.meta as any)?.env || {};

/**
 * Resolve the static version manifest URL safely without ever emitting `undefinedversion-build`.
 */
export function resolveVersionUrl(
	env: Record<string, any> = META_ENV,
	timestamp: number = Date.now()
): string {
	const rawBase = env.BASE_URL || env.VITE_PUBLIC_PATH || '/';
	const normalizedBase = String(rawBase).trim() || '/';
	const prefix = normalizedBase.endsWith('/') ? normalizedBase : `${normalizedBase}/`;
	return `${prefix}${VERSION_FILE_NAME}?t=${timestamp}`;
}

/**
 * Validate that a version-build response is a real plain-text build token rather than an SPA HTML fallback.
 */
export function parseVersionResponse(res: {
	status?: number;
	headers?: Record<string, any>;
	data?: unknown;
} | null | undefined): string | null {
	if (!res || res.status !== 200) {
		return null;
	}
	const headers = res.headers || {};
	const contentType = String(headers['content-type'] || headers['Content-Type'] || '').toLowerCase();
	if (contentType.includes('text/html') || contentType.includes('application/xhtml')) {
		return null;
	}
	if (typeof res.data !== 'string') {
		return null;
	}
	const trimmed = res.data.trim();
	if (!trimmed || trimmed.length > 128 || trimmed.startsWith('<')) {
		return null;
	}
	return trimmed;
}

export function showUpgrade() {
	const isShowUpgrade = Session.get(IS_SHOW_UPGRADE_SESSION_KEY) ?? false;
	if (isShowUpgrade) {
		Session.remove(IS_SHOW_UPGRADE_SESSION_KEY);
		ElNotification({
			title: '新版本升级',
			message: '检测到系统新版本，正在更新中！不用担心，更新很快的哦！',
			type: 'success',
			duration: 5000,
		});
	}
}

// 生产环境前端版本校验（失败时静默降级，绝不阻断路由导航或登录）
export async function checkVersion() {
	if (META_ENV.MODE === 'development') {
		return;
	}
	try {
		const url = resolveVersionUrl(META_ENV);
		const res = await axios.get(url, {
			timeout: VERSION_CHECK_TIMEOUT_MS,
			responseType: 'text',
		});
		const remoteVersion = parseVersionResponse(res);
		if (!remoteVersion) {
			return;
		}
		const localVersion = Local.get(VERSION_KEY);
		Local.set(VERSION_KEY, remoteVersion);
		if (localVersion && localVersion !== remoteVersion) {
			Session.set(IS_SHOW_UPGRADE_SESSION_KEY, true);
			window.location.reload();
		}
	} catch {
		// Version check is best-effort only; never throw into router guards.
	}
}
