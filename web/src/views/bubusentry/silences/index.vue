<script setup lang="ts">
import { computed, nextTick, onActivated, onDeactivated, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { silenceApi, type SilenceMode, type SilenceRuleItem } from '/@/api/bubusentry/alert';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { weekdayLabel } from '/@/utils/bubuDomainI18n';
import { consumeRuleDraftPrefill } from '/@/utils/ruleDraftPrefill';
import SilenceRuleDialog from './SilenceRuleDialog.vue';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();

const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);
const loading = ref(false);
const rules = ref<SilenceRuleItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const filterMaintenance = ref<'all' | 'maintenance' | 'silence'>('all');
const searchQuery = ref('');

const dialogRef = ref<InstanceType<typeof SilenceRuleDialog> | null>(null);

let workspaceScopeGen = 0;
let fetchGen = 0;

function invalidateWorkspaceState() {
	workspaceScopeGen += 1;
	fetchGen += 1;
	loading.value = false;
	rules.value = [];
	total.value = 0;
	page.value = 1;
	dialogRef.value?.resetWorkspaceState?.();
}

function getModeLabel(mode: string): string {
	switch (mode) {
		case 'once':
			return t('message.bubu.silences.modeOnce');
		case 'weekly':
			return t('message.bubu.silences.modeWeekly');
		case 'monthly':
			return t('message.bubu.silences.modeMonthly');
		case 'cron':
			return t('message.bubu.silences.modeCron');
		case 'eternal':
			return t('message.bubu.silences.modeEternal');
		default:
			return mode;
	}
}

function formatDays(mode: SilenceMode, days: number[] | undefined): string {
	if (!days || days.length === 0) return '-';
	const sep = t('message.bubu.silences.listSeparator');
	if (mode === 'weekly') {
		return days.map((d) => weekdayLabel(d)).join(sep);
	}
	return days.map((d) => t('message.bubu.silences.monthDay', { day: d })).join(sep);
}

function fmtIso(val: string | null | undefined): string {
	if (!val) return t('message.bubu.silences.foreverLabel');
	return val.replace('T', ' ').slice(0, 16);
}

function ruleStatusMeta(row: SilenceRuleItem): { label: string; type: 'warning' | 'info' | 'primary' } {
	if (!row.is_active) return { label: t('message.bubu.domain.actions.disabled'), type: 'info' };
	if (row.is_currently_effective) return { label: t('message.bubu.silences.statusActive'), type: 'warning' };
	if (row.mode === 'once') {
		const nowMs = Date.now();
		const endsMs = row.ends_at ? new Date(row.ends_at.replace(' ', 'T')).getTime() : NaN;
		if (!Number.isNaN(endsMs) && endsMs < nowMs) return { label: t('message.bubu.silences.statusExpired'), type: 'info' };
		const startsMs = row.starts_at ? new Date(row.starts_at.replace(' ', 'T')).getTime() : NaN;
		if (!Number.isNaN(startsMs) && startsMs > nowMs) return { label: t('message.bubu.silences.statusPending'), type: 'primary' };
	}
	return { label: t('message.bubu.silences.statusInactiveWindow'), type: 'info' };
}

async function fetchRules(resetPage = false) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScope = workspaceScopeGen;
	if (resetPage) page.value = 1;
	const myFetch = ++fetchGen;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: page.value, page_size: pageSize.value };
		if (filterMaintenance.value === 'maintenance') params.is_maintenance = true;
		else if (filterMaintenance.value === 'silence') params.is_maintenance = false;
		if (searchQuery.value.trim()) params.search = searchQuery.value.trim();
		const res = await silenceApi.list(params);
		if (reqScope !== workspaceScopeGen || myFetch !== fetchGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		rules.value = res.results || [];
		total.value = res.count || 0;
	} finally {
		if (reqScope === workspaceScopeGen && myFetch === fetchGen && reqWsId === workspaceStore.activeWorkspaceId) {
			loading.value = false;
		}
	}
}

async function toggleActive(row: SilenceRuleItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canHandle.value) return;
	const reqScope = workspaceScopeGen;
	const nextActive = row.is_active;
	try {
		await silenceApi.update(row.id, { is_active: nextActive });
		if (reqScope !== workspaceScopeGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		ElMessage.success(nextActive ? t('message.bubu.domain.actions.enabled') : t('message.bubu.domain.actions.disabled'));
		await fetchRules();
	} catch {
		if (reqScope === workspaceScopeGen && reqWsId === workspaceStore.activeWorkspaceId) {
			row.is_active = !nextActive;
		}
	}
}

async function deleteRule(row: SilenceRuleItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canHandle.value) return;
	const reqScope = workspaceScopeGen;
	await ElMessageBox.confirm(
		t('message.bubu.silences.deleteConfirm', { name: row.name }),
		t('message.bubu.silences.deleteTitle'),
		{ type: 'warning' }
	);
	if (reqScope !== workspaceScopeGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
	await silenceApi.remove(row.id);
	if (reqScope !== workspaceScopeGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchRules();
}

function viewSilencedAlerts(row: SilenceRuleItem) {
	router.push({
		path: '/bubusentry/alerts',
		query: {
			silenced: '1',
			silenced_by_rule: String(row.id),
			silenced_rule_name: row.name,
		},
	});
}

async function applyPendingPrefill() {
	if (!route.query.prefill) return;
	const wsId = workspaceStore.activeWorkspaceId;
	const draft = consumeRuleDraftPrefill('silence', wsId);
	const nextQuery = { ...route.query };
	delete nextQuery.prefill;
	router.replace({ path: '/bubusentry/silences', query: nextQuery });
	if (!draft || !canHandle.value) return;
	await nextTick();
	dialogRef.value?.openCreate({
		name: draft.suggestedName,
		matchers: draft.matchers,
		sourceLabel: draft.sourceLabel,
	});
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		invalidateWorkspaceState();
		if (wsId) fetchRules(true);
	}
);

watch(
	() => route.query.prefill,
	(val) => {
		if (val && route.path === '/bubusentry/silences' && workspaceStore.activeWorkspaceId) {
			applyPendingPrefill();
		}
	}
);

onDeactivated(() => {
	dialogRef.value?.close?.();
});

onActivated(() => {
	if (route.query.prefill && workspaceStore.activeWorkspaceId) {
		applyPendingPrefill();
	}
});

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	if (workspaceStore.activeWorkspaceId) {
		await fetchRules();
		await applyPendingPrefill();
	}
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.silences.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.silences.pageDesc') }}
				</p>
			</div>
			<div class="head-actions">
				<TableSearchInput
					v-model="searchQuery"
					:placeholder="t('message.bubu.silences.searchPlaceholder')"
					@search="fetchRules(true)"
				/>
				<el-radio-group v-model="filterMaintenance" size="default" @change="fetchRules(true)">
					<el-radio-button value="all">{{ t('message.bubu.domain.actions.all') }}</el-radio-button>
					<el-radio-button value="maintenance">{{ t('message.bubu.silences.filterMaintenance') }}</el-radio-button>
					<el-radio-button value="silence">{{ t('message.bubu.silences.filterSilence') }}</el-radio-button>
				</el-radio-group>
				<el-button v-if="canHandle" type="primary" @click="dialogRef?.openCreate()">
					{{ t('message.bubu.silences.newRuleBtn') }}
				</el-button>
			</div>
		</header>

		<el-table
			:data="rules"
			v-loading="loading"
			border
			class="surface-table"
			:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
			@row-dblclick="(row: SilenceRuleItem) => canHandle && dialogRef?.openEdit(row)"
		>
			<el-table-column :label="t('message.bubu.silences.colRuleName')" min-width="200">
				<template #default="{ row }">
					<div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
						<b>{{ row.name }}</b>
						<el-tag v-if="row.is_maintenance" size="small" type="warning" effect="light">
							{{ t('message.bubu.silences.maintenanceTag') }}
						</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.silences.colMode')" width="130">
				<template #default="{ row }">
					<el-tag
						size="small"
						:type="
							row.mode === 'cron' || row.mode === 'weekly' || row.mode === 'monthly'
								? 'success'
								: row.mode === 'eternal'
									? 'info'
									: 'primary'
						"
					>
						{{ getModeLabel(row.mode) }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.silences.colStatus')" width="130" align="center">
				<template #default="{ row }">
					<el-tag size="small" :type="ruleStatusMeta(row).type">
						{{ ruleStatusMeta(row).label }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.silences.colMatchers')" min-width="240">
				<template #default="{ row }">
					<div class="chip-wrap">
						<el-tag v-for="(m, idx) in row.matchers" :key="idx" size="small" effect="plain">
							{{ m.key }} {{ m.op }} {{ Array.isArray(m.value) ? m.value.join(',') : m.value }}
						</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.silences.colSchedule')" min-width="250">
				<template #default="{ row }">
					<span v-if="row.mode === 'once'">{{ fmtIso(row.starts_at) }} ~ {{ fmtIso(row.ends_at) }}</span>
					<span v-else-if="row.mode === 'weekly' || row.mode === 'monthly'">
						{{
							row.mode === 'weekly'
								? t('message.bubu.silences.scheduleWeeklyPrefix')
								: t('message.bubu.silences.scheduleMonthlyPrefix')
						}}
						{{ formatDays(row.mode, row.recurrence_days) }}
						<span class="mono">{{ row.window_start_time }} ~ {{ row.window_end_time }}</span>
						<span class="tz-hint">({{ row.timezone_name || 'Asia/Shanghai' }})</span>
					</span>
					<span v-else-if="row.mode === 'cron'" class="mono">
						{{ row.cron_expr }} ({{ t('message.bubu.silences.scheduleCronDuration', { minutes: row.cron_duration_minutes }) }})
					</span>
					<span v-else>{{ t('message.bubu.silences.scheduleEternal') }}</span>
				</template>
			</el-table-column>
			<el-table-column prop="reason" :label="t('message.bubu.silences.colReason')" min-width="180" show-overflow-tooltip />
			<el-table-column :label="t('message.bubu.silences.colSilencedAlerts')" width="110" align="center">
				<template #default="{ row }">
					<el-button
						link
						:type="(row.silenced_alert_count || 0) > 0 ? 'primary' : 'info'"
						@click.stop="viewSilencedAlerts(row)"
					>
						{{ t('message.bubu.silences.alertCountText', { count: row.silenced_alert_count || 0 }) }}
					</el-button>
				</template>
			</el-table-column>
			<el-table-column prop="creator_name" :label="t('message.bubu.silences.colCreator')" width="100" />
			<el-table-column :label="t('message.bubu.silences.colEnabled')" width="76" align="center">
				<template #default="{ row }">
					<el-switch v-model="row.is_active" :disabled="!canHandle" @click.stop @change="toggleActive(row)" />
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.silences.colActions')" width="190" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="viewSilencedAlerts(row)">
						{{ t('message.bubu.silences.viewAlertsBtn') }}
					</el-button>
					<el-button v-if="canHandle" link type="primary" @click.stop="dialogRef?.openEdit(row)">
						{{ t('message.bubu.domain.actions.edit') }}
					</el-button>
					<el-button v-if="canHandle" link type="danger" @click.stop="deleteRule(row)">
						{{ t('message.bubu.domain.actions.delete') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>

		<PaginationBar v-model:page="page" v-model:page-size="pageSize" :total="total" @change="fetchRules()" />

		<SilenceRuleDialog
			ref="dialogRef"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="() => workspaceScopeGen"
			:can-handle="canHandle"
			@saved="fetchRules()"
		/>
	</div>
</template>

<style scoped lang="scss">
.bubusentry-page {
	padding: 20px;
	background: var(--ah-bg, #f6f7f9);
	min-height: calc(100vh - 84px);
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	margin-bottom: 16px;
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
.surface-table {
	background: var(--ah-surface, #ffffff);
	border-radius: 6px;
}
.chip-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
}
.head-actions {
	display: flex;
	align-items: center;
	gap: 10px;
}
.tz-hint {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
</style>
