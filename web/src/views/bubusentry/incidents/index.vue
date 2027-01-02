<script setup lang="ts">
import { computed, nextTick, onActivated, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import {
	incidentApi,
	type IncidentCardReceiptItem,
	type IncidentItem,
	type IncidentMySummary,
	type IncidentStatus,
	type IncidentTimelineItem,
	type IncidentTopologySummary,
	type IncidentWarRoomItem,
} from '/@/api/bubusentry/incident';
import { notificationApi, type NotificationChannelItem } from '/@/api/bubusentry/oncall';
import {
	insightApi,
	type CorrelatedChangeItem,
	type SimilarIncidentItem,
} from '/@/api/bubusentry/insights';
import type { AlertItem } from '/@/api/bubusentry/alert';
import { workspaceApi, type TeamItem, type WorkspaceMemberItem } from '/@/api/bubusentry/workspace';
import FocusDetailDrawer from '/@/components/bubusentry/FocusDetailDrawer.vue';
import SavedViewsBar from '/@/components/bubusentry/SavedViewsBar.vue';
import ShortcutHelpDialog from '/@/components/bubusentry/ShortcutHelpDialog.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import IncidentActionDialogs from './IncidentActionDialogs.vue';
import IncidentDetailBody from './IncidentDetailBody.vue';
import IncidentListPane from './IncidentListPane.vue';
import IncidentScopeBar, { type IncidentScope } from './IncidentScopeBar.vue';
import IncidentStatusPublishDialog from './IncidentStatusPublishDialog.vue';
import {
	applyIncidentSavedFilters,
	buildIncidentListParams,
	buildIncidentSavedFilters,
	fetchAllWorkspacePages,
	getIncidentStreamBadge,
	useIncidentActions,
} from './useIncidentActions';
import { useIncidentStatusPublish } from './useIncidentStatusPublish';
import { useIncidentWarroom } from './useIncidentWarroom';
import { playAlertChime, useAlertStream, type AlertStreamEvent } from '/@/composables/useAlertStream';
import { useWorkbenchShortcuts } from '/@/composables/useWorkbenchShortcuts';
import { SEVERITY_COLORS } from '/@/constants/bubusentry';
import { formatDateTime } from '/@/utils/bubusentryFormat';
import { useWorkspaceStore } from '/@/stores/workspace';
import { Local } from '/@/utils/storage';
import { incidentStatusLabel } from '/@/utils/bubuDomainI18n';

const INCIDENT_SCOPE_STORAGE_KEY = 'bubusentry_incident_scope';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const caps = computed(() => workspaceStore.activeCapabilities);
const currentUserId = computed(() => workspaceStore.currentUser?.id ?? null);

const loading = ref(false);
const loadingMore = ref(false);
const incidents = ref<IncidentItem[]>([]);
const totalCount = ref(0);
const incidentPage = ref(1);
const incidentPageSize = 30;
const hasMoreIncidents = ref(false);
const selectedIds = ref<number[]>([]);
const activeIncident = ref<IncidentItem | null>(null);
const listPaneRef = ref<InstanceType<typeof IncidentListPane> | null>(null);
const detailBodyRef = ref<InstanceType<typeof IncidentDetailBody> | null>(null);
const searchInputRef = ref<InstanceType<typeof TableSearchInput> | null>(null);
const detailDrawerVisible = ref(false);
const shortcutHelpVisible = ref(false);
const activeSavedViewId = ref<number | null>(null);

const activeIncidentIndex = computed(() =>
	activeIncident.value ? incidents.value.findIndex((i) => i.id === activeIncident.value?.id) : -1
);
const hasPrevIncident = computed(() => activeIncidentIndex.value > 0);
const hasNextIncident = computed(
	() => activeIncidentIndex.value >= 0 && activeIncidentIndex.value < incidents.value.length - 1
);
const incidentDrawerPosition = computed(() =>
	activeIncidentIndex.value >= 0 ? `${activeIncidentIndex.value + 1} / ${incidents.value.length}` : ''
);

async function scrollIncidentIntoView(incId: number, behavior: ScrollBehavior = 'smooth') {
	await nextTick();
	listPaneRef.value?.scrollIncidentIntoView(incId, behavior);
}

function openPrevIncident() {
	if (hasPrevIncident.value) {
		const target = incidents.value[activeIncidentIndex.value - 1];
		selectIncident(target);
		scrollIncidentIntoView(target.id, 'auto');
	}
}

function openNextIncident() {
	if (hasNextIncident.value) {
		const target = incidents.value[activeIncidentIndex.value + 1];
		selectIncident(target);
		scrollIncidentIntoView(target.id, 'auto');
	}
}

function handleIncidentDrawerClosed() {
	if (route.query.incident_id) {
		const nextQuery = { ...route.query };
		delete nextQuery.incident_id;
		router.replace({ path: '/bubusentry/incidents', query: nextQuery });
	}
	if (activeIncident.value?.id) {
		scrollIncidentIntoView(activeIncident.value.id, 'auto');
	}
}

const detailTab = ref<'timeline' | 'alerts' | 'topology' | 'changes' | 'similar' | 'labels' | 'warroom'>('timeline');
const timelines = ref<IncidentTimelineItem[]>([]);
const linkedAlerts = ref<AlertItem[]>([]);
const correlatedChanges = ref<CorrelatedChangeItem[]>([]);
const incidentTopology = ref<IncidentTopologySummary | null>(null);
const incidentWarRoom = ref<IncidentWarRoomItem | null>(null);
const incidentCardReceipts = ref<IncidentCardReceiptItem[]>([]);
const imChannels = ref<NotificationChannelItem[]>([]);
const changeWindowBefore = ref<number>(30);
const changeWindowAfter = ref<number>(15);
const similarIncidents = ref<SimilarIncidentItem[]>([]);
const detailLoading = ref(false);
const soundEnabled = ref(false);
const members = ref<WorkspaceMemberItem[]>([]);
const teams = ref<TeamItem[]>([]);

const sevColor: Record<string, string> = SEVERITY_COLORS;
const statusTagType: Record<IncidentStatus, 'danger' | 'warning' | 'success'> = {
	triggered: 'danger',
	acknowledged: 'warning',
	resolved: 'success',
};
const formatTime = (val?: string | null) => formatDateTime(val);

const savedScope = Local.get(INCIDENT_SCOPE_STORAGE_KEY) as IncidentScope | null;
const initialScope: IncidentScope =
	savedScope && ['mine', 'my_teams', 'unclaimed', 'all'].includes(savedScope) ? savedScope : 'all';

const filters = reactive({
	scope: initialScope as IncidentScope,
	status: 'triggered,acknowledged',
	severity: '',
	search: '',
	only_warroom: false,
	team: null as number | null,
	assignee: null as number | null,
});

const mySummary = ref<IncidentMySummary>({
	mine_open: 0,
	mine_triggered: 0,
	mine_alert_count: 0,
	my_teams_open: 0,
	unclaimed_open: 0,
	all_open: 0,
	top_my_incidents: [],
});

async function fetchMySummary() {
	try {
		mySummary.value = await incidentApi.mySummary();
	} catch {
		// keep previous counts on transient network error
	}
}

function setScope(nextScope: IncidentScope) {
	filters.scope = nextScope;
	Local.set(INCIDENT_SCOPE_STORAGE_KEY, nextScope);
	if (nextScope === 'unclaimed' && filters.status === 'resolved') {
		filters.status = 'triggered,acknowledged';
	}
	fetchIncidents();
}

const { status: streamStatus, connect: connectStream } = useAlertStream({
	onEvent(event: AlertStreamEvent) {
		if (event.type === 'ai.diagnosis_updated') {
			const evIncidentId = Number(event.data?.incident_id || 0);
			const evStatus = String(event.data?.status || '');
			const evAdopted = Boolean(event.data?.adopted);
			if (evIncidentId && (evStatus === 'succeeded' || evAdopted)) {
				markIncidentAiState(evIncidentId, evAdopted);
			}
			if (activeIncident.value && evIncidentId === activeIncident.value.id) {
				detailBodyRef.value?.refreshAiPanel();
				if (evAdopted) loadDetail(activeIncident.value.id);
			}
			return;
		}
		if (!event.type.startsWith('incident.')) return;
		if (event.type === 'incident.created' && soundEnabled.value) {
			playAlertChime();
		}
		fetchIncidents(true);
		fetchMySummary();
		if (activeIncident.value && Number(event.data?.id) === activeIncident.value.id) {
			loadDetail(activeIncident.value.id);
		}
	},
	onReconnect() {
		fetchIncidents(true);
		fetchMySummary();
	},
});

const streamBadge = computed(() => getIncidentStreamBadge(streamStatus.value, t));

let listFetchSeq = 0;
let metaFetchSeq = 0;

async function fetchIncidents(silent = false, append = false) {
	const isSilent = silent === true;
	const isAppend = append === true;
	if (isAppend) {
		if (loadingMore.value || !hasMoreIncidents.value) return;
		loadingMore.value = true;
	} else {
		loadingMore.value = false;
		if (!isSilent) loading.value = true;
		incidentPage.value = 1;
	}
	const reqWsId = workspaceStore.activeWorkspaceId;
	const mySeq = isAppend ? listFetchSeq : ++listFetchSeq;
	const targetPage = isAppend ? incidentPage.value + 1 : 1;
	try {
		const res = await incidentApi.list(buildIncidentListParams(filters, targetPage, incidentPageSize));
		if (mySeq !== listFetchSeq || reqWsId !== workspaceStore.activeWorkspaceId) return;
		if (!isAppend) fetchMySummary();
		const rows = res.results || [];
		totalCount.value = res.count || 0;

		if (isAppend) {
			const seen = new Set(incidents.value.map((i) => i.id));
			for (const item of rows) {
				if (!seen.has(item.id)) {
					incidents.value.push(item);
					seen.add(item.id);
				}
			}
			incidentPage.value = targetPage;
		} else {
			incidents.value = rows;
			const visibleIds = new Set(rows.map((i) => i.id));
			selectedIds.value = selectedIds.value.filter((id) => visibleIds.has(id));
			if (activeIncident.value) {
				const updated = incidents.value.find((i) => i.id === activeIncident.value?.id);
				if (updated) {
					activeIncident.value = updated;
				} else if (!detailDrawerVisible.value) {
					activeIncident.value = null;
				}
			}
		}
		hasMoreIncidents.value = Boolean(res.next) && incidents.value.length < totalCount.value;
	} finally {
		if (mySeq === listFetchSeq) {
			loadingMore.value = false;
			if (!isAppend) loading.value = false;
		}
	}
}

function onIncidentListScroll(event: Event) {
	const el = event.target as HTMLElement | null;
	if (!el || loading.value || loadingMore.value || !hasMoreIncidents.value) return;
	if (el.scrollHeight - el.scrollTop - el.clientHeight < 80) {
		fetchIncidents(true, true);
	}
}

async function fetchWorkspaceMeta() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	const myMetaSeq = ++metaFetchSeq;
	const [allMembers, allTeams, cfgRes] = await Promise.all([
		fetchAllWorkspacePages((page) => workspaceApi.listMembers(wsId, { page })),
		fetchAllWorkspacePages((page) => workspaceApi.listTeams(wsId, { page })),
		insightApi.getConfig().catch(() => null),
	]);
	if (myMetaSeq !== metaFetchSeq || wsId !== workspaceStore.activeWorkspaceId) return;
	members.value = allMembers;
	teams.value = allTeams;
	if (cfgRes) {
		changeWindowBefore.value = cfgRes.change_window_before_minutes || 30;
		changeWindowAfter.value = cfgRes.change_window_after_minutes || 15;
	}
}

async function reloadCorrelatedChanges(incidentId: number, customBefore?: number) {
	const params: Record<string, any> = {};
	if (customBefore !== undefined) {
		params.window_before = customBefore;
		changeWindowBefore.value = customBefore;
	}
	const cRes = await insightApi.correlatedChanges(incidentId, params);
	correlatedChanges.value = cRes.results || [];
	changeWindowBefore.value = cRes.window_before_minutes;
	changeWindowAfter.value = cRes.window_after_minutes;
}

async function loadDetail(incidentId: number) {
	detailLoading.value = true;
	try {
		const [tRes, aRes, cRes, sRes, topoRes, wrRes] = await Promise.all([
			incidentApi.timelines(incidentId, { page_size: 100 }),
			incidentApi.linkedAlerts(incidentId, { page_size: 100 }),
			insightApi.correlatedChanges(incidentId).catch(() => null),
			insightApi.similarIncidents(incidentId).catch(() => null),
			incidentApi.topology(incidentId).catch(() => null),
			incidentApi.getWarRoom(incidentId).catch(() => null),
		]);
		timelines.value = tRes.results || [];
		linkedAlerts.value = aRes.results || [];
		correlatedChanges.value = cRes?.results || [];
		if (cRes) {
			changeWindowBefore.value = cRes.window_before_minutes;
			changeWindowAfter.value = cRes.window_after_minutes;
		}
		similarIncidents.value = sRes?.results || [];
		incidentTopology.value = topoRes;
		incidentWarRoom.value = wrRes?.warroom || null;
		incidentCardReceipts.value = wrRes?.card_receipts || [];
		warroomLastReply.value = '';
		if (imChannels.value.length === 0) {
			notificationApi
				.listChannels({ page_size: 100 })
				.then((r) => {
					imChannels.value = r.results || [];
				})
				.catch(() => {});
		}
	} finally {
		detailLoading.value = false;
	}
}

const {
	warroomCreating,
	warroomNotifying,
	cardSyncing,
	warroomChannelId,
	warroomCmdInput,
	warroomCmdSending,
	warroomLastReply,
	warroomEligibleChannels,
	warroomChannelOptionLabel,
	isWarRoomUnbound,
	handleRecoverWarRoom,
	handleCreateWarRoom,
	handleNotifyWarRoom,
	handleArchiveWarRoom,
	handleSendWarRoomCmd,
	handleSyncWarRoomCards,
} = useIncidentWarroom({
	t,
	activeIncident,
	incidentWarRoom,
	incidentCardReceipts,
	imChannels,
	loadDetail,
	fetchIncidents,
});

const {
	statusPublishVisible,
	statusPages,
	statusPageComps,
	polishingDraft,
	publishingStatus,
	statusPublishForm,
	openStatusPublishDialog,
	loadStatusPageComps,
	handleAiPolishStatusDraft,
	submitStatusPublish,
} = useIncidentStatusPublish({ t, activeIncident });

const {
	commentInput,
	commentSubmitting,
	postmortemGenerating,
	resolveVisible,
	resolveMode,
	resolveForm,
	reassignVisible,
	reassignMode,
	reassignForm,
	createVisible,
	createForm,
	snoozeVisible,
	snoozeMode,
	snoozeForm,
	mergeVisible,
	mergeForm,
	editIncVisible,
	editIncSaving,
	editIncForm,
	editTimelineVisible,
	editTimelineSaving,
	editTimelineContent,
	expandedTimelineIds,
	formatTimelineEventType,
	isAiAdoptedTimeline,
	isMarkdownTimeline,
	isLongTimeline,
	toggleExpandTimeline,
	openEditIncident,
	submitEditIncident,
	recordChangeAsClue,
	openOrGeneratePostmortem,
	handleAck,
	openReassign,
	openBatchReassign,
	submitReassign,
	openResolve,
	quickOpenResolve,
	submitResolve,
	batchAck,
	submitComment,
	canEditTimeline,
	openEditTimelineDialog,
	submitEditTimeline,
	openCreateIncident,
	submitCreateIncident,
	openSnooze,
	submitSnooze,
	handleWake,
	handleUnack,
	handleReopen,
	openMergeDialog,
	submitMerge,
	handleIncidentTitleApplied,
	markIncidentAiState,
	handleIncidentAiAdopted,
	triggerIncidentShortcutAction,
} = useIncidentActions({
	t,
	router,
	caps,
	currentUserId,
	incidents,
	selectedIds,
	activeIncident,
	detailDrawerVisible,
	detailTab,
	timelines,
	teams,
	fetchIncidents,
	loadDetail,
});

const savedFiltersSnapshot = computed(() => buildIncidentSavedFilters(filters));
let applyingSavedView = false;

function applySavedViewFilters(raw: Record<string, any>) {
	applyingSavedView = true;
	try {
		Local.set(INCIDENT_SCOPE_STORAGE_KEY, applyIncidentSavedFilters(filters, raw));
		selectedIds.value = [];
	} finally {
		applyingSavedView = false;
	}
	fetchIncidents();
}

watch(
	savedFiltersSnapshot,
	() => {
		selectedIds.value = [];
		if (!applyingSavedView && activeSavedViewId.value !== null) activeSavedViewId.value = null;
	},
	{ flush: 'sync' }
);

useWorkbenchShortcuts({
	onFocusSearch: () => searchInputRef.value?.focus?.(),
	onToggleHelp: () => (shortcutHelpVisible.value = !shortcutHelpVisible.value),
	isHelpOpen: () => shortcutHelpVisible.value,
	onAck: () => triggerIncidentShortcutAction('ack'),
	onResolve: () => triggerIncidentShortcutAction('resolve'),
	onSnooze: () => triggerIncidentShortcutAction('snooze'),
});

function focusWarRoomTab() {
	detailTab.value = 'warroom';
	nextTick(() => detailBodyRef.value?.scrollTabsIntoView());
}

function openIncidentWarRoom(inc: IncidentItem) {
	if (activeIncident.value?.id !== inc.id || !detailDrawerVisible.value) {
		selectIncident(inc);
	}
	focusWarRoomTab();
}

function jumpToSimilarIncident(incId: number) {
	const existing = incidents.value.find((x) => x.id === incId);
	if (existing) {
		selectIncident(existing);
		scrollIncidentIntoView(existing.id, 'smooth');
		detailTab.value = 'timeline';
	} else {
		detailTab.value = 'timeline';
		router.replace({
			path: '/bubusentry/incidents',
			query: { ...route.query, incident_id: String(incId) },
		});
	}
}

function selectIncident(inc: IncidentItem) {
	activeIncident.value = inc;
	detailDrawerVisible.value = true;
	loadDetail(inc.id);
}

function toggleSelect(id: number, checked: boolean) {
	if (checked) {
		if (!selectedIds.value.includes(id)) selectedIds.value.push(id);
	} else {
		selectedIds.value = selectedIds.value.filter((x) => x !== id);
	}
}

function jumpToAlert(alertId: number) {
	const query: Record<string, string> = { alert_id: String(alertId) };
	if (activeIncident.value) {
		query.incident = String(activeIncident.value.id);
		if (activeIncident.value.incident_no) query.incident_no = activeIncident.value.incident_no;
	}
	detailDrawerVisible.value = false;
	router.push({ path: '/bubusentry/alerts', query });
}

async function selectIncidentFromQuery() {
	const rawScope = String(route.query.scope || '').trim() as IncidentScope;
	if (rawScope && ['mine', 'my_teams', 'unclaimed', 'all'].includes(rawScope) && filters.scope !== rawScope) {
		filters.scope = rawScope;
		Local.set(INCIDENT_SCOPE_STORAGE_KEY, rawScope);
		await fetchIncidents();
	}
	const rawId = Number(route.query.incident_id);
	if (!rawId) return;
	let hit = incidents.value.find((i) => i.id === rawId);
	if (!hit && (filters.scope !== 'all' || filters.status !== '')) {
		filters.scope = 'all';
		filters.status = '';
		await fetchIncidents();
		hit = incidents.value.find((i) => i.id === rawId);
	}
	if (hit) {
		activeIncident.value = hit;
		detailDrawerVisible.value = true;
		await scrollIncidentIntoView(hit.id, 'smooth');
		await loadDetail(hit.id);
	} else {
		try {
			const fetched = await incidentApi.get(rawId);
			if (fetched) {
				if (!incidents.value.some((i) => i.id === fetched.id)) {
					incidents.value = [fetched, ...incidents.value];
				}
				activeIncident.value = fetched;
				detailDrawerVisible.value = true;
				await scrollIncidentIntoView(fetched.id, 'smooth');
				await loadDetail(fetched.id);
			}
		} catch {
			// Ignore unreachable / deleted incident ID
		}
	}
}

watch(
	() => [route.query.incident_id, route.query.scope],
	async ([incId, sc]) => {
		if (route.path !== '/bubusentry/incidents') return;
		if (!incId && !sc) return;
		if (!workspaceStore.activeWorkspaceId) return;
		await selectIncidentFromQuery();
	}
);

onActivated(async () => {
	if ((route.query.incident_id || route.query.scope) && workspaceStore.activeWorkspaceId) {
		await selectIncidentFromQuery();
	}
});

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		listFetchSeq += 1;
		metaFetchSeq += 1;
		filters.team = null;
		filters.assignee = null;
		detailDrawerVisible.value = false;
		activeIncident.value = null;
		activeSavedViewId.value = null;
		incidentWarRoom.value = null;
		incidentCardReceipts.value = [];
		selectedIds.value = [];
		if (wsId) {
			connectStream(wsId);
			fetchWorkspaceMeta();
			fetchIncidents();
		}
	}
);

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	if (workspaceStore.activeWorkspaceId) {
		connectStream(workspaceStore.activeWorkspaceId);
		await Promise.all([fetchWorkspaceMeta(), fetchIncidents()]);
		await selectIncidentFromQuery();
	}
});
</script>

<template>
	<div class="incident-console">
		<header class="console-bar">
			<div class="bar-left">
				<h2 class="console-title">{{ t('message.bubu.incidents.header.title') }}</h2>
				<span class="stream-pill">
					<span class="dot" :class="streamBadge.cls" />
					{{ streamBadge.text }}
				</span>
				<span class="count-chip">{{ t('message.bubu.incidents.header.totalCount', { count: totalCount }) }}</span>
			</div>
			<div class="bar-filters">
				<el-select v-model="filters.status" style="width: 165px" @change="fetchIncidents()">
					<el-option :label="t('message.bubu.incidents.header.statusActive')" value="triggered,acknowledged" />
					<el-option :label="t('message.bubu.incidents.header.statusTriggeredOnly')" value="triggered" />
					<el-option :label="t('message.bubu.incidents.header.statusAckedOnly')" value="acknowledged" />
					<el-option :label="t('message.bubu.incidents.header.statusResolved')" value="resolved" />
					<el-option :label="t('message.bubu.incidents.header.statusAll')" value="" />
				</el-select>
				<el-select
					v-model="filters.severity"
					clearable
					:placeholder="t('message.bubu.incidents.header.severityPlaceholder')"
					style="width: 105px"
					@change="fetchIncidents()"
				>
					<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="s" :value="s" />
				</el-select>
				<TableSearchInput
					ref="searchInputRef"
					v-model="filters.search"
					:placeholder="t('message.bubu.incidents.header.searchPlaceholder')"
					width="210px"
					@search="fetchIncidents()"
				/>
				<el-checkbox v-model="filters.only_warroom" border class="warroom-filter-check" @change="fetchIncidents()">
					{{ t('message.bubu.incidents.header.warroomOnly') }}
				</el-checkbox>
				<el-switch
					v-model="soundEnabled"
					inline-prompt
					:active-text="t('message.bubu.incidents.header.soundOn')"
					:inactive-text="t('message.bubu.incidents.header.soundOff')"
				/>
				<el-button v-if="caps.can_handle" type="primary" @click="openCreateIncident">
					{{ t('message.bubu.incidents.header.newIncident') }}
				</el-button>
				<el-button @click="fetchIncidents()">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
				<el-tooltip :content="t('message.bubu.workbench.shortcuts.entryTooltip')" placement="bottom">
					<el-button plain class="shortcut-trigger-btn" @click="shortcutHelpVisible = true">
						<kbd class="kbd-chip">?</kbd>
						<span>{{ t('message.bubu.workbench.shortcuts.entryBtn') }}</span>
					</el-button>
				</el-tooltip>
			</div>
		</header>

		<SavedViewsBar
			v-model:active-view-id="activeSavedViewId"
			page-type="incidents"
			:can-manage-workspace="caps.can_configure"
			:current-filters="savedFiltersSnapshot"
			@apply="applySavedViewFilters"
			@clear="applySavedViewFilters({})"
		/>

		<IncidentScopeBar
			:scope="filters.scope"
			:my-summary="mySummary"
			:can-handle="caps.can_handle"
			:selected-ids="selectedIds"
			:incidents="incidents"
			@set-scope="setScope"
			@view-related-alerts="router.push({ path: '/bubusentry/alerts', query: { mine: '1' } })"
			@batch-ack="batchAck"
			@batch-snooze="openSnooze('batch')"
			@batch-reassign="openBatchReassign"
			@batch-resolve="openResolve('batch')"
			@batch-merge="openMergeDialog"
			@clear-selection="selectedIds = []"
		/>

		<IncidentListPane
			ref="listPaneRef"
			:incidents="incidents"
			:total-count="totalCount"
			:loading="loading"
			:loading-more="loadingMore"
			:has-more-incidents="hasMoreIncidents"
			:selected-ids="selectedIds"
			:active-incident="activeIncident"
			:detail-drawer-visible="detailDrawerVisible"
			:current-user-id="currentUserId"
			:can-handle="caps.can_handle"
			@scroll="onIncidentListScroll"
			@select="selectIncident"
			@toggle-select="toggleSelect"
			@open-warroom="openIncidentWarRoom"
			@ack="handleAck"
			@quick-resolve="quickOpenResolve"
			@load-more="fetchIncidents(true, true)"
		/>

		<FocusDetailDrawer
			v-model="detailDrawerVisible"
			:loading="detailLoading"
			:has-prev="hasPrevIncident"
			:has-next="hasNextIncident"
			:position-text="incidentDrawerPosition"
			@prev="openPrevIncident"
			@next="openNextIncident"
			@closed="handleIncidentDrawerClosed"
		>
			<template #header>
				<div v-if="activeIncident" class="detail-id-row">
					<span class="sev-badge lg" :style="{ backgroundColor: sevColor[activeIncident.severity] }">
						{{ activeIncident.severity }}
					</span>
					<span class="mono detail-no">{{ activeIncident.incident_no }}</span>
					<el-tag :type="statusTagType[activeIncident.status]" effect="dark" size="small">
						{{ incidentStatusLabel(activeIncident.status) }}
					</el-tag>
					<el-tag v-if="activeIncident.is_snoozed" type="info" effect="plain" size="small">
						{{ t('message.bubu.incidents.detail.snoozedUntil', { time: formatTime(activeIncident.snoozed_until) }) }}
					</el-tag>
					<span class="lvl-pill">
						{{ t('message.bubu.incidents.detail.escalationLevel', { level: activeIncident.current_escalation_level }) }}
					</span>
				</div>
			</template>

			<el-empty v-if="!activeIncident" :description="t('message.bubu.incidents.detail.empty')" />
			<IncidentDetailBody
				v-else
				ref="detailBodyRef"
				v-model:detail-tab="detailTab"
				v-model:comment-input="commentInput"
				v-model:warroom-channel-id="warroomChannelId"
				v-model:warroom-cmd-input="warroomCmdInput"
				:active-incident="activeIncident"
				:can-handle="caps.can_handle"
				:can-configure="caps.can_configure"
				:postmortem-generating="postmortemGenerating"
				:timelines="timelines"
				:linked-alerts="linkedAlerts"
				:correlated-changes="correlatedChanges"
				:change-window-before="changeWindowBefore"
				:change-window-after="changeWindowAfter"
				:incident-topology="incidentTopology"
				:similar-incidents="similarIncidents"
				:incident-war-room="incidentWarRoom"
				:comment-submitting="commentSubmitting"
				:expanded-timeline-ids="expandedTimelineIds"
				:can-edit-timeline="canEditTimeline"
				:is-ai-adopted-timeline="isAiAdoptedTimeline"
				:format-timeline-event-type="formatTimelineEventType"
				:format-time="formatTime"
				:is-long-timeline="isLongTimeline"
				:is-markdown-timeline="isMarkdownTimeline"
				:warroom-eligible-channels="warroomEligibleChannels"
				:warroom-channel-option-label="warroomChannelOptionLabel"
				:warroom-creating="warroomCreating"
				:warroom-notifying="warroomNotifying"
				:card-syncing="cardSyncing"
				:incident-card-receipts="incidentCardReceipts"
				:warroom-cmd-sending="warroomCmdSending"
				:warroom-last-reply="warroomLastReply"
				:is-war-room-unbound="isWarRoomUnbound"
				@ack="handleAck"
				@unack="handleUnack"
				@open-snooze="openSnooze"
				@wake="handleWake"
				@open-reassign="openReassign"
				@open-resolve="openResolve('single')"
				@reopen="handleReopen"
				@open-postmortem="openOrGeneratePostmortem"
				@open-status-publish="openStatusPublishDialog"
				@focus-warroom="focusWarRoomTab"
				@open-edit="openEditIncident"
				@submit-comment="submitComment"
				@edit-timeline="openEditTimelineDialog"
				@toggle-expand="toggleExpandTimeline"
				@jump-alert="jumpToAlert"
				@change-window="(val) => activeIncident && reloadCorrelatedChanges(activeIncident.id, val)"
				@record-clue="recordChangeAsClue"
				@ai-diagnosed="(id) => markIncidentAiState(id, false)"
				@ai-adopted="handleIncidentAiAdopted"
				@title-applied="handleIncidentTitleApplied"
				@jump-similar="jumpToSimilarIncident"
				@warroom-create="handleCreateWarRoom"
				@warroom-recover="handleRecoverWarRoom"
				@warroom-notify="handleNotifyWarRoom"
				@warroom-sync-cards="handleSyncWarRoomCards"
				@warroom-send-cmd="handleSendWarRoomCmd"
				@warroom-archive="handleArchiveWarRoom"
			/>
		</FocusDetailDrawer>

		<IncidentStatusPublishDialog
			v-model="statusPublishVisible"
			:status-pages="statusPages"
			:status-page-comps="statusPageComps"
			:form="statusPublishForm"
			:polishing="polishingDraft"
			:publishing="publishingStatus"
			@page-change="loadStatusPageComps"
			@ai-polish="handleAiPolishStatusDraft"
			@submit="submitStatusPublish"
		/>

		<IncidentActionDialogs
			v-model:edit-inc-visible="editIncVisible"
			v-model:create-visible="createVisible"
			v-model:snooze-visible="snoozeVisible"
			v-model:merge-visible="mergeVisible"
			v-model:resolve-visible="resolveVisible"
			v-model:reassign-visible="reassignVisible"
			v-model:edit-timeline-visible="editTimelineVisible"
			v-model:edit-timeline-content="editTimelineContent"
			:incidents="incidents"
			:selected-ids="selectedIds"
			:teams="teams"
			:members="members"
			:edit-inc-saving="editIncSaving"
			:edit-inc-form="editIncForm"
			:create-form="createForm"
			:snooze-mode="snoozeMode"
			:snooze-form="snoozeForm"
			:merge-form="mergeForm"
			:resolve-mode="resolveMode"
			:resolve-form="resolveForm"
			:reassign-mode="reassignMode"
			:reassign-form="reassignForm"
			:edit-timeline-saving="editTimelineSaving"
			@submit-edit-inc="submitEditIncident"
			@submit-create="submitCreateIncident"
			@submit-snooze="submitSnooze"
			@submit-merge="submitMerge"
			@submit-resolve="submitResolve"
			@submit-reassign="submitReassign"
			@submit-edit-timeline="submitEditTimeline"
		/>

		<ShortcutHelpDialog v-model="shortcutHelpVisible" mode="incidents" />
	</div>
</template>

<style scoped lang="scss">
.incident-console {
	display: flex;
	flex-direction: column;
	height: calc(100vh - 96px);
	background: var(--ah-bg, #f6f7f9);
	padding: var(--ah-space-4, 16px);
	gap: var(--ah-space-3, 12px);
	box-sizing: border-box;
}
.console-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	flex-wrap: wrap;
	gap: var(--ah-space-3, 12px);
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: var(--ah-radius-card, 12px);
	padding: var(--ah-space-3, 12px) var(--ah-space-4, 16px);
}
.bar-left,
.bar-filters {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
}
.console-title {
	margin: 0;
	font-size: 16px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.stream-pill {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	font-size: 12px;
	color: var(--ah-ink-secondary, #374151);
	background: var(--ah-surface-subtle, #f3f4f6);
	padding: 3px 10px;
	border-radius: 999px;
}
.dot {
	width: 8px;
	height: 8px;
	border-radius: 50%;
}
.dot-live {
	background: #10b981;
	box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.2);
}
.dot-warn {
	background: #f59e0b;
}
.dot-off {
	background: #9ca3af;
}
.count-chip {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.detail-id-row {
	display: flex;
	align-items: center;
	gap: 8px;
}
.detail-no {
	font-size: 14px;
	font-weight: 700;
	color: var(--ah-ink, #1f2937);
}
.sev-badge {
	color: #fff;
	font-size: 11px;
	font-weight: 700;
	padding: 2px var(--ah-space-2, 8px);
	border-radius: var(--ah-radius-xs, 4px);
}
.sev-badge.lg {
	font-size: 12px;
	padding: 2px var(--ah-space-2, 8px);
}
.lvl-pill {
	font-size: 11px;
	color: var(--ah-ink-secondary, #475569);
	background: var(--ah-surface-subtle, #f1f5f9);
	padding: 2px var(--ah-space-2, 8px);
	border-radius: var(--ah-radius-xs, 4px);
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.warroom-filter-check {
	background: var(--ah-surface, #ffffff);
	margin-right: 0 !important;
}
.shortcut-trigger-btn { display: inline-flex; align-items: center; gap: 4px; }
.kbd-chip { display: inline-flex; align-items: center; justify-content: center; min-width: 16px; height: 16px; padding: 0 4px; border-radius: 4px; border: 1px solid var(--el-border-color); background: var(--el-fill-color-light); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; font-weight: 600; line-height: 1; }
@media (max-width: 768px) {
	.incident-console {
		padding: var(--ah-space-2, 8px);
		height: auto;
		min-height: calc(100vh - 96px);
	}
}
</style>
