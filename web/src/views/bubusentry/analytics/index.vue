<script setup lang="ts">
import { nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import * as echarts from 'echarts';
import { ElMessage } from 'element-plus';
import { SEVERITY_COLORS } from '/@/constants/bubusentry';
import { formatDuration } from '/@/utils/bubusentryFormat';
import { resolvedIsDark } from '/@/utils/appearance';
import {
	analyticsApi,
	type AnalyticsOverview,
	type AnalyticsPerformanceItem,
	type AnalyticsTopNoise,
	type AnalyticsTrendPoint,
} from '/@/api/bubusentry/analytics';
import { incidentApi, type IncidentMySummary } from '/@/api/bubusentry/incident';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import SlaGovernancePanel from './SlaGovernancePanel.vue';
import AnalyticsCleanupDialog from './AnalyticsCleanupDialog.vue';

const { t, locale } = useI18n();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const pageTab = useRouteTab<'overview' | 'sla' | 'reports'>('overview', ['overview', 'sla', 'reports'] as const);

const mySummary = ref<IncidentMySummary | null>(null);

const loading = ref(false);
const days = ref(30);
const noiseTab = ref<'titles' | 'hosts' | 'integrations'>('titles');
const perfTab = ref<'teams' | 'responders'>('teams');

const overview = ref<AnalyticsOverview | null>(null);
const trend = ref<AnalyticsTrendPoint[]>([]);
const topNoise = ref<AnalyticsTopNoise | null>(null);
const teamsPerf = ref<AnalyticsPerformanceItem[]>([]);
const respondersPerf = ref<AnalyticsPerformanceItem[]>([]);

const cleanupDialogRef = ref<InstanceType<typeof AnalyticsCleanupDialog> | null>(null);

const trendChartEl = ref<HTMLElement | null>(null);
const sevChartEl = ref<HTMLElement | null>(null);
let trendChart: echarts.ECharts | null = null;
let sevChart: echarts.ECharts | null = null;
let chartResizeObserver: ResizeObserver | null = null;

let workspaceScopeGen = 0;
let overviewFetchGen = 0;

function invalidateWorkspaceState() {
	workspaceScopeGen += 1;
	overviewFetchGen += 1;
	loading.value = false;
	overview.value = null;
	trend.value = [];
	topNoise.value = null;
	teamsPerf.value = [];
	respondersPerf.value = [];
	mySummary.value = null;
	cleanupDialogRef.value?.resetWorkspaceState?.();
}

function renderCharts() {
	const dark = resolvedIsDark.value;
	const textColor = dark ? '#cbd5e1' : '#4b5563';
	const axisLineColor = dark ? '#334155' : '#d1d5db';
	const splitLineColor = dark ? '#1f2937' : '#f3f4f6';
	const rawBarColor = dark ? 'rgba(56, 189, 248, 0.35)' : '#dbeafe';

	if (trendChartEl.value) {
		if (trendChart && trendChart.getDom() !== trendChartEl.value) {
			trendChart.dispose();
			trendChart = null;
		}
		if (trendChartEl.value.clientWidth > 0 && trendChartEl.value.clientHeight > 0) {
			if (!trendChart) trendChart = echarts.init(trendChartEl.value);
			const dates = trend.value.map((d) => d.date.slice(5));
			trendChart.setOption({
				tooltip: { trigger: 'axis' },
				legend: { bottom: 0, textStyle: { fontSize: 12, color: textColor } },
				grid: { top: 20, right: 20, bottom: 42, left: 46 },
				xAxis: { type: 'category', data: dates, axisLine: { lineStyle: { color: axisLineColor } }, axisLabel: { color: textColor } },
				yAxis: { type: 'value', axisLabel: { color: textColor }, splitLine: { lineStyle: { color: splitLineColor } } },
				series: [
					{
						name: t('message.bubu.analytics.seriesRawSignals'),
						type: 'bar',
						barMaxWidth: 16,
						itemStyle: { color: rawBarColor, borderRadius: [4, 4, 0, 0] },
						data: trend.value.map((d) => d.raw_events),
					},
					{
						name: t('message.bubu.analytics.seriesAlerts'),
						type: 'line',
						smooth: true,
						itemStyle: { color: dark ? '#38bdf8' : '#2563eb' },
						data: trend.value.map((d) => d.alerts),
					},
					{
						name: t('message.bubu.analytics.seriesIncidents'),
						type: 'line',
						smooth: true,
						itemStyle: { color: dark ? '#f87171' : '#dc2626' },
						data: trend.value.map((d) => d.incidents),
					},
				],
			});
			trendChart.resize();
		}
	}

	if (sevChartEl.value && overview.value) {
		if (sevChart && sevChart.getDom() !== sevChartEl.value) {
			sevChart.dispose();
			sevChart = null;
		}
		if (sevChartEl.value.clientWidth > 0 && sevChartEl.value.clientHeight > 0) {
			if (!sevChart) sevChart = echarts.init(sevChartEl.value);
			const dist = overview.value.severity_distribution;
			const palette: Record<string, string> = SEVERITY_COLORS;
			sevChart.setOption({
				tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)' },
				legend: { bottom: 0, textStyle: { fontSize: 12, color: textColor } },
				series: [
					{
						name: t('message.bubu.analytics.chartSeveritySeries'),
						type: 'pie',
						radius: ['46%', '72%'],
						center: ['50%', '44%'],
						label: { show: false },
						data: (['P0', 'P1', 'P2', 'P3', 'P4'] as const).map((k) => ({
							name: k,
							value: dist[k] || 0,
							itemStyle: { color: palette[k] },
						})),
					},
				],
			});
			sevChart.resize();
		}
	}
}

async function fetchAll() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const myScope = workspaceScopeGen;
	overviewFetchGen += 1;
	const myFetch = overviewFetchGen;
	loading.value = true;
	try {
		const [ov, tr, tn, tp, ms] = await Promise.all([
			analyticsApi.overview(days.value),
			analyticsApi.trend(days.value),
			analyticsApi.topNoise(days.value, 10),
			analyticsApi.teamPerformance(days.value),
			incidentApi.mySummary().catch(() => null),
		]);
		if (
			myScope !== workspaceScopeGen ||
			myFetch !== overviewFetchGen ||
			reqWsId !== workspaceStore.activeWorkspaceId
		) {
			return;
		}
		overview.value = ov;
		trend.value = tr.series || [];
		topNoise.value = tn;
		teamsPerf.value = tp.teams || [];
		respondersPerf.value = tp.responders || [];
		mySummary.value = ms;
		await nextTick();
		if (myScope === workspaceScopeGen && myFetch === overviewFetchGen) {
			renderCharts();
		}
	} finally {
		if (myScope === workspaceScopeGen && myFetch === overviewFetchGen) {
			loading.value = false;
		}
	}
}

async function handleExportCsv() {
	const blob = await analyticsApi.exportTeamPerformanceCsv(days.value);
	const url = URL.createObjectURL(blob);
	const a = document.createElement('a');
	a.href = url;
	a.download = `bubusentry_kpi_${days.value}d.csv`;
	a.click();
	URL.revokeObjectURL(url);
	ElMessage.success(t('message.bubu.analytics.msgCsvExported'));
}

function openCleanupDialog() {
	cleanupDialogRef.value?.open();
}

function handleResize() {
	if (pageTab.value !== 'overview') return;
	const trendNeedInit = Boolean(trendChartEl.value && trendChartEl.value.clientWidth > 0 && (!trendChart || trendChart.getDom() !== trendChartEl.value));
	const sevNeedInit = Boolean(sevChartEl.value && overview.value && sevChartEl.value.clientWidth > 0 && (!sevChart || sevChart.getDom() !== sevChartEl.value));
	if (trendNeedInit || sevNeedInit) {
		renderCharts();
		return;
	}
	if (trendChartEl.value && trendChartEl.value.clientWidth > 0) trendChart?.resize();
	if (sevChartEl.value && sevChartEl.value.clientWidth > 0) sevChart?.resize();
}

function bindChartResizeObserver() {
	chartResizeObserver?.disconnect();
	if (typeof ResizeObserver === 'undefined') return;
	chartResizeObserver = new ResizeObserver(() => {
		handleResize();
	});
	if (trendChartEl.value) chartResizeObserver.observe(trendChartEl.value);
	if (sevChartEl.value) chartResizeObserver.observe(sevChartEl.value);
}

function formatPerformanceName(row: AnalyticsPerformanceItem): string {
	if (perfTab.value === 'teams') {
		return row.team_id == null ? t('message.bubu.analytics.unassignedTeam') : row.name;
	}
	return row.user_id == null ? t('message.bubu.analytics.unclaimedResponder') : row.name;
}

watch([trendChartEl, sevChartEl], () => {
	bindChartResizeObserver();
});

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		invalidateWorkspaceState();
		if (wsId) {
			fetchAll();
		}
	}
);

watch([resolvedIsDark, locale], () => {
	if (pageTab.value === 'overview') nextTick(renderCharts);
});

onMounted(async () => {
	bindChartResizeObserver();
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	if (workspaceStore.activeWorkspaceId) {
		await fetchAll();
	}
	window.addEventListener('resize', handleResize);
});

onActivated(() => {
	if (pageTab.value === 'overview') {
		nextTick(() => handleResize());
	}
});

onDeactivated(() => {
	cleanupDialogRef.value?.close?.();
});

onBeforeUnmount(() => {
	window.removeEventListener('resize', handleResize);
	chartResizeObserver?.disconnect();
	chartResizeObserver = null;
	trendChart?.dispose();
	sevChart?.dispose();
});
</script>

<template>
	<div class="bubusentry-page" v-loading="loading">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.analytics.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.analytics.pageDesc') }}
				</p>
			</div>
			<div class="head-actions">
				<el-radio-group v-model="days" size="small" @change="fetchAll">
					<el-radio-button :value="7">{{ t('message.bubu.analytics.range7d') }}</el-radio-button>
					<el-radio-button :value="14">{{ t('message.bubu.analytics.range14d') }}</el-radio-button>
					<el-radio-button :value="30">{{ t('message.bubu.analytics.range30d') }}</el-radio-button>
					<el-radio-button :value="90">{{ t('message.bubu.analytics.range90d') }}</el-radio-button>
				</el-radio-group>
				<el-button size="small" @click="handleExportCsv">{{ t('message.bubu.analytics.exportCsvBtn') }}</el-button>
				<el-button
					v-if="workspaceStore.activeCapabilities.can_configure"
					size="small"
					type="warning"
					plain
					@click="openCleanupDialog"
				>
					{{ t('message.bubu.analytics.dataRetentionBtn') }}
				</el-button>
				<el-button size="small" type="primary" @click="fetchAll">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
			</div>
		</header>

		<el-tabs v-model="pageTab" style="margin-bottom: 12px" @tab-change="(tab: any) => tab === 'overview' && nextTick(renderCharts)">
			<el-tab-pane :label="t('message.bubu.analytics.tabOverview')" name="overview" />
			<el-tab-pane :label="t('message.bubu.analytics.tabSla')" name="sla" />
			<el-tab-pane :label="t('message.bubu.analytics.tabReports')" name="reports" />
		</el-tabs>

		<SlaGovernancePanel v-if="pageTab !== 'overview'" :mode="pageTab" :days="days" />

		<template v-else>
		<section v-if="mySummary && mySummary.mine_open > 0" class="my-focus-banner">
			<div class="my-focus-left">
				<div class="my-focus-head">
					<el-tag size="small" type="danger" effect="dark">{{ t('message.bubu.analytics.myTodoTag') }}</el-tag>
					<span class="my-focus-title">
						{{ t('message.bubu.analytics.myTodoPrefix') }} <b>{{ mySummary.mine_open }}</b>
						{{ t('message.bubu.analytics.myTodoMid') }} <b>{{ mySummary.mine_alert_count }}</b>
						{{ t('message.bubu.analytics.myTodoSuffix') }}
					</span>
				</div>
				<div class="my-focus-chips">
					<button
						v-for="inc in mySummary.top_my_incidents.slice(0, 3)"
						:key="inc.id"
						type="button"
						class="my-inc-chip"
						@click="router.push({ path: '/bubusentry/incidents', query: { scope: 'mine', incident_id: String(inc.id) } })"
					>
						<span class="chip-sev" :class="`sev-${inc.severity.toLowerCase()}`">{{ inc.severity }}</span>
						<span class="chip-no">{{ inc.incident_no }}</span>
						<span class="chip-title">{{ inc.title }}</span>
						<span class="chip-cnt">{{ t('message.bubu.analytics.myTodoAlertCount', { count: inc.alert_count }) }}</span>
					</button>
				</div>
			</div>
			<div class="my-focus-actions">
				<el-button
					size="small"
					type="primary"
					@click="router.push({ path: '/bubusentry/incidents', query: { scope: 'mine' } })"
				>
					{{ t('message.bubu.analytics.handleMyIncidentsBtn', { count: mySummary.mine_open }) }}
				</el-button>
				<el-button
					size="small"
					plain
					@click="router.push({ path: '/bubusentry/alerts', query: { mine: '1' } })"
				>
					{{ t('message.bubu.analytics.viewMyAlertsBtn') }}
				</el-button>
			</div>
		</section>

		<!-- KPI Summary Row -->
		<section class="kpi-grid" v-if="overview">
			<div class="kpi-card accent-blue">
				<div class="kpi-label">{{ t('message.bubu.analytics.kpiNoiseReduction') }}</div>
				<div class="kpi-val">{{ overview.noise_reduction_rate }}%</div>
				<div class="kpi-sub">
					{{
						t('message.bubu.analytics.kpiNoiseReductionSub', {
							signals: overview.total_signals,
							alerts: overview.alerts_total,
							incidents: overview.incidents_total,
						})
					}}
				</div>
			</div>
			<div class="kpi-card accent-emerald">
				<div class="kpi-label">{{ t('message.bubu.analytics.kpiMtta') }}</div>
				<div class="kpi-val">{{ formatDuration(overview.avg_mtta_seconds) }}</div>
				<div class="kpi-sub">P95 MTTA: {{ formatDuration(overview.p95_mtta_seconds) }}</div>
			</div>
			<div class="kpi-card accent-indigo">
				<div class="kpi-label">{{ t('message.bubu.analytics.kpiMttr') }}</div>
				<div class="kpi-val">{{ formatDuration(overview.avg_mttr_seconds) }}</div>
				<div class="kpi-sub">P95 MTTR: {{ formatDuration(overview.p95_mttr_seconds) }}</div>
			</div>
			<div class="kpi-card accent-amber">
				<div class="kpi-label">{{ t('message.bubu.analytics.kpiSilencedInhibited') }}</div>
				<div class="kpi-val">{{ overview.silenced_alerts + overview.inhibited_alerts }}</div>
				<div class="kpi-sub">
					{{
						t('message.bubu.analytics.kpiSilencedInhibitedSub', {
							silenced: overview.silenced_alerts,
							inhibited: overview.inhibited_alerts,
							rate: overview.dedup_rate,
						})
					}}
				</div>
			</div>
			<div class="kpi-card accent-rose">
				<div class="kpi-label">{{ t('message.bubu.analytics.kpiOpenDelivery') }}</div>
				<div class="kpi-val">{{ overview.open_incidents }} / {{ overview.notification_success_rate }}%</div>
				<div class="kpi-sub">
					{{
						t('message.bubu.analytics.kpiOpenDeliverySub', {
							resolved: overview.resolved_incidents,
							total: overview.notification_total,
						})
					}}
				</div>
			</div>
		</section>

		<!-- Charts Row -->
		<section class="charts-grid">
			<el-card shadow="never" class="surface-card">
				<template #header>
					<div class="card-head">
						<span>{{ t('message.bubu.analytics.chartTrendTitle', { days }) }}</span>
					</div>
				</template>
				<div ref="trendChartEl" class="chart-box" />
			</el-card>
			<el-card shadow="never" class="surface-card">
				<template #header>
					<div class="card-head">
						<span>{{ t('message.bubu.analytics.chartSeverityTitle') }}</span>
					</div>
				</template>
				<div ref="sevChartEl" class="chart-box" />
			</el-card>
		</section>

		<!-- Bottom Tables Row -->
		<section class="tables-grid">
			<el-card shadow="never" class="surface-card">
				<template #header>
					<div class="card-head">
						<span>{{ t('message.bubu.analytics.topNoiseTitle') }}</span>
						<el-radio-group v-model="noiseTab" size="small">
							<el-radio-button value="titles">{{ t('message.bubu.analytics.noiseByTitle') }}</el-radio-button>
							<el-radio-button value="hosts">{{ t('message.bubu.analytics.noiseByHost') }}</el-radio-button>
							<el-radio-button value="integrations">{{ t('message.bubu.analytics.noiseByIntegration') }}</el-radio-button>
						</el-radio-group>
					</div>
				</template>
				<el-table v-if="noiseTab === 'titles'" :data="topNoise?.top_titles || []" size="small" stripe>
					<el-table-column prop="severity" :label="t('message.bubu.analytics.colSeverity')" width="64" align="center">
						<template #default="{ row }">
							<el-tag size="small" :type="row.severity === 'P0' ? 'danger' : row.severity === 'P1' ? 'warning' : 'info'">
								{{ row.severity }}
							</el-tag>
						</template>
					</el-table-column>
					<el-table-column prop="title" :label="t('message.bubu.analytics.colAlertTitle')" show-overflow-tooltip />
					<el-table-column prop="alert_count" :label="t('message.bubu.analytics.colDedupCount')" width="84" align="right" />
					<el-table-column prop="total_triggers" :label="t('message.bubu.analytics.colTotalTriggers')" width="88" align="right" />
				</el-table>
				<el-table v-else-if="noiseTab === 'hosts'" :data="topNoise?.top_hosts || []" size="small" stripe>
					<el-table-column prop="host" :label="t('message.bubu.analytics.colHost')" />
					<el-table-column prop="alert_count" :label="t('message.bubu.analytics.colDedupCount')" width="90" align="right" />
					<el-table-column prop="total_triggers" :label="t('message.bubu.analytics.colTotalTriggers')" width="90" align="right" />
				</el-table>
				<el-table v-else :data="topNoise?.top_integrations || []" size="small" stripe>
					<el-table-column prop="name" :label="t('message.bubu.analytics.colSource')" />
					<el-table-column prop="adapter_type" :label="t('message.bubu.analytics.colAdapter')" width="110" />
					<el-table-column prop="alert_count" :label="t('message.bubu.analytics.colAlertCount')" width="88" align="right" />
					<el-table-column prop="total_triggers" :label="t('message.bubu.analytics.colTotalTriggers')" width="88" align="right" />
				</el-table>
			</el-card>

			<el-card shadow="never" class="surface-card">
				<template #header>
					<div class="card-head">
						<span>{{ t('message.bubu.analytics.perfTitle') }}</span>
						<el-radio-group v-model="perfTab" size="small">
							<el-radio-button value="teams">{{ t('message.bubu.analytics.perfByTeam') }}</el-radio-button>
							<el-radio-button value="responders">{{ t('message.bubu.analytics.perfByResponder') }}</el-radio-button>
						</el-radio-group>
					</div>
				</template>
				<el-table :data="perfTab === 'teams' ? teamsPerf : respondersPerf" size="small" stripe>
					<el-table-column
						:label="perfTab === 'teams' ? t('message.bubu.analytics.colTeam') : t('message.bubu.analytics.colResponder')"
						min-width="130"
					>
						<template #default="{ row }">{{ formatPerformanceName(row) }}</template>
					</el-table-column>
					<el-table-column prop="incidents" :label="t('message.bubu.analytics.colIncidents')" width="76" align="right" />
					<el-table-column prop="resolved" :label="t('message.bubu.analytics.colResolved')" width="76" align="right" />
					<el-table-column :label="t('message.bubu.analytics.colAvgMtta')" width="100" align="right">
						<template #default="{ row }">{{ formatDuration(row.avg_mtta_seconds) }}</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.analytics.colAvgMttr')" width="100" align="right">
						<template #default="{ row }">{{ formatDuration(row.avg_mttr_seconds) }}</template>
					</el-table-column>
				</el-table>
			</el-card>
		</section>
		</template>

		<AnalyticsCleanupDialog
			ref="cleanupDialogRef"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="() => workspaceScopeGen"
			@cleaned="fetchAll"
		/>
	</div>
</template>

<style scoped lang="scss">
.bubusentry-page {
	padding: 18px 20px;
	background: var(--ah-bg, #f6f7f9);
	min-height: calc(100vh - 84px);
}
.page-head {
	display: flex;
	align-items: flex-start;
	justify-content: space-between;
	gap: 12px;
	margin-bottom: 16px;
	flex-wrap: wrap;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #6b7280);
}
.head-actions {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.kpi-grid {
	display: grid;
	grid-template-columns: repeat(5, minmax(0, 1fr));
	gap: 12px;
	margin-bottom: 14px;
}
.kpi-card {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
	padding: 14px 16px;
	border-top: 3px solid #2563eb;
	&.accent-blue { border-top-color: #2563eb; }
	&.accent-emerald { border-top-color: #059669; }
	&.accent-indigo { border-top-color: #4f46e5; }
	&.accent-amber { border-top-color: #d97706; }
	&.accent-rose { border-top-color: #dc2626; }
}
.kpi-label {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	font-weight: 500;
}
.kpi-val {
	font-size: 24px;
	font-weight: 700;
	color: var(--ah-ink-strong, #111827);
	margin: 6px 0 4px;
	font-variant-numeric: tabular-nums;
}
.kpi-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.charts-grid {
	display: grid;
	grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
	gap: 14px;
	margin-bottom: 14px;
}
.tables-grid {
	display: grid;
	grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
	gap: 14px;
}
.surface-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
	min-width: 0;
}
.card-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.chart-box {
	width: 100%;
	height: 280px;
}
.my-focus-banner {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 14px;
	flex-wrap: wrap;
	background: linear-gradient(90deg, rgba(234, 88, 12, 0.08) 0%, var(--ah-surface, #ffffff) 65%);
	border: 1px solid var(--ah-border-strong, #fed7aa);
	border-left: 4px solid #ea580c;
	border-radius: 8px;
	padding: 12px 16px;
	margin-bottom: 14px;
}
.my-focus-left {
	display: flex;
	flex-direction: column;
	gap: 8px;
	min-width: 0;
	flex: 1;
}
.my-focus-head {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.my-focus-title {
	font-size: 13.5px;
	color: var(--ah-ink-strong, #111827);
}
.my-focus-chips {
	display: flex;
	flex-wrap: wrap;
	gap: 8px;
}
.my-inc-chip {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 4px 10px;
	border-radius: 6px;
	border: 1px solid var(--ah-border, #e5e7eb);
	background: var(--ah-surface, #ffffff);
	font-size: 12px;
	color: var(--ah-ink, #111827);
	cursor: pointer;
	transition: all 0.14s ease;
	max-width: 340px;
	&:hover {
		border-color: #ea580c;
		background: var(--ah-surface-hover, #fff7ed);
	}
}
.chip-sev {
	font-weight: 700;
	font-size: 11px;
	padding: 1px 5px;
	border-radius: 4px;
	color: #ffffff;
	background: #64748b;
	&.sev-p0 { background: #dc2626; }
	&.sev-p1 { background: #ea580c; }
	&.sev-p2 { background: #d97706; }
	&.sev-p3 { background: #2563eb; }
}
.chip-no {
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	color: var(--ah-ink-muted, #6b7280);
	flex-shrink: 0;
}
.chip-title {
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.chip-cnt {
	color: var(--ah-ink-muted, #6b7280);
	flex-shrink: 0;
}
.my-focus-actions {
	display: inline-flex;
	align-items: center;
	gap: 8px;
	flex-shrink: 0;
}
@container bubu-main (max-width: 1360px) {
	.kpi-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@container bubu-main (max-width: 960px) {
	.kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
	.charts-grid, .tables-grid { grid-template-columns: 1fr; }
}
@media (max-width: 1200px) {
	.kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
	.charts-grid, .tables-grid { grid-template-columns: 1fr; }
}
</style>
