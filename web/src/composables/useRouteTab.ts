import { ref, watch, type Ref } from 'vue';
import { useRoute } from 'vue-router';

const STORAGE_PREFIX = 'ah_subtab:';

/**
 * Persists an <el-tabs> activeTab across top tagsView switches (A:b -> C -> A stays on b)
 * while still honoring explicit deep-link `?tab=...` query parameters.
 */
export function useRouteTab<T extends string>(defaultTab: T, validTabs: readonly T[]): Ref<T> {
	const route = useRoute();
	const storageKey = `${STORAGE_PREFIX}${route.path}`;

	const resolveInitial = (): T => {
		const q = String(route.query.tab || '').trim() as T;
		if (q && validTabs.includes(q)) return q;
		try {
			const saved = sessionStorage.getItem(storageKey) as T | null;
			if (saved && validTabs.includes(saved)) return saved;
		} catch {
			// ignore storage errors
		}
		return defaultTab;
	};

	const activeTab = ref<T>(resolveInitial()) as Ref<T>;

	watch(
		activeTab,
		(val) => {
			if (!validTabs.includes(val)) return;
			try {
				sessionStorage.setItem(storageKey, val);
			} catch {
				// ignore storage errors
			}
		},
		{ immediate: true }
	);

	watch(
		() => route.query.tab,
		(raw) => {
			const q = String(raw || '').trim() as T;
			if (q && validTabs.includes(q) && activeTab.value !== q) {
				activeTab.value = q;
			}
		}
	);

	return activeTab;
}
