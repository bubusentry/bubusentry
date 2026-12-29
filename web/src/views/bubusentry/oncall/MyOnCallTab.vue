<script setup lang="ts">
import { onMounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { oncallApi, type MyShiftBlock, type MyShiftsResponse } from '/@/api/bubusentry/oncall';
import { useWorkspaceStore } from '/@/stores/workspace';

const props = defineProps<{
	getWorkspaceScopeGen?: () => number;
}>();

const { t } = useI18n();

const emit = defineEmits<{
	(e: 'request-override', shift: MyShiftBlock): void;
	(e: 'open-schedule', scheduleId: number): void;
}>();

const router = useRouter();
const workspaceStore = useWorkspaceStore();

const loading = ref(false);
const exporting = ref(false);
const daysRange = ref(30);
const data = ref<MyShiftsResponse | null>(null);

let localScopeGen = 0;
let shiftsFetchGen = 0;
let exportGen = 0;

function currentScopeGen(): number {
	return props.getWorkspaceScopeGen ? props.getWorkspaceScopeGen() : localScopeGen;
}

function isScopeCurrent(wsId: number | null, scopeGen: number): boolean {
	return Boolean(wsId) && wsId === workspaceStore.activeWorkspaceId && scopeGen === currentScopeGen();
}

function resetWorkspaceState() {
	localScopeGen += 1;
	shiftsFetchGen += 1;
	exportGen += 1;
	loading.value = false;
	exporting.value = false;
	data.value = null;
}

async function fetchMyShifts() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) {
		resetWorkspaceState();
		return;
	}
	const scopeGen = currentScopeGen();
	const gen = ++shiftsFetchGen;
	loading.value = true;
	try {
		const res = await oncallApi.myShifts({ days: daysRange.value });
		if (!isScopeCurrent(wsId, scopeGen) || gen !== shiftsFetchGen) return;
		data.value = res;
	} catch {
		if (!isScopeCurrent(wsId, scopeGen) || gen !== shiftsFetchGen) return;
		data.value = null;
	} finally {
		if (isScopeCurrent(wsId, scopeGen) && gen === shiftsFetchGen) {
			loading.value = false;
		}
	}
}

async function handleExportIcs() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	const scopeGen = currentScopeGen();
	const gen = ++exportGen;
	exporting.value = true;
	try {
		const blob = await oncallApi.downloadMyShiftsIcs(Math.max(daysRange.value, 60));
		if (!isScopeCurrent(wsId, scopeGen) || gen !== exportGen) return;
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = `bubusentry-my-oncall-${daysRange.value}d.ics`;
		document.body.appendChild(a);
		a.click();
		document.body.removeChild(a);
		URL.revokeObjectURL(url);
		ElMessage.success(t('message.bubu.oncallSub.my.exportIcsSuccess'));
	} finally {
		if (isScopeCurrent(wsId, scopeGen) && gen === exportGen) {
			exporting.value = false;
		}
	}
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		resetWorkspaceState();
		if (wsId) fetchMyShifts();
	}
);

watch(daysRange, () => {
	if (workspaceStore.activeWorkspaceId) fetchMyShifts();
});

onMounted(() => {
	fetchMyShifts();
});

defineExpose({ fetchMyShifts, resetWorkspaceState });
</script>

<template>
	<div class="my-oncall-wrap" v-loading="loading">
		<!-- Active Now Status Banner -->
		<div
			class="status-banner"
			:class="data && data.active_now.length > 0 ? 'is-active' : 'is-idle'"
		>
			<div class="banner-left">
				<span class="pulse-dot" />
				<div>
					<div class="banner-title">
						<template v-if="data && data.active_now.length > 0">
							{{ t('message.bubu.oncallSub.my.activeNowTitle', { count: data.active_now.length }) }}
						</template>
						<template v-else>
							{{ t('message.bubu.oncallSub.my.idleNowTitle') }}
						</template>
					</div>
					<div v-if="data && data.active_now.length > 0" class="banner-tags">
						<el-tag
							v-for="item in data.active_now"
							:key="item.schedule_id"
							size="small"
							type="success"
							effect="dark"
							style="cursor: pointer"
							@click="emit('open-schedule', item.schedule_id)"
						>
							{{ item.schedule_name }} · {{ item.layer_name }}
						</el-tag>
					</div>
				</div>
			</div>
			<div class="banner-actions">
				<el-radio-group v-model="daysRange" size="small">
					<el-radio-button :value="14">{{ t('message.bubu.oncallSub.my.nextDays', { days: 14 }) }}</el-radio-button>
					<el-radio-button :value="30">{{ t('message.bubu.oncallSub.my.nextDays', { days: 30 }) }}</el-radio-button>
					<el-radio-button :value="60">{{ t('message.bubu.oncallSub.my.nextDays', { days: 60 }) }}</el-radio-button>
				</el-radio-group>
				<el-button size="small" @click="fetchMyShifts">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
				<el-button size="small" plain @click="router.push({ path: '/bubusentry/notifications', query: { tab: 'prefs' } })">
					{{ t('message.bubu.oncallSub.my.notifPrefsBtn') }}
				</el-button>
				<el-button type="primary" size="small" :loading="exporting" @click="handleExportIcs">
					{{ t('message.bubu.oncallSub.my.exportIcsBtn') }}
				</el-button>
			</div>
		</div>

		<!-- KPI Summary Cards -->
		<div class="kpi-grid">
			<div class="kpi-card">
				<div class="kpi-label">{{ t('message.bubu.oncallSub.my.kpiActiveSchedules') }}</div>
				<div class="kpi-val">{{ data?.summary.active_schedule_count ?? 0 }}</div>
			</div>
			<div class="kpi-card">
				<div class="kpi-label">{{ t('message.bubu.oncallSub.my.kpiUpcomingShifts', { days: daysRange }) }}</div>
				<div class="kpi-val">{{ data?.summary.upcoming_shift_count ?? 0 }}</div>
			</div>
			<div class="kpi-card">
				<div class="kpi-label">{{ t('message.bubu.oncallSub.my.kpiPrimaryDays') }}</div>
				<div class="kpi-val is-primary">{{ t('message.bubu.oncallSub.my.daysUnit', { count: data?.summary.primary_days ?? 0 }) }}</div>
			</div>
			<div class="kpi-card">
				<div class="kpi-label">{{ t('message.bubu.oncallSub.my.kpiBackupDays') }}</div>
				<div class="kpi-val is-sub">{{ t('message.bubu.oncallSub.my.daysUnit', { count: data?.summary.backup_days ?? 0 }) }}</div>
			</div>
		</div>

		<!-- Aggregated Shifts Table -->
		<el-table :data="data?.shifts || []" border stripe>
			<el-table-column :label="t('message.bubu.oncallSub.my.colSchedule')" min-width="200">
				<template #default="{ row }">
					<el-button link type="primary" @click="emit('open-schedule', row.schedule_id)">
						{{ row.schedule_name }}
					</el-button>
					<span v-if="row.team_name" class="team-tag">{{ row.team_name }}</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.my.colRole')" width="130" align="center">
				<template #default="{ row }">
					<el-tag v-if="row.is_override" size="small" type="warning" effect="dark">{{ t('message.bubu.oncallSub.my.roleOverride') }}</el-tag>
					<el-tag v-else-if="row.role === 'primary'" size="small" type="primary" effect="light">
						{{ row.layer_name || t('message.bubu.oncallSub.my.rolePrimary') }}
					</el-tag>
					<el-tag v-else size="small" type="info" effect="plain">{{ row.layer_name || t('message.bubu.oncallSub.my.roleBackup') }}</el-tag>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.my.colDateRange')" width="230">
				<template #default="{ row }">
					<span class="mono">{{ row.start_date }}</span>
					<span style="margin: 0 6px; color: #94a3b8">→</span>
					<span class="mono">{{ row.end_date }}</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.my.colDuration')" width="96" align="center">
				<template #default="{ row }">
					<span class="mono">{{ t('message.bubu.oncallSub.my.daysUnit', { count: row.days_count }) }}</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.my.colHandoff')" width="110" align="center">
				<template #default="{ row }">
					<span class="mono">{{ String(row.handoff_hour).padStart(2, '0') }}:00</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.my.colNote')" min-width="160" show-overflow-tooltip>
				<template #default="{ row }">
					<span v-if="row.override_reason">{{ row.override_reason }}</span>
					<span v-else class="muted">-</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.my.colActions')" width="150" fixed="right">
				<template #default="{ row }">
					<el-button link type="warning" @click="emit('request-override', row)">{{ t('message.bubu.oncallSub.my.requestOverrideBtn') }}</el-button>
					<el-button link type="primary" @click="emit('open-schedule', row.schedule_id)">{{ t('message.bubu.oncallSub.my.viewCalendarBtn') }}</el-button>
				</template>
			</el-table-column>
		</el-table>
	</div>
</template>

<style scoped lang="scss">
.status-banner {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	flex-wrap: wrap;
	padding: 14px 16px;
	border-radius: 10px;
	margin-bottom: 14px;
	border: 1px solid var(--ah-border, #e2e8f0);
	background: var(--ah-surface-subtle, #f8fafc);
	&.is-active {
		background: rgba(16, 185, 129, 0.12);
		border-color: rgba(16, 185, 129, 0.35);
		.pulse-dot {
			background: #10b981;
			box-shadow: 0 0 0 4px rgba(16, 185, 129, 0.2);
		}
	}
	&.is-idle {
		.pulse-dot {
			background: #94a3b8;
		}
	}
}
.banner-left {
	display: flex;
	align-items: center;
	gap: 12px;
}
.pulse-dot {
	width: 10px;
	height: 10px;
	border-radius: 50%;
	flex-shrink: 0;
}
.banner-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.banner-tags {
	display: flex;
	gap: 6px;
	flex-wrap: wrap;
	margin-top: 6px;
}
.banner-actions {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.kpi-grid {
	display: grid;
	grid-template-columns: repeat(4, minmax(0, 1fr));
	gap: 12px;
	margin-bottom: 14px;
}
@container bubu-main (max-width: 1060px) {
	.kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@container bubu-main (max-width: 640px) {
	.kpi-grid { grid-template-columns: 1fr; }
}
.kpi-card {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 12px 14px;
}
.kpi-label {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-bottom: 4px;
}
.kpi-val {
	font-size: 22px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	&.is-primary {
		color: #4f46e5;
	}
	&.is-sub {
		color: var(--ah-ink-secondary, #475569);
	}
}
.team-tag {
	margin-left: 6px;
	font-size: 11px;
	color: var(--ah-ink-muted, #64748b);
	background: var(--ah-surface-subtle, #f1f5f9);
	padding: 1px 6px;
	border-radius: 4px;
}
.muted {
	color: #94a3b8;
	font-size: 12px;
}
.mono {
	font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
}
</style>
