import { computed, ref, watch, type Ref } from 'vue';
import type { RouteLocationNormalizedLoaded, Router } from 'vue-router';
import type { AlertItem } from '/@/api/bubusentry/alert';
import type { IntegrationItem } from '/@/api/bubusentry/integration';
import { alertStatusLabel } from '/@/utils/bubuDomainI18n';
import { currentLocale } from '/@/utils/appearance';

export function useAlertFilters(deps: {
	t: (key: string, params?: Record<string, any>) => string;
	route: RouteLocationNormalizedLoaded;
	router: Router;
	alertPageSize: number;
	checkedAlertIds: Ref<number[]>;
	selectedLabels: Ref<string[]>;
	applyFilters: () => void;
}) {
	const { t, route, router, alertPageSize, checkedAlertIds, selectedLabels, applyFilters } = deps;

	const searchText = ref('');
	const hostFilter = ref('');
	const selectedSeverities = ref<string[]>([]);
	const selectedStatuses = ref<string[]>([]);
	const selectedHandlingStatuses = ref<string[]>([]);
	const integrationOptions = ref<IntegrationItem[]>([]);
	const selectedIntegrationIds = ref<number[]>([]);
	const timeField = ref<'last_fired_at' | 'first_fired_at'>('last_fired_at');
	const timeRange = ref<[Date, Date] | null>(null);
	const showSilenced = ref(false);
	const silencedRuleId = ref<number | null>(null);
	const silencedRuleName = ref('');
	const onlyFlapping = ref(false);
	const focusedAlertId = ref<number | null>(null);
	const focusedIncidentId = ref<number | null>(null);
	const focusedIncidentNo = ref('');
	const showClosed = ref(false);
	const onlyMine = ref(false);

	const timeShortcuts = computed(() => {
		void currentLocale.value;
		return [
			{ text: t('message.bubu.alerts.filters.shortcut15m'), value: () => [new Date(Date.now() - 15 * 60 * 1000), new Date()] },
			{ text: t('message.bubu.alerts.filters.shortcut1h'), value: () => [new Date(Date.now() - 60 * 60 * 1000), new Date()] },
			{ text: t('message.bubu.alerts.filters.shortcut6h'), value: () => [new Date(Date.now() - 6 * 60 * 60 * 1000), new Date()] },
			{ text: t('message.bubu.alerts.filters.shortcut24h'), value: () => [new Date(Date.now() - 24 * 60 * 60 * 1000), new Date()] },
			{ text: t('message.bubu.alerts.filters.shortcut7d'), value: () => [new Date(Date.now() - 7 * 24 * 60 * 60 * 1000), new Date()] },
			{ text: t('message.bubu.alerts.filters.shortcut30d'), value: () => [new Date(Date.now() - 30 * 24 * 60 * 60 * 1000), new Date()] },
			{
				text: t('message.bubu.alerts.filters.shortcutToday'),
				value: () => {
					const now = new Date();
					return [new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 0, 0), now];
				},
			},
		];
	});

	const hasActiveFilters = computed(
		() =>
			Boolean(searchText.value.trim()) ||
			Boolean(hostFilter.value.trim()) ||
			selectedSeverities.value.length > 0 ||
			selectedStatuses.value.length > 0 ||
			selectedHandlingStatuses.value.length > 0 ||
			selectedIntegrationIds.value.length > 0 ||
			Boolean(timeRange.value && timeRange.value.length === 2) ||
			selectedLabels.value.length > 0 ||
			Boolean(silencedRuleId.value) ||
			Boolean(focusedAlertId.value) ||
			Boolean(focusedIncidentId.value)
	);

	const statusOptions = computed(() => {
		void currentLocale.value;
		return [
			{ label: alertStatusLabel('firing'), value: 'firing' },
			{ label: alertStatusLabel('resolved'), value: 'resolved' },
		];
	});

	const handlingOptions = computed(() => {
		void currentLocale.value;
		return [
			{ label: t('message.bubu.alerts.handlingStatus.unhandled'), value: 'unhandled' },
			{ label: t('message.bubu.alerts.handlingStatus.processing'), value: 'processing' },
			{ label: t('message.bubu.alerts.handlingStatus.observing'), value: 'observing' },
			{ label: t('message.bubu.alerts.handlingStatus.closed'), value: 'closed' },
		];
	});

	function matchesLocalFilters(item: AlertItem): boolean {
		if (focusedAlertId.value) return item.id === focusedAlertId.value;
		if (focusedIncidentId.value && item.incident !== focusedIncidentId.value) return false;
		if (!focusedIncidentId.value && (showSilenced.value ? !item.is_silenced : item.is_silenced)) return false;
		if (selectedHandlingStatuses.value.length > 0) {
			if (!selectedHandlingStatuses.value.includes(item.handling_status)) return false;
		} else if (!focusedIncidentId.value && !showClosed.value && item.handling_status === 'closed') {
			return false;
		}
		if (selectedSeverities.value.length > 0 && !selectedSeverities.value.includes(item.severity)) return false;
		if (selectedStatuses.value.length > 0 && !selectedStatuses.value.includes(item.status)) return false;
		if (
			selectedIntegrationIds.value.length > 0 &&
			(item.integration == null || !selectedIntegrationIds.value.includes(item.integration))
		) {
			return false;
		}
		if (timeRange.value && timeRange.value.length === 2) {
			const rawTime = timeField.value === 'first_fired_at' ? item.first_fired_at : item.last_fired_at;
			const ts = rawTime ? new Date(rawTime).getTime() : NaN;
			if (!Number.isNaN(ts) && (ts < timeRange.value[0].getTime() || ts > timeRange.value[1].getTime())) {
				return false;
			}
		}
		if (hostFilter.value.trim() && !item.host.toLowerCase().includes(hostFilter.value.trim().toLowerCase())) {
			return false;
		}
		if (searchText.value.trim()) {
			const kw = searchText.value.trim().toLowerCase();
			let matched = `${item.title} ${item.description} ${item.host}`.toLowerCase().includes(kw);
			if (!matched && item.labels_json) {
				const entries = Object.entries(item.labels_json);
				const sep = kw.includes('=') ? '=' : kw.includes(':') ? ':' : '';
				if (sep) {
					const idx = kw.indexOf(sep);
					const kPart = kw.slice(0, idx).trim();
					const vPart = kw.slice(idx + 1).trim();
					matched = entries.some(([k, v]) => {
						const kl = k.toLowerCase();
						const vl = String(v ?? '').toLowerCase();
						if (kPart && vPart) return kl === kPart && vl.includes(vPart);
						if (kPart) return kl === kPart;
						return kl.includes(kw) || vl.includes(kw);
					});
				} else {
					matched = entries.some(
						([k, v]) => k.toLowerCase().includes(kw) || String(v ?? '').toLowerCase().includes(kw)
					);
				}
			}
			if (!matched) return false;
		}
		for (const lv of selectedLabels.value) {
			const idx = lv.indexOf(':');
			if (idx <= 0) continue;
			if ((item.labels_json || {})[lv.slice(0, idx)] !== lv.slice(idx + 1)) return false;
		}
		return true;
	}

	function buildQueryParams(page = 1) {
		const params: Record<string, any> = { page, page_size: alertPageSize };
		if (focusedAlertId.value) {
			params.alert_id = focusedAlertId.value;
			return params;
		}
		if (focusedIncidentId.value) {
			params.incident = focusedIncidentId.value;
		} else {
			params.is_silenced = showSilenced.value;
			if (showSilenced.value && silencedRuleId.value) params.silenced_by_rule = silencedRuleId.value;
		}
		if (selectedHandlingStatuses.value.length > 0) {
			params.handling_status = selectedHandlingStatuses.value.join(',');
		} else if (!focusedIncidentId.value && !showClosed.value) {
			params.handling_status = 'unhandled,processing,observing';
		}
		if (selectedSeverities.value.length > 0) params.severity = selectedSeverities.value.join(',');
		if (selectedStatuses.value.length > 0) params.status = selectedStatuses.value.join(',');
		if (selectedIntegrationIds.value.length > 0) params.integration = selectedIntegrationIds.value.join(',');
		if (timeRange.value && timeRange.value.length === 2) {
			params.time_field = timeField.value;
			params.starts_from = timeRange.value[0].toISOString();
			params.ends_at = timeRange.value[1].toISOString();
		}
		if (onlyMine.value) params.mine = 'true';
		if (onlyFlapping.value) params.is_flapping = 'true';
		if (hostFilter.value.trim()) params.host = hostFilter.value.trim();
		if (searchText.value.trim()) params.search = searchText.value.trim();
		if (selectedLabels.value.length > 0) params.label = selectedLabels.value;
		return params;
	}

	function buildFacetParams() {
		return {
			include_closed: showClosed.value,
			only_silenced: showSilenced.value,
			...(showSilenced.value && silencedRuleId.value ? { silenced_by_rule: silencedRuleId.value } : {}),
			...(onlyMine.value ? { mine: 'true' } : {}),
			...(selectedSeverities.value.length > 0 ? { severity: selectedSeverities.value.join(',') } : {}),
			...(selectedStatuses.value.length > 0 ? { status: selectedStatuses.value.join(',') } : {}),
			...(selectedHandlingStatuses.value.length > 0
				? { handling_status: selectedHandlingStatuses.value.join(',') }
				: {}),
			...(selectedIntegrationIds.value.length > 0 ? { integration: selectedIntegrationIds.value.join(',') } : {}),
			...(hostFilter.value.trim() ? { host: hostFilter.value.trim() } : {}),
			...(searchText.value.trim() ? { search: searchText.value.trim() } : {}),
			...(timeRange.value && timeRange.value.length === 2
				? {
						time_field: timeField.value,
						starts_from: timeRange.value[0].toISOString(),
						ends_at: timeRange.value[1].toISOString(),
					}
				: {}),
		};
	}

	function clearRouteFocusQuery() {
		if (
			route.query.alert_id ||
			route.query.incident ||
			route.query.label ||
			route.query.host ||
			route.query.search ||
			route.query.status ||
			route.query.integration
		) {
			router.replace({ path: '/bubusentry/alerts' });
		}
	}

	function resetFilters() {
		activeSavedViewId.value = null;
		searchText.value = '';
		hostFilter.value = '';
		selectedSeverities.value = [];
		selectedStatuses.value = [];
		selectedHandlingStatuses.value = [];
		selectedIntegrationIds.value = [];
		timeField.value = 'last_fired_at';
		timeRange.value = null;
		selectedLabels.value = [];
		silencedRuleId.value = null;
		silencedRuleName.value = '';
		focusedAlertId.value = null;
		focusedIncidentId.value = null;
		focusedIncidentNo.value = '';
		checkedAlertIds.value = [];
		clearRouteFocusQuery();
		applyFilters();
	}

	function clearFocusedAlertFilter() {
		focusedAlertId.value = null;
		focusedIncidentId.value = null;
		focusedIncidentNo.value = '';
		clearRouteFocusQuery();
		applyFilters();
	}

	function switchToIncidentAlertsFilter() {
		if (!focusedIncidentId.value) return;
		focusedAlertId.value = null;
		router.replace({
			path: '/bubusentry/alerts',
			query: {
				incident: String(focusedIncidentId.value),
				...(focusedIncidentNo.value ? { incident_no: focusedIncidentNo.value } : {}),
			},
		});
		applyFilters();
	}

	function syncFocusFromRoute() {
		const rawAlertId = Number(route.query.alert_id);
		const rawIncId = Number(route.query.incident);
		focusedAlertId.value = rawAlertId > 0 ? rawAlertId : null;
		focusedIncidentId.value = rawIncId > 0 ? rawIncId : null;
		focusedIncidentNo.value = String(route.query.incident_no || '').trim();

		const rawLabel = route.query.label;
		const rawHost = String(route.query.host || '').trim();
		const rawSearch = String(route.query.search || '').trim();
		const rawStatus = String(route.query.status || '').trim();
		const rawIntegration = String(route.query.integration || '').trim();
		if (rawLabel || rawHost || rawSearch || rawStatus || rawIntegration) {
			activeSavedViewId.value = null;
			selectedLabels.value = rawLabel
				? Array.isArray(rawLabel)
					? rawLabel.map((v) => String(v || '').trim()).filter(Boolean)
					: [String(rawLabel).trim()].filter(Boolean)
				: [];
			hostFilter.value = rawHost;
			searchText.value = rawSearch;
			selectedStatuses.value = rawStatus
				? rawStatus
						.split(',')
						.map((s) => s.trim())
						.filter(Boolean)
				: [];
			selectedIntegrationIds.value = rawIntegration
				? rawIntegration
						.split(',')
						.map((v) => Number(v.trim()))
						.filter((n) => Number.isFinite(n) && n > 0)
				: [];
		}
	}

	function initFiltersFromMountQuery() {
		if (String(route.query.mine || '') === '1' || String(route.query.mine || '').toLowerCase() === 'true') {
			onlyMine.value = true;
		}
		if (String(route.query.silenced || '') === '1' || String(route.query.silenced || '').toLowerCase() === 'true') {
			showSilenced.value = true;
		}
		const rawIntegration = String(route.query.integration || '').trim();
		if (rawIntegration) {
			selectedIntegrationIds.value = rawIntegration
				.split(',')
				.map((v) => Number(v.trim()))
				.filter((n) => Number.isFinite(n) && n > 0);
		}
		const rawStart = String(route.query.starts_from || '').trim();
		const rawEnd = String(route.query.ends_at || '').trim();
		if (rawStart && rawEnd) {
			const d1 = new Date(rawStart);
			const d2 = new Date(rawEnd);
			if (!Number.isNaN(d1.getTime()) && !Number.isNaN(d2.getTime())) timeRange.value = [d1, d2];
		}
		const rawSilenceRule = Number(route.query.silenced_by_rule);
		if (rawSilenceRule > 0) {
			showSilenced.value = true;
			silencedRuleId.value = rawSilenceRule;
			silencedRuleName.value = String(
				route.query.silenced_rule_name || t('message.bubu.alerts.filters.ruleFallback', { id: rawSilenceRule })
			);
		}
	}

	const activeSavedViewId = ref<number | null>(null);
	let applyingSavedView = false;

	const savedFiltersSnapshot = computed(() => {
		const snap: Record<string, any> = {
			search: searchText.value.trim(),
			host: hostFilter.value.trim(),
			severities: [...selectedSeverities.value],
			statuses: [...selectedStatuses.value],
			handling_statuses: [...selectedHandlingStatuses.value],
			integration_ids: [...selectedIntegrationIds.value],
			labels: [...selectedLabels.value],
			show_silenced: showSilenced.value,
			only_flapping: onlyFlapping.value,
			show_closed: showClosed.value,
			only_mine: onlyMine.value,
			time_field: timeField.value,
		};
		if (timeRange.value && timeRange.value.length === 2) {
			snap.starts_from = timeRange.value[0].toISOString();
			snap.ends_at = timeRange.value[1].toISOString();
		}
		return snap;
	});

	watch(
		savedFiltersSnapshot,
		() => {
			checkedAlertIds.value = [];
			if (!applyingSavedView && activeSavedViewId.value !== null) {
				activeSavedViewId.value = null;
			}
		},
		{ flush: 'sync' }
	);

	function applySavedViewFilters(raw: Record<string, any>) {
		applyingSavedView = true;
		try {
			focusedAlertId.value = null;
			focusedIncidentId.value = null;
			focusedIncidentNo.value = '';
			silencedRuleId.value = null;
			silencedRuleName.value = '';
			const rawStart = typeof raw.starts_from === 'string' ? raw.starts_from.trim() : '';
			const rawEnd = typeof raw.ends_at === 'string' ? raw.ends_at.trim() : '';
			if (rawStart && rawEnd) {
				const d1 = new Date(rawStart);
				const d2 = new Date(rawEnd);
				timeRange.value = !Number.isNaN(d1.getTime()) && !Number.isNaN(d2.getTime()) && d1 <= d2 ? [d1, d2] : null;
			} else {
				timeRange.value = null;
			}
			searchText.value = typeof raw.search === 'string' ? raw.search : '';
			hostFilter.value = typeof raw.host === 'string' ? raw.host : '';
			selectedSeverities.value = Array.isArray(raw.severities) ? [...raw.severities] : [];
			selectedStatuses.value = Array.isArray(raw.statuses) ? [...raw.statuses] : [];
			selectedHandlingStatuses.value = Array.isArray(raw.handling_statuses) ? [...raw.handling_statuses] : [];
			selectedIntegrationIds.value = Array.isArray(raw.integration_ids)
				? raw.integration_ids.map((n: any) => Number(n)).filter((n: number) => Number.isFinite(n) && n > 0)
				: [];
			selectedLabels.value = Array.isArray(raw.labels) ? [...raw.labels] : [];
			showSilenced.value = Boolean(raw.show_silenced);
			onlyFlapping.value = Boolean(raw.only_flapping);
			showClosed.value = Boolean(raw.show_closed);
			onlyMine.value = Boolean(raw.only_mine);
			timeField.value = raw.time_field === 'first_fired_at' ? 'first_fired_at' : 'last_fired_at';
			checkedAlertIds.value = [];
		} finally {
			applyingSavedView = false;
		}
		applyFilters();
	}

	return {
		activeSavedViewId,
		savedFiltersSnapshot,
		applySavedViewFilters,
		searchText,
		hostFilter,
		selectedSeverities,
		selectedStatuses,
		selectedHandlingStatuses,
		integrationOptions,
		selectedIntegrationIds,
		timeField,
		timeRange,
		showSilenced,
		silencedRuleId,
		silencedRuleName,
		onlyFlapping,
		focusedAlertId,
		focusedIncidentId,
		focusedIncidentNo,
		showClosed,
		onlyMine,
		timeShortcuts,
		hasActiveFilters,
		statusOptions,
		handlingOptions,
		matchesLocalFilters,
		buildQueryParams,
		buildFacetParams,
		resetFilters,
		clearFocusedAlertFilter,
		switchToIncidentAlertsFilter,
		syncFocusFromRoute,
		initFiltersFromMountQuery,
	};
}
