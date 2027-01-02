<script setup lang="ts">
import { computed, nextTick, onActivated, onMounted, onUnmounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { ElNotification } from 'element-plus';
import {
	alertApi,
	type AlertActionLogItem,
	type AlertItem,
	type LabelFacetItem,
	type TagMetaItem,
} from '/@/api/bubusentry/alert';
import { integrationApi } from '/@/api/bubusentry/integration';
import FocusDetailDrawer from '/@/components/bubusentry/FocusDetailDrawer.vue';
import PipelineSimulatorDrawer from '/@/components/bubusentry/PipelineSimulatorDrawer.vue';
import SavedViewsBar from '/@/components/bubusentry/SavedViewsBar.vue';
import ShortcutHelpDialog from '/@/components/bubusentry/ShortcutHelpDialog.vue';
import { useWorkbenchShortcuts } from '/@/composables/useWorkbenchShortcuts';
import AlertActionDialogs from './AlertActionDialogs.vue';
import AlertDetailBody from './AlertDetailBody.vue';
import AlertFacetsSidebar from './AlertFacetsSidebar.vue';
import AlertFilterBar from './AlertFilterBar.vue';
import AlertStreamPane from './AlertStreamPane.vue';
import AlertTopBar from './AlertTopBar.vue';
import { useAlertActions } from './useAlertActions';
import { useAlertFilters } from './useAlertFilters';
import { buildAlertGroups, extractAvailableGroupKeys, useAlertFormatters } from './useAlertFormatters';
import { playAlertChime, useAlertStream, type AlertStreamEvent } from '/@/composables/useAlertStream';
import { useWorkspaceStore } from '/@/stores/workspace';
import type { AlertHandleActionCode } from '/@/api/bubusentry/workspace';
import { SEVERITY_META } from '/@/constants/bubusentry';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const caps = computed(() => workspaceStore.activeCapabilities);
const severityMeta: Record<string, { color: string; bg: string }> = SEVERITY_META;
const simulatorDrawerRef = ref<InstanceType<typeof PipelineSimulatorDrawer> | null>(null);
const filterBarRef = ref<InstanceType<typeof AlertFilterBar> | null>(null);
const shortcutHelpVisible = ref(false);

function isCommentRequired(action: AlertHandleActionCode): boolean {
	return caps.value.required_comment_actions.includes(action);
}

function canEditActionLog(row: AlertActionLogItem): boolean {
	if (!caps.value.can_handle) return false;
	if (caps.value.can_edit_action_comment) return true;
	if (caps.value.allow_author_edit_own_comment && row.actor && workspaceStore.currentUser?.id === row.actor) {
		return true;
	}
	return false;
}

const loading = ref(false);
const loadingMore = ref(false);
const alerts = ref<AlertItem[]>([]);
const total = ref(0);
const alertPage = ref(1);
const alertPageSize = 40;
const hasMoreAlerts = ref(false);
const facets = ref<LabelFacetItem[]>([]);
const tagMeta = ref<Record<string, TagMetaItem>>({});
const summary = ref({ total: 0, p0: 0, p1: 0, unhandled: 0, silenced: 0 });

const selectedAlert = ref<AlertItem | null>(null);
const streamPaneRef = ref<InstanceType<typeof AlertStreamPane> | null>(null);
const detailBodyRef = ref<InstanceType<typeof AlertDetailBody> | null>(null);
const detailDrawerVisible = ref(false);
const facetsCollapsed = ref(false);
const activeDetailTab = ref<'logs' | 'trace' | 'raw' | 'ai'>('logs');
const selectedLabels = ref<string[]>([]);
const checkedAlertIds = ref<number[]>([]);
const groupByKey = ref('');
const collapsedGroups = ref<Record<string, boolean>>({});
const soundEnabled = ref(true);

const selectedAlertIndex = computed(() =>
	selectedAlert.value ? alerts.value.findIndex((a) => a.id === selectedAlert.value?.id) : -1
);
const hasPrevAlert = computed(() => selectedAlertIndex.value > 0);
const hasNextAlert = computed(
	() => selectedAlertIndex.value >= 0 && selectedAlertIndex.value < alerts.value.length - 1
);
const alertDrawerPosition = computed(() =>
	selectedAlertIndex.value >= 0 ? `${selectedAlertIndex.value + 1} / ${alerts.value.length}` : ''
);

async function scrollAlertIntoView(alertId: number, behavior: ScrollBehavior = 'smooth') {
	await nextTick();
	streamPaneRef.value?.scrollAlertIntoView(alertId, behavior);
}

function openPrevAlert() {
	if (hasPrevAlert.value) {
		const target = alerts.value[selectedAlertIndex.value - 1];
		selectAlert(target);
		scrollAlertIntoView(target.id, 'auto');
	}
}

function openNextAlert() {
	if (hasNextAlert.value) {
		const target = alerts.value[selectedAlertIndex.value + 1];
		selectAlert(target);
		scrollAlertIntoView(target.id, 'auto');
	}
}

const actionLogs = ref<AlertActionLogItem[]>([]);
const rawEvents = ref<any[]>([]);
const detailLoading = ref(false);
const detailError = ref('');

function applyFilters() {
	fetchAlerts();
	fetchFacets();
}

const {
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
} = useAlertFilters({
	t,
	route,
	router,
	alertPageSize,
	checkedAlertIds,
	selectedLabels,
	applyFilters,
});

const checkedAlerts = computed(() => alerts.value.filter((a) => checkedAlertIds.value.includes(a.id)));
const hasCheckedClosedAlerts = computed(() => checkedAlerts.value.some((a) => a.handling_status === 'closed'));
const hasCheckedOpenAlerts = computed(() => checkedAlerts.value.some((a) => a.handling_status !== 'closed'));

const availableGroupKeys = computed(() => extractAvailableGroupKeys(facets.value, alerts.value));

const groupedAlerts = computed(() => buildAlertGroups(alerts.value, groupByKey.value, t));
const allVisibleChecked = computed(
	() => alerts.value.length > 0 && alerts.value.every((a) => checkedAlertIds.value.includes(a.id))
);
const someVisibleChecked = computed(() => checkedAlertIds.value.length > 0 && !allVisibleChecked.value);

function toggleCheckAllVisible(val: boolean | string | number) {
	checkedAlertIds.value = val ? alerts.value.map((a) => a.id) : [];
}

function toggleCheckAlert(alertId: number, val: boolean | string | number) {
	if (val) {
		if (!checkedAlertIds.value.includes(alertId)) checkedAlertIds.value = [...checkedAlertIds.value, alertId];
	} else {
		checkedAlertIds.value = checkedAlertIds.value.filter((id) => id !== alertId);
	}
}

function toggleGroupCollapse(bucketKey: string) {
	collapsedGroups.value[bucketKey] = !collapsedGroups.value[bucketKey];
}

const {
	getHandlingStatusLabel,
	getActionDialogTitle,
	getActionTypeLabel,
	getInhibitedSourceTooltip,
	resolveTagMeta,
	resolveTagStyle,
	formatFilterLabel,
} = useAlertFormatters({ t, tagMeta });

let facetsTimer: ReturnType<typeof setTimeout> | null = null;
function scheduleFacetsRefresh() {
	if (facetsTimer) clearTimeout(facetsTimer);
	facetsTimer = setTimeout(() => fetchFacets(), 400);
}

function handleStreamEvent(ev: AlertStreamEvent) {
	if (ev.type === 'alert.created' || ev.type === 'alert.updated' || ev.type === 'alert.resolved') {
		const incoming = ev.data?.alert as AlertItem | undefined;
		if (!incoming) return;
		if (
			ev.type === 'alert.created' &&
			!incoming.is_silenced &&
			incoming.handling_status === 'unhandled' &&
			(incoming.severity === 'P0' || incoming.severity === 'P1')
		) {
			if (soundEnabled.value) playAlertChime();
			ElNotification({
				title: `[${incoming.severity}] ${incoming.title}`,
				message: incoming.host
					? t('message.bubu.alerts.stream.notificationHost', { host: incoming.host })
					: incoming.integration_name,
				type: incoming.severity === 'P0' ? 'error' : 'warning',
				duration: 6000,
			});
		}
		const idx = alerts.value.findIndex((a) => a.id === incoming.id);
		if (matchesLocalFilters(incoming)) {
			if (idx >= 0) alerts.value.splice(idx, 1);
			else total.value += 1;
			alerts.value.unshift(incoming);
		} else if (idx >= 0) {
			alerts.value.splice(idx, 1);
			total.value = Math.max(0, total.value - 1);
		}
		if (selectedAlert.value?.id === incoming.id) {
			selectedAlert.value = incoming;
			loadAlertDetailTabs(incoming.id);
		}
		scheduleFacetsRefresh();
	} else if (ev.type === 'ai.diagnosis_updated') {
		const evAlertId = Number(ev.data?.alert_id || 0);
		const evIncidentId = Number(ev.data?.incident_id || 0);
		const evStatus = String(ev.data?.status || '');
		const evAdopted = Boolean(ev.data?.adopted);
		if (evStatus === 'succeeded' || evAdopted) {
			for (const item of alerts.value) {
				if ((evAlertId && item.id === evAlertId) || (evIncidentId && item.incident === evIncidentId)) {
					item.has_ai_diagnosis = true;
					if (evAdopted) item.has_ai_adopted = true;
				}
			}
			if (
				selectedAlert.value &&
				((evAlertId && selectedAlert.value.id === evAlertId) ||
					(evIncidentId && selectedAlert.value.incident === evIncidentId))
			) {
				selectedAlert.value.has_ai_diagnosis = true;
				if (evAdopted) selectedAlert.value.has_ai_adopted = true;
			}
		}
		if (
			selectedAlert.value &&
			((evAlertId && evAlertId === selectedAlert.value.id) ||
				(evIncidentId && selectedAlert.value.incident === evIncidentId))
		) {
			detailBodyRef.value?.refreshAiPanel();
		}
	} else if (
		ev.type === 'alerts.batch_closed' ||
		ev.type === 'alerts.batch_handled' ||
		ev.type === 'alerts.silenced' ||
		ev.type === 'alerts.unsilenced' ||
		ev.type === 'alerts.uninhibited' ||
		ev.type === 'alerts.labels_updated'
	) {
		fetchAlerts();
		scheduleFacetsRefresh();
		if (
			ev.type === 'alerts.batch_handled' &&
			selectedAlert.value &&
			Array.isArray(ev.data?.alert_ids) &&
			ev.data.alert_ids.includes(selectedAlert.value.id)
		) {
			loadAlertDetailTabs(selectedAlert.value.id);
		}
	}
}

function markAlertAiState(alertId: number, adopted: boolean) {
	const target = alerts.value.find((a) => a.id === alertId) || selectedAlert.value;
	const linkedIncidentId = target?.incident || null;
	for (const item of alerts.value) {
		if (item.id === alertId || (linkedIncidentId && item.incident === linkedIncidentId)) {
			item.has_ai_diagnosis = true;
			if (adopted) item.has_ai_adopted = true;
		}
	}
	if (selectedAlert.value && selectedAlert.value.id === alertId) {
		selectedAlert.value.has_ai_diagnosis = true;
		if (adopted) selectedAlert.value.has_ai_adopted = true;
	}
}

function handleAlertAiAdopted(alertId: number) {
	markAlertAiState(alertId, true);
	loadAlertDetailTabs(alertId);
}

const { status: streamStatus, transport: streamTransport, connect: connectStream, disconnect: disconnectStream } =
	useAlertStream({
		onEvent: handleStreamEvent,
		onReconnect: () => {
			fetchAlerts();
			fetchFacets();
		},
	});

const streamStatusLabel = computed(() => {
	switch (streamStatus.value) {
		case 'connected':
			return streamTransport.value === 'redis'
				? t('message.bubu.alerts.stream.connectedRedis')
				: t('message.bubu.alerts.stream.connected');
		case 'degraded':
			return t('message.bubu.alerts.stream.degraded');
		case 'connecting':
			return t('message.bubu.alerts.stream.connecting');
		case 'reconnecting':
			return t('message.bubu.alerts.stream.reconnecting');
		default:
			return t('message.bubu.alerts.stream.disconnected');
	}
});

async function fetchIntegrations() {
	try {
		const res = await integrationApi.list({ page_size: 200 });
		integrationOptions.value = res.results || [];
	} catch {
		integrationOptions.value = [];
	}
}

let listFetchGen = 0;
let facetsFetchGen = 0;
let detailFetchGen = 0;

async function fetchAlerts(append = false) {
	const isAppend = append === true;
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;

	let myGen = listFetchGen;
	if (isAppend) {
		if (loadingMore.value || !hasMoreAlerts.value) return;
		loadingMore.value = true;
	} else {
		listFetchGen += 1;
		myGen = listFetchGen;
		loading.value = true;
		loadingMore.value = false;
		alertPage.value = 1;
	}
	const targetPage = isAppend ? alertPage.value + 1 : 1;
	try {
		const res = await alertApi.list(buildQueryParams(targetPage));
		if (myGen !== listFetchGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		const rows = res.results || [];
		total.value = res.count || 0;
		if (isAppend) {
			const seen = new Set(alerts.value.map((a) => a.id));
			for (const item of rows) {
				if (!seen.has(item.id)) {
					alerts.value.push(item);
					seen.add(item.id);
				}
			}
			alertPage.value = targetPage;
		} else {
			alerts.value = rows;
			if (checkedAlertIds.value.length > 0) {
				const visibleIds = new Set(rows.map((a) => a.id));
				checkedAlertIds.value = checkedAlertIds.value.filter((id) => visibleIds.has(id));
			}
			if (selectedAlert.value) {
				const updated = alerts.value.find((a) => a.id === selectedAlert.value?.id);
				if (updated) {
					selectedAlert.value = updated;
				} else if (!detailDrawerVisible.value) {
					selectedAlert.value = null;
					actionLogs.value = [];
					rawEvents.value = [];
				}
			}
		}
		hasMoreAlerts.value = Boolean(res.next) && alerts.value.length < total.value;
	} finally {
		if (myGen === listFetchGen) {
			if (isAppend) loadingMore.value = false;
			else loading.value = false;
		}
	}
}

function onStreamScroll(event: Event) {
	const el = event.target as HTMLElement | null;
	if (!el || loading.value || loadingMore.value || !hasMoreAlerts.value) return;
	if (el.scrollHeight - el.scrollTop - el.clientHeight < 80) fetchAlerts(true);
}

async function fetchFacets() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	facetsFetchGen += 1;
	const myGen = facetsFetchGen;
	const res = await alertApi.labelFacets(buildFacetParams());
	if (myGen !== facetsFetchGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
	summary.value = {
		total: res.summary?.total || 0,
		p0: res.summary?.p0 || 0,
		p1: res.summary?.p1 || 0,
		unhandled: res.summary?.unhandled || 0,
		silenced: res.summary?.silenced || 0,
	};
	facets.value = res.facets || [];
	tagMeta.value = res.tag_meta || {};
}

function clearSilencedRuleFilter() {
	silencedRuleId.value = null;
	silencedRuleName.value = '';
	applyFilters();
}

async function loadAlertDetailTabs(alertId: number) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	detailFetchGen += 1;
	const myGen = detailFetchGen;
	actionLogs.value = [];
	rawEvents.value = [];
	detailError.value = '';
	detailLoading.value = true;
	try {
		const [logsSettled, rawSettled] = await Promise.allSettled([
			alertApi.actionLogs(alertId, { page_size: 30 }),
			alertApi.rawEvents(alertId, { page_size: 10 }),
		]);
		if (
			myGen !== detailFetchGen ||
			reqWsId !== workspaceStore.activeWorkspaceId ||
			selectedAlert.value?.id !== alertId
		) {
			return;
		}
		const errors: string[] = [];
		const translate = typeof t === 'function' ? t : (k: string) => k;
		if (logsSettled.status === 'fulfilled') actionLogs.value = logsSettled.value.results || [];
		else {
			actionLogs.value = [];
			errors.push(translate('message.bubu.alerts.detail.actionLogsLoadFailed'));
		}
		if (rawSettled.status === 'fulfilled') rawEvents.value = rawSettled.value.results || [];
		else {
			rawEvents.value = [];
			errors.push(translate('message.bubu.alerts.detail.rawEventsLoadFailed'));
		}
		detailError.value = errors.join(translate('message.bubu.alerts.detail.errorSeparator'));
	} finally {
		if (myGen === detailFetchGen) detailLoading.value = false;
	}
}

const {
	handleDialogVisible,
	handleSubmitting,
	handleTargetIds,
	handleForm,
	handleDialogTitle,
	editLogDialogVisible,
	editingLog,
	editLogComment,
	editLogSaving,
	quickSilenceVisible,
	quickSilenceForm,
	addLabelVisible,
	addLabelForm,
	attachIncidentVisible,
	openIncidents,
	attachTargetIncidentId,
	attachAlertIds,
	attachContextLabel,
	attachingIncident,
	mergeIncidentVisible,
	mergeIncidentSaving,
	mergeIncidentAlertIds,
	mergeIncidentForm,
	escalating,
	openHandleDialog,
	submitHandle,
	openEditLogDialog,
	submitEditLogComment,
	confirmBatchClose,
	openQuickSilence,
	submitQuickSilence,
	submitAddLabel,
	handleRemoveSingleLabel,
	openMergeToIncidentDialog,
	openMergeSelectedAlerts,
	submitMergeIncident,
	escalateAlertToIncident,
	openAttachIncidentDialog,
	submitAttachToIncident,
	handleFacetMenuCommand,
	triggerAlertShortcutAction,
} = useAlertActions({
	t,
	router,
	caps,
	alerts,
	selectedAlert,
	detailDrawerVisible,
	checkedAlertIds,
	actionLogs,
	selectedLabels,
	hostFilter,
	searchText,
	selectedSeverities,
	selectedIntegrationIds,
	timeField,
	timeRange,
	isCommentRequired,
	canEditActionLog,
	getHandlingStatusLabel,
	getActionDialogTitle,
	fetchAlerts,
	fetchFacets,
	loadAlertDetailTabs,
	scheduleFacetsRefresh,
});

function selectAlert(row: AlertItem) {
	selectedAlert.value = row;
	detailDrawerVisible.value = true;
	loadAlertDetailTabs(row.id);
}

function isLabelSelected(key: string, val: string): boolean {
	return selectedLabels.value.includes(`${key}:${val}`);
}

function toggleLabelFilter(labelStr: string) {
	const idx = selectedLabels.value.indexOf(labelStr);
	if (idx >= 0) selectedLabels.value.splice(idx, 1);
	else selectedLabels.value.push(labelStr);
	fetchAlerts();
}

function clearSelectedLabels() {
	if (selectedLabels.value.length === 0) return;
	selectedLabels.value = [];
	fetchAlerts();
}

function closeDrawerToFilteredList() {
	detailDrawerVisible.value = false;
}

function handleAlertDrawerClosed() {
	if (selectedAlert.value?.id) scrollAlertIntoView(selectedAlert.value.id, 'auto');
}

function filterByHost(host: string) {
	if (!host) return;
	hostFilter.value = host;
	fetchAlerts();
}

function jumpToTagManagement() {
	detailDrawerVisible.value = false;
	router.push({ path: '/bubusentry/enrichments', query: { tab: 'tags' } });
}

function jumpToIncident(incidentId: number) {
	detailDrawerVisible.value = false;
	router.push({ path: '/bubusentry/incidents', query: { incident_id: String(incidentId) } });
}

function jumpToRoutingConfig() {
	detailDrawerVisible.value = false;
	router.push({ path: '/bubusentry/routing' });
}

async function jumpToSourceAlert(sourceAlertId: number) {
	const existing = alerts.value.find((a) => a.id === sourceAlertId);
	if (existing) {
		selectAlert(existing);
		return;
	}
	focusedAlertId.value = sourceAlertId;
	focusedIncidentId.value = null;
	focusedIncidentNo.value = '';
	await fetchAlerts();
}

async function selectAlertFromQuery() {
	const targetId = focusedAlertId.value || Number(route.query.alert_id);
	if (!targetId) {
		if (focusedIncidentId.value && alerts.value.length > 0) {
			selectAlert(alerts.value[0]);
			await scrollAlertIntoView(alerts.value[0].id, 'smooth');
		}
		return;
	}
	const hit = alerts.value.find((a) => a.id === targetId);
	if (hit) {
		selectAlert(hit);
		await scrollAlertIntoView(hit.id, 'smooth');
	}
}

async function bootstrapWorkspace(wsId: number | null) {
	disconnectStream();
	listFetchGen += 1;
	facetsFetchGen += 1;
	detailFetchGen += 1;
	loading.value = false;
	loadingMore.value = false;
	detailLoading.value = false;
	detailError.value = '';
	alerts.value = [];
	total.value = 0;
	detailDrawerVisible.value = false;
	selectedAlert.value = null;
	checkedAlertIds.value = [];
	actionLogs.value = [];
	rawEvents.value = [];
	if (!wsId) return;
	syncFocusFromRoute();
	connectStream(wsId);
	await Promise.all([fetchIntegrations(), fetchAlerts(), fetchFacets()]);
	if (workspaceStore.activeWorkspaceId !== wsId) return;
	await selectAlertFromQuery();
}

const routeFilterSignature = computed(() =>
	[
		route.query.alert_id,
		route.query.incident,
		route.query.incident_no,
		route.query.label,
		route.query.host,
		route.query.search,
		route.query.status,
		route.query.integration,
	]
		.map((v) => (Array.isArray(v) ? v.join(',') : String(v || '')))
		.join('|')
);

watch(routeFilterSignature, async () => {
	if (route.path !== '/bubusentry/alerts' || !workspaceStore.activeWorkspaceId) return;
	syncFocusFromRoute();
	await fetchAlerts();
	await selectAlertFromQuery();
});

onActivated(async () => {
	if (routeFilterSignature.value.replace(/\|/g, '') && workspaceStore.activeWorkspaceId) {
		syncFocusFromRoute();
		await fetchAlerts();
		await selectAlertFromQuery();
	}
});

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		activeSavedViewId.value = null;
		selectedIntegrationIds.value = [];
		bootstrapWorkspace(wsId ?? null);
	}
);

useWorkbenchShortcuts({
	onFocusSearch: () => filterBarRef.value?.focusSearch?.(),
	onToggleHelp: () => (shortcutHelpVisible.value = !shortcutHelpVisible.value),
	isHelpOpen: () => shortcutHelpVisible.value,
	onAck: () => triggerAlertShortcutAction('process'),
	onResolve: () => triggerAlertShortcutAction('close'),
});

onMounted(async () => {
	initFiltersFromMountQuery();
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	const wsId = workspaceStore.activeWorkspace?.workspace_id ?? null;
	if (wsId) await bootstrapWorkspace(wsId);
});

onUnmounted(() => {
	if (facetsTimer) clearTimeout(facetsTimer);
	disconnectStream();
});
</script>

<template>
	<div class="console-page">
		<AlertTopBar
			v-model:sound-enabled="soundEnabled"
			v-model:only-mine="onlyMine"
			v-model:show-silenced="showSilenced"
			v-model:only-flapping="onlyFlapping"
			v-model:show-closed="showClosed"
			:stream-status="streamStatus"
			:stream-status-label="streamStatusLabel"
			:summary="summary"
			:can-batch-close="caps.can_batch_close"
			@toggle-only-mine="applyFilters()"
			@toggle-silenced="
				(val) => {
					if (!val) {
						silencedRuleId = null;
						silencedRuleName = '';
					}
					applyFilters();
				}
			"
			@toggle-flapping="fetchAlerts()"
			@toggle-closed="applyFilters()"
			@batch-close="confirmBatchClose"
			@refresh="applyFilters()"
			@open-shortcuts="shortcutHelpVisible = true"
		/>

		<SavedViewsBar
			v-model:active-view-id="activeSavedViewId"
			page-type="alerts"
			:can-manage-workspace="caps.can_configure"
			:current-filters="savedFiltersSnapshot"
			@apply="applySavedViewFilters"
			@clear="resetFilters"
		/>

		<AlertFilterBar
			ref="filterBarRef"
			v-model:search-text="searchText"
			v-model:host-filter="hostFilter"
			v-model:selected-integration-ids="selectedIntegrationIds"
			v-model:selected-severities="selectedSeverities"
			v-model:selected-statuses="selectedStatuses"
			v-model:selected-handling-statuses="selectedHandlingStatuses"
			v-model:time-field="timeField"
			v-model:time-range="timeRange"
			:integration-options="integrationOptions"
			:status-options="statusOptions"
			:handling-options="handlingOptions"
			:time-shortcuts="timeShortcuts"
			:has-active-filters="hasActiveFilters"
			:focused-alert-id="focusedAlertId"
			:focused-incident-id="focusedIncidentId"
			:focused-incident-no="focusedIncidentNo"
			:selected-labels="selectedLabels"
			:silenced-rule-id="silencedRuleId"
			:silenced-rule-name="silencedRuleName"
			:format-filter-label="formatFilterLabel"
			@apply="applyFilters()"
			@reset="resetFilters"
			@clear-focused="clearFocusedAlertFilter"
			@switch-incident-alerts="switchToIncidentAlertsFilter"
			@clear-silenced-rule="clearSilencedRuleFilter"
			@toggle-label="toggleLabelFilter"
		/>

		<div class="alerts-workbench" :class="{ 'facets-hidden': facetsCollapsed }">
			<AlertFacetsSidebar
				v-show="!facetsCollapsed"
				:facets="facets"
				:selected-labels="selectedLabels"
				@toggle-label="toggleLabelFilter"
				@manage-tags="jumpToTagManagement"
				@facet-command="handleFacetMenuCommand"
			/>

			<AlertStreamPane
				ref="streamPaneRef"
				v-model:group-by-key="groupByKey"
				:loading="loading"
				:loading-more="loadingMore"
				:has-more-alerts="hasMoreAlerts"
				:alerts="alerts"
				:total="total"
				:selected-alert="selectedAlert"
				:can-handle="caps.can_handle"
				:facets-collapsed="facetsCollapsed"
				:available-group-keys="availableGroupKeys"
				:grouped-alerts="groupedAlerts"
				:collapsed-groups="collapsedGroups"
				:checked-alert-ids="checkedAlertIds"
				:all-visible-checked="allVisibleChecked"
				:some-visible-checked="someVisibleChecked"
				:has-checked-open-alerts="hasCheckedOpenAlerts"
				:has-checked-closed-alerts="hasCheckedClosedAlerts"
				:get-handling-status-label="getHandlingStatusLabel"
				@toggle-facets="facetsCollapsed = !facetsCollapsed"
				@toggle-check-all="toggleCheckAllVisible"
				@toggle-check-alert="toggleCheckAlert"
				@clear-checked="checkedAlertIds = []"
				@open-handle="openHandleDialog"
				@merge-selected="openMergeSelectedAlerts"
				@merge-group="openMergeToIncidentDialog"
				@attach-alerts="openAttachIncidentDialog"
				@toggle-group="toggleGroupCollapse"
				@select-alert="selectAlert"
				@filter-host="filterByHost"
				@scroll="onStreamScroll"
				@load-more="fetchAlerts(true)"
			/>
		</div>

		<FocusDetailDrawer
			v-model="detailDrawerVisible"
			:loading="detailLoading"
			:has-prev="hasPrevAlert"
			:has-next="hasNextAlert"
			:position-text="alertDrawerPosition"
			@prev="openPrevAlert"
			@next="openNextAlert"
			@closed="handleAlertDrawerClosed"
		>
			<template #header>
				<div v-if="selectedAlert" class="detail-title-row">
					<span
						class="sev-badge"
						:style="{
							color: severityMeta[selectedAlert.severity]?.color,
							backgroundColor: severityMeta[selectedAlert.severity]?.bg,
						}"
					>
						{{ selectedAlert.severity }}
					</span>
					<span class="detail-drawer-title" :title="selectedAlert.title">{{ selectedAlert.title }}</span>
				</div>
			</template>

			<div v-if="!selectedAlert" class="empty-hint" style="margin-top: 80px">
				{{ t('message.bubu.alerts.detail.selectPrompt') }}
			</div>
			<AlertDetailBody
				v-else
				ref="detailBodyRef"
				v-model:active-detail-tab="activeDetailTab"
				:selected-alert="selectedAlert"
				:loading="loading"
				:total="total"
				:can-handle="caps.can_handle"
				:can-configure="caps.can_configure"
				:can-manage-labels="caps.can_manage_labels"
				:checked-alert-ids="checkedAlertIds"
				:has-checked-open-alerts="hasCheckedOpenAlerts"
				:has-checked-closed-alerts="hasCheckedClosedAlerts"
				:escalating="escalating"
				:selected-labels="selectedLabels"
				:detail-error="detailError"
				:action-logs="actionLogs"
				:raw-events="rawEvents"
				:can-edit-action-log="canEditActionLog"
				:get-action-type-label="getActionTypeLabel"
				:get-inhibited-source-tooltip="getInhibitedSourceTooltip"
				:resolve-tag-meta="resolveTagMeta"
				:resolve-tag-style="resolveTagStyle"
				:is-label-selected="isLabelSelected"
				@jump-incident="jumpToIncident"
				@jump-routing="jumpToRoutingConfig"
				@jump-source-alert="jumpToSourceAlert"
				@open-handle="openHandleDialog"
				@escalate="escalateAlertToIncident"
				@open-attach="openAttachIncidentDialog()"
				@open-quick-silence="openQuickSilence"
				@open-add-label="addLabelVisible = true"
				@simulate-alert="(al) => simulatorDrawerRef?.openForAlert(al)"
				@toggle-label="toggleLabelFilter"
				@remove-label="handleRemoveSingleLabel"
				@close-to-filtered="closeDrawerToFilteredList"
				@clear-labels="clearSelectedLabels"
				@retry-detail="selectedAlert && loadAlertDetailTabs(selectedAlert.id)"
				@edit-log="openEditLogDialog"
				@ai-diagnosed="(id) => markAlertAiState(id, false)"
				@ai-adopted="handleAlertAiAdopted"
			/>
		</FocusDetailDrawer>

		<AlertActionDialogs
			v-model:handle-dialog-visible="handleDialogVisible"
			v-model:edit-log-dialog-visible="editLogDialogVisible"
			v-model:edit-log-comment="editLogComment"
			v-model:quick-silence-visible="quickSilenceVisible"
			v-model:add-label-visible="addLabelVisible"
			v-model:merge-incident-visible="mergeIncidentVisible"
			v-model:attach-incident-visible="attachIncidentVisible"
			v-model:attach-target-incident-id="attachTargetIncidentId"
			:selected-alert="selectedAlert"
			:min-comment-length="caps.min_comment_length"
			:is-comment-required="isCommentRequired"
			:get-action-type-label="getActionTypeLabel"
			:handle-dialog-title="handleDialogTitle"
			:handle-target-ids="handleTargetIds"
			:handle-form="handleForm"
			:handle-submitting="handleSubmitting"
			:editing-log="editingLog"
			:edit-log-saving="editLogSaving"
			:quick-silence-form="quickSilenceForm"
			:add-label-form="addLabelForm"
			:merge-incident-saving="mergeIncidentSaving"
			:merge-incident-alert-ids="mergeIncidentAlertIds"
			:merge-incident-form="mergeIncidentForm"
			:open-incidents="openIncidents"
			:attach-alert-ids="attachAlertIds"
			:attach-context-label="attachContextLabel"
			:attaching-incident="attachingIncident"
			@submit-handle="submitHandle()"
			@submit-edit-log="submitEditLogComment"
			@submit-quick-silence="submitQuickSilence"
			@submit-add-label="submitAddLabel"
			@submit-merge-incident="submitMergeIncident"
			@submit-attach-incident="submitAttachToIncident"
		/>

		<PipelineSimulatorDrawer ref="simulatorDrawerRef" />
		<ShortcutHelpDialog v-model="shortcutHelpVisible" mode="alerts" />
	</div>
</template>

<style scoped lang="scss">
.console-page {
	padding: var(--ah-space-4, 16px);
	background: var(--ah-bg, #f6f7f9);
	height: calc(100vh - 84px);
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-3, 12px);
}
.alerts-workbench {
	flex: 1;
	min-height: 0;
	display: grid;
	grid-template-columns: 248px minmax(0, 1fr);
	gap: var(--ah-space-3, 12px);
}
.alerts-workbench.facets-hidden {
	grid-template-columns: minmax(0, 1fr);
}
.detail-title-row {
	display: flex;
	align-items: center;
	gap: 8px;
}
.sev-badge {
	font-size: 11px;
	font-weight: 700;
	padding: 1px 6px;
	border-radius: 4px;
	flex-shrink: 0;
}
.detail-drawer-title {
	font-size: 14.5px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
	min-width: 0;
}
.empty-hint {
	text-align: center;
	color: #9ca3af;
	font-size: 13px;
	padding: 24px 12px;
}
@media (max-width: 960px) {
	.alerts-workbench {
		grid-template-columns: minmax(0, 1fr);
	}
}
@media (max-width: 768px) {
	.console-page {
		padding: var(--ah-space-2, 8px);
		height: auto;
		min-height: calc(100vh - 84px);
	}
}
</style>
