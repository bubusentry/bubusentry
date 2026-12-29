<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	analyticsApi,
	type GovernanceReportRunItem,
	type GovernanceReportSubscriptionItem,
	type SlaMetricsResponse,
} from '/@/api/bubusentry/analytics';
import { notificationApi, type NotificationChannelItem } from '/@/api/bubusentry/oncall';
import MarkdownView from '/@/components/bubusentry/MarkdownView.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import { useScopedRequest } from '/@/composables/useScopedRequest';
import { useWorkspaceStore } from '/@/stores/workspace';

const { t } = useI18n();

const props = defineProps<{
	mode: 'sla' | 'reports';
	days: number;
}>();

const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);
const slaGuard = useScopedRequest(() => workspaceStore.activeWorkspaceId);
const subGuard = useScopedRequest(() => workspaceStore.activeWorkspaceId);
const runGuard = useScopedRequest(() => workspaceStore.activeWorkspaceId);

const timezoneOptions = computed(() => [
	{ label: t('message.bubu.analytics.sla.tzShanghai'), value: 'Asia/Shanghai' },
	{ label: t('message.bubu.analytics.sla.tzUtc'), value: 'UTC' },
	{ label: t('message.bubu.analytics.sla.tzSingapore'), value: 'Asia/Singapore' },
	{ label: t('message.bubu.analytics.sla.tzHongKong'), value: 'Asia/Hong_Kong' },
	{ label: t('message.bubu.analytics.sla.tzTokyo'), value: 'Asia/Tokyo' },
	{ label: t('message.bubu.analytics.sla.tzLondon'), value: 'Europe/London' },
	{ label: t('message.bubu.analytics.sla.tzNewYork'), value: 'America/New_York' },
	{ label: t('message.bubu.analytics.sla.tzLosAngeles'), value: 'America/Los_Angeles' },
]);

// SLA state
const slaLoading = ref(false);
const slaSaving = ref(false);
const slaMetrics = ref<SlaMetricsResponse | null>(null);
const slaBoardTab = ref<'team' | 'service'>('team');
const slaEnabled = ref(false);
const slaTargets = reactive<Record<string, { mtta_seconds: number | null; mttr_seconds: number | null }>>({
	P0: { mtta_seconds: 300, mttr_seconds: 1800 },
	P1: { mtta_seconds: 600, mttr_seconds: 3600 },
	P2: { mtta_seconds: 1800, mttr_seconds: 14400 },
	P3: { mtta_seconds: 3600, mttr_seconds: 28800 },
	P4: { mtta_seconds: null, mttr_seconds: null },
});

// Governance reports state
const subLoading = ref(false);
const subscriptions = ref<GovernanceReportSubscriptionItem[]>([]);
const subTotal = ref(0);
const subPage = ref(1);
const subPageSize = ref(20);
const channels = ref<NotificationChannelItem[]>([]);

const subDialogVisible = ref(false);
const editingSubId = ref<number | null>(null);
const subSaving = ref(false);
const subForm = reactive({
	name: '',
	description: '',
	period: 'weekly' as 'weekly' | 'monthly',
	schedule_day: 1,
	schedule_hour: 9,
	retry_grace_hours: 24,
	timezone_name: 'Asia/Shanghai',
	channel: null as number | null,
	include_sla: true,
	include_noise_top: true,
	include_open_postmortem_actions: true,
	is_active: true,
});

const runLoading = ref(false);
const runs = ref<GovernanceReportRunItem[]>([]);
const runTotal = ref(0);
const runPage = ref(1);
const runPageSize = ref(20);

const previewVisible = ref(false);
const previewTitle = ref('');
const previewMarkdown = ref('');
const sendingSubId = ref<number | null>(null);

const weekdayLabels = computed(() => [
	'',
	t('message.bubu.domain.time.mon'),
	t('message.bubu.domain.time.tue'),
	t('message.bubu.domain.time.wed'),
	t('message.bubu.domain.time.thu'),
	t('message.bubu.domain.time.fri'),
	t('message.bubu.domain.time.sat'),
	t('message.bubu.domain.time.sun'),
]);

function healthTagType(h: string): 'success' | 'warning' | 'danger' | 'info' {
	if (h === 'green') return 'success';
	if (h === 'amber') return 'warning';
	if (h === 'red') return 'danger';
	return 'info';
}

function healthLabel(h: string): string {
	if (h === 'green') return t('message.bubu.analytics.sla.healthGreen');
	if (h === 'amber') return t('message.bubu.analytics.sla.healthAmber');
	if (h === 'red') return t('message.bubu.analytics.sla.healthRed');
	return t('message.bubu.analytics.sla.healthNone');
}

function reportStatusLabel(status?: string | null): string {
	if (status === 'succeeded') return t('message.bubu.analytics.sla.statusSucceeded');
	if (status === 'failed') return t('message.bubu.analytics.sla.statusFailed');
	if (status === 'running') return t('message.bubu.analytics.sla.statusRunning');
	if (status === 'pending') return t('message.bubu.analytics.sla.statusPending');
	return status || '—';
}

async function fetchSla() {
	if (!workspaceStore.activeWorkspaceId) return;
	const token = slaGuard.begin();
	slaLoading.value = true;
	try {
		const [cfg, metrics] = await Promise.all([
			analyticsApi.getSlaConfig(),
			analyticsApi.getSlaMetrics(props.days),
		]);
		if (!slaGuard.isCurrent(token)) return;
		slaEnabled.value = Boolean(cfg.enabled);
		for (const sev of ['P0', 'P1', 'P2', 'P3', 'P4']) {
			const target = cfg.targets_json?.[sev];
			slaTargets[sev] = {
				mtta_seconds: target?.mtta_seconds ?? null,
				mttr_seconds: target?.mttr_seconds ?? null,
			};
		}
		slaMetrics.value = metrics;
	} finally {
		if (slaGuard.isCurrent(token)) slaLoading.value = false;
	}
}

async function saveSlaConfig() {
	slaSaving.value = true;
	try {
		await analyticsApi.saveSlaConfig({
			enabled: slaEnabled.value,
			targets_json: JSON.parse(JSON.stringify(slaTargets)),
		});
		ElMessage.success(t('message.bubu.analytics.sla.msgConfigSaved'));
		await fetchSla();
	} finally {
		slaSaving.value = false;
	}
}

async function handleExportSlaCsv() {
	const blob = await analyticsApi.exportSlaCsv(props.days);
	const url = URL.createObjectURL(blob);
	const a = document.createElement('a');
	a.href = url;
	a.download = `bubusentry_sla_${props.days}d.csv`;
	a.click();
	URL.revokeObjectURL(url);
	ElMessage.success(t('message.bubu.analytics.sla.msgCsvExported'));
}

async function fetchSubscriptions() {
	if (!workspaceStore.activeWorkspaceId) return;
	const token = subGuard.begin();
	subLoading.value = true;
	try {
		const [res, chRes] = await Promise.all([
			analyticsApi.listReportSubscriptions({ page: subPage.value, page_size: subPageSize.value }),
			notificationApi.listChannels({ page_size: 100 }).catch(() => ({ results: [] })),
		]);
		if (!subGuard.isCurrent(token)) return;
		subscriptions.value = res.results || [];
		subTotal.value = res.count || 0;
		channels.value = chRes.results || [];
	} finally {
		if (subGuard.isCurrent(token)) subLoading.value = false;
	}
}

async function fetchRuns() {
	if (!workspaceStore.activeWorkspaceId) return;
	const token = runGuard.begin();
	runLoading.value = true;
	try {
		const res = await analyticsApi.listReportRuns({ page: runPage.value, page_size: runPageSize.value });
		if (!runGuard.isCurrent(token)) return;
		runs.value = res.results || [];
		runTotal.value = res.count || 0;
	} finally {
		if (runGuard.isCurrent(token)) runLoading.value = false;
	}
}

function openCreateSub() {
	editingSubId.value = null;
	subForm.name = '';
	subForm.description = '';
	subForm.period = 'weekly';
	subForm.schedule_day = 1;
	subForm.schedule_hour = 9;
	subForm.retry_grace_hours = 24;
	subForm.timezone_name = 'Asia/Shanghai';
	subForm.channel = channels.value[0]?.id ?? null;
	subForm.include_sla = true;
	subForm.include_noise_top = true;
	subForm.include_open_postmortem_actions = true;
	subForm.is_active = true;
	subDialogVisible.value = true;
}

function openEditSub(row: GovernanceReportSubscriptionItem) {
	if (!canConfigure.value) return;
	editingSubId.value = row.id;
	subForm.name = row.name;
	subForm.description = row.description || '';
	subForm.period = row.period;
	subForm.schedule_day = row.schedule_day;
	subForm.schedule_hour = row.schedule_hour;
	subForm.retry_grace_hours = typeof row.retry_grace_hours === 'number' ? row.retry_grace_hours : 24;
	subForm.timezone_name = row.timezone_name || 'Asia/Shanghai';
	subForm.channel = row.channel;
	subForm.include_sla = row.include_sla;
	subForm.include_noise_top = row.include_noise_top;
	subForm.include_open_postmortem_actions = row.include_open_postmortem_actions;
	subForm.is_active = row.is_active;
	subDialogVisible.value = true;
}

async function saveSub() {
	if (!subForm.name.trim()) {
		ElMessage.warning(t('message.bubu.analytics.sla.msgSubNameRequired'));
		return;
	}
	subSaving.value = true;
	try {
		const payload = {
			name: subForm.name.trim(),
			description: subForm.description.trim(),
			period: subForm.period,
			schedule_day: subForm.schedule_day,
			schedule_hour: subForm.schedule_hour,
			retry_grace_hours: subForm.retry_grace_hours ?? 0,
			timezone_name: subForm.timezone_name,
			channel: subForm.channel,
			include_sla: subForm.include_sla,
			include_noise_top: subForm.include_noise_top,
			include_open_postmortem_actions: subForm.include_open_postmortem_actions,
			is_active: subForm.is_active,
		};
		if (editingSubId.value) {
			await analyticsApi.updateReportSubscription(editingSubId.value, payload);
			ElMessage.success(t('message.bubu.analytics.sla.msgSubUpdated'));
		} else {
			await analyticsApi.createReportSubscription(payload);
			ElMessage.success(t('message.bubu.analytics.sla.msgSubCreated'));
		}
		subDialogVisible.value = false;
		await fetchSubscriptions();
	} finally {
		subSaving.value = false;
	}
}

async function deleteSub(row: GovernanceReportSubscriptionItem) {
	await ElMessageBox.confirm(
		t('message.bubu.analytics.sla.confirmDeleteSubMsg', { name: row.name }),
		t('message.bubu.analytics.sla.confirmDeleteSubTitle'),
		{ type: 'warning' }
	);
	await analyticsApi.removeReportSubscription(row.id);
	ElMessage.success(t('message.bubu.analytics.sla.msgSubDeleted'));
	await fetchSubscriptions();
}

async function handlePreviewSub(row: GovernanceReportSubscriptionItem) {
	const res = await analyticsApi.previewReportSubscription(row.id);
	previewTitle.value = t('message.bubu.analytics.sla.previewSubTitle', { name: row.name });
	previewMarkdown.value = res.markdown;
	previewVisible.value = true;
}

async function handleInstantPreview(period: 'weekly' | 'monthly') {
	const res = await analyticsApi.instantReportPreview(period);
	previewTitle.value =
		period === 'monthly'
			? t('message.bubu.analytics.sla.previewInstantMonthly')
			: t('message.bubu.analytics.sla.previewInstantWeekly');
	previewMarkdown.value = res.markdown;
	previewVisible.value = true;
}

async function handleSendNow(row: GovernanceReportSubscriptionItem) {
	sendingSubId.value = row.id;
	try {
		const run = await analyticsApi.sendReportSubscriptionNow(row.id);
		if (run.status === 'succeeded') {
			ElMessage.success(
				t('message.bubu.analytics.sla.msgSendSuccess', {
					channel: run.channel_name || t('message.bubu.analytics.sla.targetChannelFallback'),
				})
			);
		} else {
			ElMessage.warning(
				t('message.bubu.analytics.sla.msgSendFailed', {
					err: run.error_msg || t('message.bubu.analytics.sla.msgSendFailedFallback'),
				})
			);
		}
		await Promise.all([fetchSubscriptions(), fetchRuns()]);
	} finally {
		sendingSubId.value = null;
	}
}

async function openRunDetail(row: GovernanceReportRunItem) {
	const detail = await analyticsApi.getReportRun(row.id);
	previewTitle.value = `${detail.subscription_name} · ${detail.created_at}`;
	previewMarkdown.value = detail.markdown_body || t('message.bubu.analytics.sla.emptyReportBody');
	previewVisible.value = true;
}

function loadByMode() {
	if (props.mode === 'sla') {
		fetchSla();
	} else {
		fetchSubscriptions();
		fetchRuns();
	}
}

watch(() => [props.mode, props.days, workspaceStore.activeWorkspaceId], loadByMode);
onMounted(loadByMode);
</script>

<template>
	<div v-if="mode === 'sla'" v-loading="slaLoading" class="sla-wrap">
		<el-card shadow="never" class="surface-card" style="margin-bottom: 14px">
			<template #header>
				<div class="card-head">
					<span>{{ t('message.bubu.analytics.sla.configTitle') }}</span>
					<div style="display: flex; gap: 10px; align-items: center">
						<el-switch
							v-model="slaEnabled"
							:disabled="!canConfigure"
							:active-text="t('message.bubu.analytics.sla.switchActive')"
							:inactive-text="t('message.bubu.analytics.sla.switchInactive')"
						/>
						<el-button size="small" @click="handleExportSlaCsv">{{ t('message.bubu.analytics.sla.exportCsvBtn') }}</el-button>
						<el-button v-if="canConfigure" size="small" type="primary" :loading="slaSaving" @click="saveSlaConfig">
							{{ t('message.bubu.analytics.sla.saveConfigBtn') }}
						</el-button>
					</div>
				</div>
			</template>

			<el-alert
				v-if="!slaEnabled"
				type="info"
				:closable="false"
				show-icon
				:title="t('message.bubu.analytics.sla.disabledAlert')"
				style="margin-bottom: 12px"
			/>

			<div class="target-grid">
				<div v-for="sev in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="sev" class="target-box">
					<div class="target-sev">{{ sev }}</div>
					<div class="target-row">
						<span>{{ t('message.bubu.analytics.sla.mttaTargetLabel') }}</span>
						<el-input-number
							v-model="slaTargets[sev].mtta_seconds"
							:disabled="!canConfigure"
							:min="0"
							:step="60"
							size="small"
							controls-position="right"
							style="width: 110px"
						/>
					</div>
					<div class="target-row">
						<span>{{ t('message.bubu.analytics.sla.mttrTargetLabel') }}</span>
						<el-input-number
							v-model="slaTargets[sev].mttr_seconds"
							:disabled="!canConfigure"
							:min="0"
							:step="300"
							size="small"
							controls-position="right"
							style="width: 110px"
						/>
					</div>
				</div>
			</div>
		</el-card>

		<div v-if="slaMetrics" class="sla-kpi-grid">
			<div class="kpi-tile">
				<div class="kpi-lbl">{{ t('message.bubu.analytics.sla.kpiIncidentCount', { days }) }}</div>
				<div class="kpi-num">{{ slaMetrics.overall.incident_count }}</div>
			</div>
			<div class="kpi-tile">
				<div class="kpi-lbl">{{ t('message.bubu.analytics.sla.kpiMttaRate') }}</div>
				<div class="kpi-num">
					{{ slaMetrics.overall.mtta_rate !== null ? `${slaMetrics.overall.mtta_rate}%` : '—' }}
				</div>
				<el-tag size="small" :type="healthTagType(slaMetrics.overall.mtta_health)">
					{{
						t('message.bubu.analytics.sla.breachedBadge', {
							label: healthLabel(slaMetrics.overall.mtta_health),
							count: slaMetrics.overall.mtta_breached,
						})
					}}
				</el-tag>
			</div>
			<div class="kpi-tile">
				<div class="kpi-lbl">{{ t('message.bubu.analytics.sla.kpiMttrRate') }}</div>
				<div class="kpi-num">
					{{ slaMetrics.overall.mttr_rate !== null ? `${slaMetrics.overall.mttr_rate}%` : '—' }}
				</div>
				<el-tag size="small" :type="healthTagType(slaMetrics.overall.mttr_health)">
					{{
						t('message.bubu.analytics.sla.breachedBadge', {
							label: healthLabel(slaMetrics.overall.mttr_health),
							count: slaMetrics.overall.mttr_breached,
						})
					}}
				</el-tag>
			</div>
		</div>

		<el-card shadow="never" class="surface-card" style="margin-bottom: 14px">
			<template #header>
				<span>{{ t('message.bubu.analytics.sla.bySeverityTitle') }}</span>
			</template>
			<el-table :data="slaMetrics?.by_severity || []" size="small" border stripe>
				<el-table-column prop="severity" :label="t('message.bubu.analytics.sla.colSeverity')" width="76" align="center" />
				<el-table-column prop="incident_count" :label="t('message.bubu.analytics.sla.colIncidentCount')" width="84" align="right" />
				<el-table-column :label="t('message.bubu.analytics.sla.colMttaTargetMet')" min-width="180">
					<template #default="{ row }">
						<span>{{ row.mtta_target_seconds ? `${row.mtta_target_seconds}s` : t('message.bubu.analytics.sla.targetUnset') }}</span>
						<span style="margin-left: 8px; color: var(--ah-ink-muted, #64748b)">({{ row.mtta_met }}/{{ row.mtta_measured }})</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.analytics.sla.colMttaRate')" width="150">
					<template #default="{ row }">
						<el-tag size="small" :type="healthTagType(row.mtta_health)">
							{{ row.mtta_rate !== null ? `${row.mtta_rate}%` : '—' }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.analytics.sla.colMttrTargetMet')" min-width="180">
					<template #default="{ row }">
						<span>{{ row.mttr_target_seconds ? `${row.mttr_target_seconds}s` : t('message.bubu.analytics.sla.targetUnset') }}</span>
						<span style="margin-left: 8px; color: var(--ah-ink-muted, #64748b)">({{ row.mttr_met }}/{{ row.mttr_measured }})</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.analytics.sla.colMttrRate')" width="150">
					<template #default="{ row }">
						<el-tag size="small" :type="healthTagType(row.mttr_health)">
							{{ row.mttr_rate !== null ? `${row.mttr_rate}%` : '—' }}
						</el-tag>
					</template>
				</el-table-column>
			</el-table>
		</el-card>

		<el-card shadow="never" class="surface-card">
			<template #header>
				<div class="card-head">
					<span>{{ t('message.bubu.analytics.sla.rankingTitle') }}</span>
					<el-radio-group v-model="slaBoardTab" size="small">
						<el-radio-button value="team">{{ t('message.bubu.analytics.sla.rankByTeam') }}</el-radio-button>
						<el-radio-button value="service">{{ t('message.bubu.analytics.sla.rankByService') }}</el-radio-button>
					</el-radio-group>
				</div>
			</template>
			<el-table :data="slaBoardTab === 'team' ? slaMetrics?.by_team || [] : slaMetrics?.by_service || []" size="small" border stripe>
				<el-table-column
					prop="name"
					:label="slaBoardTab === 'team' ? t('message.bubu.analytics.sla.colTeam') : t('message.bubu.analytics.sla.colService')"
					min-width="160"
				/>
				<el-table-column prop="incident_count" :label="t('message.bubu.analytics.sla.colIncidentCount')" width="84" align="right" />
				<el-table-column prop="breached_total" :label="t('message.bubu.analytics.sla.colBreachedTotal')" width="100" align="right" />
				<el-table-column :label="t('message.bubu.analytics.sla.colMttaRate')" width="120">
					<template #default="{ row }">{{ row.mtta_rate !== null ? `${row.mtta_rate}%` : '—' }}</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.analytics.sla.colMttrRate')" width="120">
					<template #default="{ row }">{{ row.mttr_rate !== null ? `${row.mttr_rate}%` : '—' }}</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.analytics.sla.colHealth')" width="130">
					<template #default="{ row }">
						<el-tag size="small" :type="healthTagType(row.health)">{{ healthLabel(row.health) }}</el-tag>
					</template>
				</el-table-column>
			</el-table>
		</el-card>
	</div>

	<div v-else class="reports-wrap">
		<el-card shadow="never" class="surface-card" style="margin-bottom: 14px">
			<template #header>
				<div class="card-head">
					<span>{{ t('message.bubu.analytics.sla.subsTitle') }}</span>
					<div style="display: flex; gap: 8px">
						<el-button size="small" @click="handleInstantPreview('weekly')">{{ t('message.bubu.analytics.sla.previewWeeklyBtn') }}</el-button>
						<el-button size="small" @click="handleInstantPreview('monthly')">{{ t('message.bubu.analytics.sla.previewMonthlyBtn') }}</el-button>
						<el-button v-if="canConfigure" size="small" type="primary" @click="openCreateSub">
							{{ t('message.bubu.analytics.sla.createSubBtn') }}
						</el-button>
					</div>
				</div>
			</template>

			<el-table
				:data="subscriptions"
				v-loading="subLoading"
				size="small"
				border
				stripe
				:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
				@row-dblclick="openEditSub"
			>
				<el-table-column prop="name" :label="t('message.bubu.analytics.sla.colSubName')" min-width="180" />
				<el-table-column :label="t('message.bubu.analytics.sla.colSchedule')" width="215">
					<template #default="{ row }">
						<div>
							<el-tag size="small" effect="plain">
								{{
									row.period === 'monthly'
										? t('message.bubu.analytics.sla.periodMonthlyTag')
										: t('message.bubu.analytics.sla.periodWeeklyTag')
								}}
							</el-tag>
							<span style="margin-left: 6px; font-size: 12px">
								{{
									row.period === 'monthly'
										? t('message.bubu.analytics.sla.monthlyDay', { day: row.schedule_day })
										: weekdayLabels[row.schedule_day]
								}}
								{{ String(row.schedule_hour).padStart(2, '0') }}:00
							</span>
						</div>
						<div style="font-size: 11px; color: var(--ah-ink-muted, #64748b); margin-top: 2px">
							{{ t('message.bubu.analytics.sla.timezoneMeta', { tz: row.timezone_name || 'Asia/Shanghai' }) }}
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.analytics.sla.colRetryGrace')" width="95" align="center">
					<template #default="{ row }">
						<el-tag size="small" :type="(row.retry_grace_hours ?? 24) === 0 ? 'info' : 'warning'" effect="plain">
							{{ row.retry_grace_hours ?? 24 }}h
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column prop="channel_name" :label="t('message.bubu.analytics.sla.colChannel')" min-width="150" />
				<el-table-column :label="t('message.bubu.analytics.sla.colLastSent')" min-width="170">
					<template #default="{ row }">
						<div v-if="row.last_sent_at">
							<el-tag size="small" :type="row.last_status === 'succeeded' ? 'success' : 'danger'">
								{{ reportStatusLabel(row.last_status) }}
							</el-tag>
							<span style="margin-left: 6px; font-size: 12px">{{ row.last_sent_at }}</span>
						</div>
						<span v-else style="color: var(--ah-ink-muted, #94a3b8); font-size: 12px">{{ t('message.bubu.analytics.sla.neverSent') }}</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.analytics.sla.colActions')" width="245" fixed="right">
					<template #default="{ row }">
						<el-button link type="primary" @click="handlePreviewSub(row)">{{ t('message.bubu.domain.actions.preview') }}</el-button>
						<el-button
							v-if="canConfigure"
							link
							type="success"
							:loading="sendingSubId === row.id"
							@click="handleSendNow(row)"
						>
							{{ t('message.bubu.analytics.sla.sendNowBtn') }}
						</el-button>
						<el-button v-if="canConfigure" link type="primary" @click="openEditSub(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
						<el-button v-if="canConfigure" link type="danger" @click="deleteSub(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar v-model:page="subPage" v-model:page-size="subPageSize" :total="subTotal" @change="fetchSubscriptions" />
		</el-card>

		<el-card shadow="never" class="surface-card">
			<template #header>
				<span>{{ t('message.bubu.analytics.sla.runsTitle') }}</span>
			</template>
			<el-table :data="runs" v-loading="runLoading" size="small" border stripe style="cursor: pointer" @row-click="openRunDetail">
				<el-table-column prop="subscription_name" :label="t('message.bubu.analytics.sla.colSubName')" min-width="180" />
				<el-table-column prop="channel_name" :label="t('message.bubu.analytics.sla.colChannelShort')" width="160" />
				<el-table-column :label="t('message.bubu.analytics.sla.colStatus')" width="100">
					<template #default="{ row }">
						<el-tag size="small" :type="row.status === 'succeeded' ? 'success' : 'danger'">
							{{ reportStatusLabel(row.status) }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column prop="triggered_by_name" :label="t('message.bubu.analytics.sla.colTrigger')" width="130" />
				<el-table-column prop="error_msg" :label="t('message.bubu.analytics.sla.colError')" min-width="180" show-overflow-tooltip />
				<el-table-column prop="created_at" :label="t('message.bubu.analytics.sla.colSentAt')" width="168" />
			</el-table>
			<PaginationBar v-model:page="runPage" v-model:page-size="runPageSize" :total="runTotal" @change="fetchRuns" />
		</el-card>

		<!-- Create/Edit Subscription Dialog -->
		<el-dialog
			v-model="subDialogVisible"
			:title="editingSubId ? t('message.bubu.analytics.sla.editSubTitle') : t('message.bubu.analytics.sla.createSubTitle')"
			width="560px"
		>
			<el-form label-width="125px" size="small">
				<el-form-item :label="t('message.bubu.analytics.sla.fieldSubName')" required>
					<el-input v-model="subForm.name" :placeholder="t('message.bubu.analytics.sla.fieldSubNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.analytics.sla.fieldPeriod')">
					<el-radio-group v-model="subForm.period">
						<el-radio-button value="weekly">{{ t('message.bubu.analytics.sla.periodWeeklyOpt') }}</el-radio-button>
						<el-radio-button value="monthly">{{ t('message.bubu.analytics.sla.periodMonthlyOpt') }}</el-radio-button>
					</el-radio-group>
				</el-form-item>
				<el-form-item
					:label="subForm.period === 'weekly' ? t('message.bubu.analytics.sla.fieldWeeklyDay') : t('message.bubu.analytics.sla.fieldMonthlyDay')"
				>
					<el-select v-if="subForm.period === 'weekly'" v-model="subForm.schedule_day" style="width: 140px">
						<el-option v-for="d in [1, 2, 3, 4, 5, 6, 7]" :key="d" :label="weekdayLabels[d]" :value="d" />
					</el-select>
					<el-input-number v-else v-model="subForm.schedule_day" :min="1" :max="28" style="width: 120px" />
					<span style="margin: 0 8px">{{ t('message.bubu.analytics.sla.fieldHourSuffix') }}</span>
					<el-input-number v-model="subForm.schedule_hour" :min="0" :max="23" style="width: 110px" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.analytics.sla.fieldRetryGrace')">
					<el-input-number v-model="subForm.retry_grace_hours" :min="0" :max="168" style="width: 120px" />
					<div class="field-help">{{ t('message.bubu.analytics.sla.fieldRetryGraceHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.analytics.sla.fieldTimezone')" required>
					<el-select
						v-model="subForm.timezone_name"
						filterable
						allow-create
						default-first-option
						:placeholder="t('message.bubu.analytics.sla.fieldTimezonePlaceholder')"
						style="width: 100%"
					>
						<el-option v-for="tz in timezoneOptions" :key="tz.value" :label="tz.label" :value="tz.value" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.analytics.sla.fieldChannel')" required>
					<el-select
						v-model="subForm.channel"
						:placeholder="t('message.bubu.analytics.sla.fieldChannelPlaceholder')"
						style="width: 100%"
					>
						<el-option v-for="c in channels" :key="c.id" :label="`${c.name} (${c.channel_type})`" :value="c.id" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.analytics.sla.fieldSections')">
					<el-checkbox v-model="subForm.include_sla">{{ t('message.bubu.analytics.sla.secSla') }}</el-checkbox>
					<el-checkbox v-model="subForm.include_noise_top">{{ t('message.bubu.analytics.sla.secNoiseTop') }}</el-checkbox>
					<el-checkbox v-model="subForm.include_open_postmortem_actions">
						{{ t('message.bubu.analytics.sla.secPostmortemActions') }}
					</el-checkbox>
				</el-form-item>
				<el-form-item :label="t('message.bubu.analytics.sla.fieldActive')">
					<el-switch v-model="subForm.is_active" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="subDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="subSaving" @click="saveSub">{{ t('message.bubu.analytics.sla.saveSubBtn') }}</el-button>
			</template>
		</el-dialog>

		<!-- Report Markdown Preview Drawer -->
		<el-drawer
			v-model="previewVisible"
			:title="previewTitle || t('message.bubu.analytics.sla.previewDefaultTitle')"
			size="620px"
		>
			<MarkdownView :content="previewMarkdown" />
		</el-drawer>
	</div>
</template>

<style scoped lang="scss">
.surface-card {
	border: 1px solid var(--ah-border, #e2e6ec);
}
.card-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	font-weight: 600;
}
.target-grid {
	display: grid;
	grid-template-columns: repeat(auto-fit, minmax(195px, 1fr));
	gap: 10px;
}
.target-box {
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #f8fafc);
}
.target-sev {
	font-weight: 700;
	font-size: 13.5px;
	color: var(--ah-ink-strong, #0f172a);
	margin-bottom: 8px;
}
.target-row {
	display: flex;
	justify-content: space-between;
	align-items: center;
	font-size: 12px;
	color: var(--ah-ink-secondary, #475569);
	margin-top: 6px;
}
.sla-kpi-grid {
	display: grid;
	grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
	gap: 12px;
	margin-bottom: 14px;
}
.kpi-tile {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: 8px;
	padding: 14px 16px;
}
.kpi-lbl {
	font-size: 12.5px;
	color: var(--ah-ink-muted, #64748b);
}
.kpi-num {
	font-size: 24px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	margin: 6px 0;
}
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 4px;
	line-height: 1.4;
}
</style>
