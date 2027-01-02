<script setup lang="ts">
import { computed, onActivated, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import { CircleCheck, DataAnalysis, Refresh } from '@element-plus/icons-vue';
import { alertApi } from '/@/api/bubusentry/alert';
import { incidentApi, routingApi, type IncidentMySummary } from '/@/api/bubusentry/incident';
import { integrationApi } from '/@/api/bubusentry/integration';
import { actionItemApi, type ActionItemSummary } from '/@/api/bubusentry/insights';
import { notificationApi, oncallApi, type MyShiftsResponse } from '/@/api/bubusentry/oncall';
import { pipelineApi, type ConfigHealthResponse } from '/@/api/bubusentry/pipeline';
import { useWorkspaceStore } from '/@/stores/workspace';
import { configHealthCheckLabel } from '/@/utils/configHealthI18n';
import HomeConfigHealthCard from './HomeConfigHealthCard.vue';
import HomeKpiStrip, { type HomeAlertSummary } from './HomeKpiStrip.vue';
import HomeMyIncidentsCard, { type HomeIncidentRow, type HomeIncidentScope } from './HomeMyIncidentsCard.vue';
import HomeMyOnCallCard from './HomeMyOnCallCard.vue';
import HomeSetupChecklist, { type SetupReadinessCounts } from './HomeSetupChecklist.vue';

defineOptions({ name: 'home' });

const { t } = useI18n();
const router = useRouter();
const workspaceStore = useWorkspaceStore();

const canConfigure = computed(() => Boolean(workspaceStore.activeCapabilities?.can_configure));
const canHandle = computed(() => Boolean(workspaceStore.activeCapabilities?.can_handle));

const loading = ref(false);
const incidentsLoading = ref(false);
const partialError = ref(false);
const activeIncidentTab = ref<HomeIncidentScope>('mine');

const mySummary = ref<IncidentMySummary | null>(null);
const alertSummary = reactive<HomeAlertSummary>({ total: 0, p0: 0, p1: 0, unhandled: 0 });
const actionSummary = ref<ActionItemSummary | null>(null);
const shiftsData = ref<MyShiftsResponse | null>(null);
const configHealth = ref<ConfigHealthResponse | null>(null);
const incidentsList = ref<HomeIncidentRow[]>([]);
const ackingIds = ref<number[]>([]);

const setupLoaded = ref(false);
const setupCounts = reactive<SetupReadinessCounts>({
	integrations: 0,
	channels: 0,
	routingRules: 0,
	oncallSchedules: 0,
});

let workspaceScopeGen = 0;
let incidentsFetchGen = 0;
let hasMountedOnce = false;

function isScopeCurrent(wsId: number | null, scopeGen: number): boolean {
	return Boolean(wsId) && wsId === workspaceStore.activeWorkspaceId && scopeGen === workspaceScopeGen;
}

function resetWorkspaceState() {
	workspaceScopeGen += 1;
	incidentsFetchGen += 1;
	loading.value = false;
	incidentsLoading.value = false;
	partialError.value = false;
	mySummary.value = null;
	alertSummary.total = 0;
	alertSummary.p0 = 0;
	alertSummary.p1 = 0;
	alertSummary.unhandled = 0;
	actionSummary.value = null;
	shiftsData.value = null;
	configHealth.value = null;
	incidentsList.value = [];
	ackingIds.value = [];
	setupLoaded.value = false;
	setupCounts.integrations = 0;
	setupCounts.channels = 0;
	setupCounts.routingRules = 0;
	setupCounts.oncallSchedules = 0;
}

function extractTotalCount(res: any): number {
	if (!res) return 0;
	if (typeof res.count === 'number') return res.count;
	if (Array.isArray(res.results)) return res.results.length;
	if (Array.isArray(res)) return res.length;
	return 0;
}

const incidentTabCounts = computed(() => ({
	mine: mySummary.value?.mine_open ?? 0,
	unclaimed: mySummary.value?.unclaimed_open ?? 0,
	all: mySummary.value?.all_open ?? 0,
}));

async function loadIncidentsForTab(tab: HomeIncidentScope) {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) {
		incidentsList.value = [];
		incidentsLoading.value = false;
		return;
	}
	const scopeGen = workspaceScopeGen;
	const reqGen = ++incidentsFetchGen;
	incidentsLoading.value = true;
	try {
		const params: Record<string, any> = {
			status: 'triggered,acknowledged',
			page: 1,
			page_size: 8,
		};
		if (tab === 'mine') {
			params.scope = 'mine';
		} else if (tab === 'unclaimed') {
			params.scope = 'unclaimed';
		}
		const res = await incidentApi.list(params);
		if (!isScopeCurrent(wsId, scopeGen) || reqGen !== incidentsFetchGen) return;
		const rows = Array.isArray(res?.results) ? res.results : [];
		incidentsList.value = rows.map((row) => ({
			id: row.id,
			incident_no: row.incident_no,
			title: row.title,
			severity: row.severity,
			status: row.status,
			alert_count: row.alert_count,
			triggered_at: row.triggered_at,
			assignee_name: row.assignee_name || '',
		}));
	} catch {
		if (!isScopeCurrent(wsId, scopeGen) || reqGen !== incidentsFetchGen) return;
		incidentsList.value = [];
		partialError.value = true;
	} finally {
		if (isScopeCurrent(wsId, scopeGen) && reqGen === incidentsFetchGen) {
			incidentsLoading.value = false;
		}
	}
}

async function loadDashboard() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) {
		resetWorkspaceState();
		return;
	}
	const scopeGen = ++workspaceScopeGen;
	const listGen = ++incidentsFetchGen;
	loading.value = true;
	incidentsLoading.value = true;
	partialError.value = false;

	const incListParams: Record<string, any> = {
		status: 'triggered,acknowledged',
		page: 1,
		page_size: 8,
	};
	if (activeIncidentTab.value === 'mine') incListParams.scope = 'mine';
	else if (activeIncidentTab.value === 'unclaimed') incListParams.scope = 'unclaimed';

	try {
		const results = await Promise.allSettled([
			incidentApi.mySummary(),
			alertApi.labelFacets({ status: 'firing' }),
			actionItemApi.summary(),
			oncallApi.myShifts({ days: 7 }),
			integrationApi.list({ page: 1, page_size: 1 }),
			notificationApi.listChannels({ page: 1, page_size: 1 }),
			routingApi.list({ page: 1, page_size: 1 }),
			oncallApi.listSchedules({ page: 1, page_size: 1 }),
			incidentApi.list(incListParams),
			pipelineApi.configHealth(),
		]);
		if (!isScopeCurrent(wsId, scopeGen)) return;

		let hadFailure = false;

		if (results[0].status === 'fulfilled') {
			mySummary.value = results[0].value;
		} else {
			mySummary.value = null;
			hadFailure = true;
		}

		if (results[1].status === 'fulfilled') {
			const s = results[1].value?.summary;
			alertSummary.total = s?.total ?? 0;
			alertSummary.p0 = s?.p0 ?? 0;
			alertSummary.p1 = s?.p1 ?? 0;
			alertSummary.unhandled = s?.unhandled ?? 0;
		} else {
			alertSummary.total = 0;
			alertSummary.p0 = 0;
			alertSummary.p1 = 0;
			alertSummary.unhandled = 0;
			hadFailure = true;
		}

		if (results[2].status === 'fulfilled') {
			actionSummary.value = results[2].value;
		} else {
			actionSummary.value = null;
			hadFailure = true;
		}

		if (results[3].status === 'fulfilled') {
			shiftsData.value = results[3].value;
		} else {
			shiftsData.value = null;
			hadFailure = true;
		}

		const checklistOk =
			results[4].status === 'fulfilled' &&
			results[5].status === 'fulfilled' &&
			results[6].status === 'fulfilled' &&
			results[7].status === 'fulfilled';
		if (checklistOk) {
			setupCounts.integrations = extractTotalCount(results[4].value);
			setupCounts.channels = extractTotalCount(results[5].value);
			setupCounts.routingRules = extractTotalCount(results[6].value);
			setupCounts.oncallSchedules = extractTotalCount(results[7].value);
			setupLoaded.value = true;
		} else {
			setupLoaded.value = false;
			hadFailure = true;
		}

		if (listGen === incidentsFetchGen) {
			if (results[8].status === 'fulfilled') {
				const rows = Array.isArray(results[8].value?.results) ? results[8].value.results : [];
				incidentsList.value = rows.map((row) => ({
					id: row.id,
					incident_no: row.incident_no,
					title: row.title,
					severity: row.severity,
					status: row.status,
					alert_count: row.alert_count,
					triggered_at: row.triggered_at,
					assignee_name: row.assignee_name || '',
				}));
			} else {
				incidentsList.value = [];
				hadFailure = true;
			}
		}

		if (results[9].status === 'fulfilled') {
			configHealth.value = results[9].value;
		} else {
			configHealth.value = null;
			hadFailure = true;
		}

		partialError.value = hadFailure;
	} finally {
		if (isScopeCurrent(wsId, scopeGen)) {
			loading.value = false;
			if (listGen === incidentsFetchGen) {
				incidentsLoading.value = false;
			}
		}
	}
}

function handleTabChange(nextTab: HomeIncidentScope) {
	if (activeIncidentTab.value === nextTab) return;
	activeIncidentTab.value = nextTab;
	loadIncidentsForTab(nextTab);
}

async function handleAckIncident(item: HomeIncidentRow) {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!canHandle.value || !wsId || ackingIds.value.includes(item.id)) return;
	const scopeGen = workspaceScopeGen;
	ackingIds.value = [...ackingIds.value, item.id];
	try {
		await incidentApi.ack(item.id);
		if (!isScopeCurrent(wsId, scopeGen)) return;
		ElMessage.success(t('message.bubu.home.incidents.ackSuccess', { no: item.incident_no }));
		await loadDashboard();
	} catch (err: any) {
		if (!isScopeCurrent(wsId, scopeGen)) return;
		const detail = err?.response?.data?.detail;
		ElMessage.warning(detail || t('message.bubu.home.incidents.ackFailed'));
	} finally {
		if (isScopeCurrent(wsId, scopeGen)) {
			ackingIds.value = ackingIds.value.filter((id) => id !== item.id);
		}
	}
}

function openIncidentDetail(id: number) {
	router.push({ path: '/bubusentry/incidents', query: { incident_id: String(id) } });
}

function openAllIncidents() {
	const query: Record<string, string> = {};
	if (activeIncidentTab.value === 'mine') query.scope = 'mine';
	else if (activeIncidentTab.value === 'unclaimed') query.scope = 'unclaimed';
	router.push({ path: '/bubusentry/incidents', query });
}

function openOncallCenter() {
	router.push('/bubusentry/oncall');
}

const HEALTH_CHECK_ORDER = ['routing', 'escalation', 'oncall', 'identity', 'gateway', 'integration'] as const;

const healthyCheckItems = computed(() => {
	const checks = configHealth.value?.checks || {};
	return HEALTH_CHECK_ORDER.map((key) => ({
		key,
		label: configHealthCheckLabel(t, key),
		checked: Number(checks[key]?.checked ?? 0),
	}));
});

function openAnalytics() {
	router.push('/bubusentry/analytics');
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		resetWorkspaceState();
		if (wsId) loadDashboard();
	}
);

onMounted(() => {
	hasMountedOnce = true;
	loadDashboard();
});

onActivated(() => {
	if (hasMountedOnce && workspaceStore.activeWorkspaceId) {
		loadDashboard();
	}
});

defineExpose({ loadDashboard, resetWorkspaceState });
</script>

<template>
	<div class="bubu-home-page">
		<div class="home-header">
			<div>
				<h2 class="home-title">{{ t('message.bubu.home.title') }}</h2>
				<p class="home-subtitle">{{ t('message.bubu.home.subtitle') }}</p>
			</div>
			<div class="home-header-actions">
				<el-popover
					v-if="workspaceStore.activeWorkspaceId && configHealth?.healthy"
					placement="bottom-end"
					:width="320"
					trigger="click"
				>
					<template #reference>
						<button
							type="button"
							class="home-health-pill-btn"
							:title="t('message.bubu.configHealth.healthyTooltip', { ms: configHealth.duration_ms })"
						>
							<el-icon class="home-health-pill-icon"><CircleCheck /></el-icon>
							<span>{{ t('message.bubu.configHealth.healthyBadge') }}</span>
						</button>
					</template>
					<div class="health-pop">
						<div class="health-pop-head">
							<span class="health-pop-title">{{ t('message.bubu.configHealth.healthyPopoverTitle') }}</span>
							<span class="health-pop-ms">
								{{ t('message.bubu.configHealth.healthyPopoverDuration', { ms: configHealth.duration_ms }) }}
							</span>
						</div>
						<div class="health-pop-list">
							<div v-for="item in healthyCheckItems" :key="item.key" class="health-pop-row">
								<span class="health-pop-name">{{ item.label }}</span>
								<span class="health-pop-right">
									<span class="health-pop-count">
										{{ t('message.bubu.configHealth.healthyCheckedCount', { count: item.checked }) }}
									</span>
									<el-tag size="small" type="success" effect="light">
										{{ t('message.bubu.configHealth.healthyCheckPassed') }}
									</el-tag>
								</span>
							</div>
						</div>
					</div>
				</el-popover>
				<el-button @click="openAnalytics">
					<el-icon><DataAnalysis /></el-icon>
					{{ t('message.bubu.home.openAnalyticsBtn') }}
				</el-button>
				<el-button type="primary" plain :loading="loading" :disabled="!workspaceStore.activeWorkspaceId" @click="loadDashboard">
					<el-icon><Refresh /></el-icon>
					{{ t('message.bubu.home.refreshBtn') }}
				</el-button>
			</div>
		</div>

		<el-alert
			v-if="!workspaceStore.activeWorkspaceId"
			type="info"
			show-icon
			:closable="false"
			:title="t('message.bubu.home.noWorkspaceTip')"
			style="margin-bottom: 16px"
		/>

		<template v-else>
			<el-alert
				v-if="partialError"
				type="warning"
				show-icon
				:closable="true"
				:title="t('message.bubu.home.partialLoadWarn')"
				style="margin-bottom: 14px"
				@close="partialError = false"
			/>

			<HomeSetupChecklist
				:loaded="setupLoaded"
				:workspace-id="workspaceStore.activeWorkspaceId"
				:can-configure="canConfigure"
				:counts="setupCounts"
			/>

			<HomeConfigHealthCard
				:health="configHealth"
				:workspace-id="workspaceStore.activeWorkspaceId"
				:can-configure="canConfigure"
				:is-platform-superuser="workspaceStore.isPlatformSuperuser"
			/>

			<HomeKpiStrip
				:my-summary="mySummary"
				:alert-summary="alertSummary"
				:action-summary="actionSummary"
			/>

			<div class="home-main-grid">
				<HomeMyIncidentsCard
					:loading="incidentsLoading"
					:active-tab="activeIncidentTab"
					:incidents="incidentsList"
					:counts="incidentTabCounts"
					:can-handle="canHandle"
					:acking-ids="ackingIds"
					@update:active-tab="handleTabChange"
					@ack="handleAckIncident"
					@open="openIncidentDetail"
					@view-all="openAllIncidents"
				/>

				<HomeMyOnCallCard
					:loading="loading"
					:shifts-data="shiftsData"
					@open-oncall="openOncallCenter"
				/>
			</div>
		</template>
	</div>
</template>

<style scoped lang="scss">
.bubu-home-page {
	padding: 16px;
}

.home-header {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 14px;
	margin-bottom: 16px;
	flex-wrap: wrap;
}

.home-title {
	margin: 0;
	font-size: 20px;
	font-weight: 700;
	color: var(--el-text-color-primary);
}

.home-subtitle {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--el-text-color-secondary);
}

.home-header-actions {
	display: flex;
	align-items: center;
	gap: 8px;
}

.home-health-pill-btn {
	display: inline-flex;
	align-items: center;
	gap: 5px;
	height: 28px;
	padding: 0 11px;
	border-radius: 999px;
	border: 1px solid var(--el-color-success-light-5);
	background: var(--el-color-success-light-9);
	color: var(--el-color-success-dark-2, var(--el-color-success));
	font-size: 12.5px;
	font-weight: 500;
	cursor: pointer;
	transition: border-color 0.15s ease, background-color 0.15s ease;

	&:hover {
		border-color: var(--el-color-success);
		background: var(--el-color-success-light-8);
	}
}

.home-health-pill-icon {
	font-size: 14px;
}

.health-pop-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	padding-bottom: 8px;
	margin-bottom: 6px;
	border-bottom: 1px solid var(--el-border-color-lighter);
}

.health-pop-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--el-text-color-primary);
}

.health-pop-ms {
	font-size: 11.5px;
	color: var(--el-text-color-secondary);
}

.health-pop-list {
	display: flex;
	flex-direction: column;
	gap: 6px;
}

.health-pop-row {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	font-size: 12.5px;
}

.health-pop-name {
	color: var(--el-text-color-regular);
}

.health-pop-right {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	flex-shrink: 0;
}

.health-pop-count {
	font-size: 11.5px;
	color: var(--el-text-color-secondary);
}

.home-main-grid {
	display: grid;
	grid-template-columns: minmax(0, 1.75fr) minmax(300px, 1fr);
	gap: 16px;
	align-items: start;
}

@container bubu-main (max-width: 1080px) {
	.home-main-grid {
		grid-template-columns: 1fr;
	}
}

@media (max-width: 1080px) {
	.home-main-grid {
		grid-template-columns: 1fr;
	}
}
</style>
