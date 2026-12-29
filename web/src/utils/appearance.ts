import { ref } from 'vue';
import pinia from '/@/stores/index';
import { useThemeConfig } from '/@/stores/themeConfig';
import { i18n } from '/@/i18n/index';
import other from '/@/utils/other';

export type AppearanceMode = 'light' | 'dark' | 'system';
export type AppLocale = 'zh-cn' | 'en';

export const APPEARANCE_STORAGE_KEY = 'bubusentry_appearance_mode';
export const LOCALE_STORAGE_KEY = 'bubusentry_locale';
export const SIDEBAR_COLLAPSE_STORAGE_KEY = 'bubusentry_sidebar_collapsed';

const DARK_MEDIA_QUERY = '(prefers-color-scheme: dark)';

export function normalizeAppearanceMode(raw: unknown): AppearanceMode {
	if (raw === 'light' || raw === 'dark' || raw === 'system') return raw;
	return 'system';
}

export function normalizeAppLocale(raw: unknown): AppLocale {
	if (raw === 'en') return 'en';
	return 'zh-cn';
}

export function resolveIsDark(mode: AppearanceMode, prefersDark: boolean): boolean {
	if (mode === 'dark') return true;
	if (mode === 'light') return false;
	return Boolean(prefersDark);
}

export function readStoredAppearance(storage?: Pick<Storage, 'getItem'> | null): AppearanceMode {
	try {
		const target = storage ?? (typeof window !== 'undefined' ? window.localStorage : null);
		return normalizeAppearanceMode(target?.getItem(APPEARANCE_STORAGE_KEY));
	} catch {
		return 'system';
	}
}

export function readStoredLocale(storage?: Pick<Storage, 'getItem'> | null): AppLocale {
	try {
		const target = storage ?? (typeof window !== 'undefined' ? window.localStorage : null);
		return normalizeAppLocale(target?.getItem(LOCALE_STORAGE_KEY));
	} catch {
		return 'zh-cn';
	}
}

export function readStoredSidebarCollapse(storage?: Pick<Storage, 'getItem'> | null): boolean {
	try {
		const target = storage ?? (typeof window !== 'undefined' ? window.localStorage : null);
		return target?.getItem(SIDEBAR_COLLAPSE_STORAGE_KEY) === '1';
	} catch {
		return false;
	}
}

export function setSidebarCollapsed(collapsed: boolean, storage?: Pick<Storage, 'setItem'> | null) {
	const next = Boolean(collapsed);
	try {
		const target = storage ?? (typeof window !== 'undefined' ? window.localStorage : null);
		target?.setItem(SIDEBAR_COLLAPSE_STORAGE_KEY, next ? '1' : '0');
	} catch {
		// ignore storage errors
	}
	try {
		const themeStore = useThemeConfig(pinia);
		themeStore.themeConfig.isCollapse = next;
	} catch {
		// ignore in isolated tests
	}
}

function getSystemPrefersDark(): boolean {
	if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
	try {
		return window.matchMedia(DARK_MEDIA_QUERY).matches;
	} catch {
		return false;
	}
}

export const appearanceMode = ref<AppearanceMode>(readStoredAppearance());
export const resolvedIsDark = ref<boolean>(resolveIsDark(appearanceMode.value, getSystemPrefersDark()));
export const currentLocale = ref<AppLocale>(readStoredLocale());

let mediaQueryList: MediaQueryList | null = null;
let mediaChangeHandler: ((ev: MediaQueryListEvent) => void) | null = null;
let initialized = false;

export function applyAppearanceToDom(isDark: boolean) {
	resolvedIsDark.value = isDark;
	if (typeof document !== 'undefined' && document.documentElement) {
		const root = document.documentElement;
		root.classList.toggle('dark', isDark);
		if (isDark) {
			root.setAttribute('data-theme', 'dark');
		} else {
			root.removeAttribute('data-theme');
		}
		root.style.colorScheme = isDark ? 'dark' : 'light';
	}
	try {
		const themeStore = useThemeConfig(pinia);
		themeStore.themeConfig.isIsDark = isDark;
	} catch {
		// Pinia may not be active in isolated unit runs
	}
}

export function applyLocaleToApp(lang: AppLocale, refreshTitle = true) {
	const normalized = normalizeAppLocale(lang);
	// Update vue-i18n locale BEFORE reactive `currentLocale` so sync watchers calling `i18n.global.t` read the new locale immediately
	try {
		(i18n.global.locale as any).value = normalized;
	} catch {
		// ignore in isolated tests
	}
	currentLocale.value = normalized;
	try {
		const themeStore = useThemeConfig(pinia);
		themeStore.themeConfig.globalI18n = normalized;
	} catch {
		// ignore
	}
	if (typeof document !== 'undefined' && document.documentElement) {
		document.documentElement.lang = normalized === 'en' ? 'en' : 'zh-CN';
	}
	if (refreshTitle) {
		try {
			other.useTitle();
		} catch {
			// ignore when router is not ready
		}
	}
}

export function setAppearanceMode(mode: AppearanceMode) {
	const normalized = normalizeAppearanceMode(mode);
	appearanceMode.value = normalized;
	try {
		if (typeof window !== 'undefined' && window.localStorage) {
			window.localStorage.setItem(APPEARANCE_STORAGE_KEY, normalized);
		}
	} catch {
		// ignore storage quota errors
	}
	applyAppearanceToDom(resolveIsDark(normalized, getSystemPrefersDark()));
}

export function setAppLocale(lang: AppLocale) {
	const normalized = normalizeAppLocale(lang);
	try {
		if (typeof window !== 'undefined' && window.localStorage) {
			window.localStorage.setItem(LOCALE_STORAGE_KEY, normalized);
		}
	} catch {
		// ignore storage quota errors
	}
	applyLocaleToApp(normalized, true);
}

export function initAppearanceAndLocale() {
	const storedMode = readStoredAppearance();
	const storedLocale = readStoredLocale();
	const storedCollapse = readStoredSidebarCollapse();
	appearanceMode.value = storedMode;
	applyAppearanceToDom(resolveIsDark(storedMode, getSystemPrefersDark()));
	applyLocaleToApp(storedLocale, false);
	try {
		const themeStore = useThemeConfig(pinia);
		themeStore.themeConfig.isCollapse = storedCollapse;
	} catch {
		// ignore
	}

	if (initialized) return;
	initialized = true;

	if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
		mediaQueryList = window.matchMedia(DARK_MEDIA_QUERY);
		mediaChangeHandler = (ev: MediaQueryListEvent) => {
			if (appearanceMode.value === 'system') {
				applyAppearanceToDom(Boolean(ev.matches));
			}
		};
		if (typeof mediaQueryList.addEventListener === 'function') {
			mediaQueryList.addEventListener('change', mediaChangeHandler);
		} else if (typeof (mediaQueryList as any).addListener === 'function') {
			(mediaQueryList as any).addListener(mediaChangeHandler);
		}
	}
}

export function disposeAppearanceListener() {
	if (mediaQueryList && mediaChangeHandler) {
		if (typeof mediaQueryList.removeEventListener === 'function') {
			mediaQueryList.removeEventListener('change', mediaChangeHandler);
		} else if (typeof (mediaQueryList as any).removeListener === 'function') {
			(mediaQueryList as any).removeListener(mediaChangeHandler);
		}
	}
	mediaQueryList = null;
	mediaChangeHandler = null;
	initialized = false;
}
