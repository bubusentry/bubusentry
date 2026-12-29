<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	silenceApi,
	type MatcherItem,
	type SilenceMode,
	type SilenceRuleItem,
	type SilenceWindowPreviewItem,
} from '/@/api/bubusentry/alert';
import MatcherEditor from '/@/components/bubusentry/MatcherEditor.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { weekdayLabel } from '/@/utils/bubuDomainI18n';

const { t } = useI18n();

const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);
const loading = ref(false);
const rules = ref<SilenceRuleItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const dialogVisible = ref(false);
const editingId = ref<number | null>(null);
const filterMaintenance = ref<'all' | 'maintenance' | 'silence'>('all');
const searchQuery = ref('');
const previewLoading = ref(false);
const previewWindows = ref<SilenceWindowPreviewItem[]>([]);

const weekdayOptions = computed(() =>
	[1, 2, 3, 4, 5, 6, 7].map((value) => ({
		label: weekdayLabel(value),
		value,
	}))
);
const monthDayOptions = computed(() =>
	Array.from({ length: 31 }, (_, i) => ({
		label: t('message.bubu.silences.monthDay', { day: i + 1 }),
		value: i + 1,
	}))
);
const timezoneOptions = ['Asia/Shanghai', 'UTC', 'Asia/Tokyo', 'Asia/Singapore', 'America/New_York', 'Europe/London'];

const form = reactive({
	name: '',
	mode: 'once' as SilenceMode,
	is_maintenance: false,
	timezone_name: 'Asia/Shanghai',
	timeRange: [] as Date[],
	cron_expr: '0 2 * * 0',
	cron_duration_minutes: 120,
	recurrence_days: [7] as number[],
	window_start_time: '02:00',
	window_end_time: '04:00',
	reason: '',
	is_active: true,
	apply_existing: true,
	matchers: [{ key: 'host', op: '=', value: '' }] as MatcherItem[],
});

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

async function refreshPreview() {
	previewLoading.value = true;
	try {
		const payload: Record<string, any> = {
			mode: form.mode,
			timezone_name: form.timezone_name,
			count: 5,
		};
		if (form.mode === 'once' && form.timeRange?.length === 2) {
			payload.starts_at = form.timeRange[0].toISOString();
			payload.ends_at = form.timeRange[1].toISOString();
		} else if (form.mode === 'cron') {
			payload.cron_expr = form.cron_expr.trim();
			payload.cron_duration_minutes = form.cron_duration_minutes;
		} else if (form.mode === 'weekly' || form.mode === 'monthly') {
			payload.recurrence_days = form.recurrence_days;
			payload.window_start_time = form.window_start_time;
			payload.window_end_time = form.window_end_time;
		}
		const res = await silenceApi.previewWindows(payload);
		previewWindows.value = res.windows || [];
	} catch {
		previewWindows.value = [];
	} finally {
		previewLoading.value = false;
	}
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
	if (resetPage) page.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: page.value, page_size: pageSize.value };
		if (filterMaintenance.value === 'maintenance') params.is_maintenance = true;
		else if (filterMaintenance.value === 'silence') params.is_maintenance = false;
		if (searchQuery.value.trim()) params.search = searchQuery.value.trim();
		const res = await silenceApi.list(params);
		rules.value = res.results || [];
		total.value = res.count || 0;
	} finally {
		loading.value = false;
	}
}

function openCreate() {
	if (!canHandle.value) return;
	editingId.value = null;
	const now = new Date();
	const twoHoursLater = new Date(now.getTime() + 2 * 3600 * 1000);
	form.name = '';
	form.mode = 'once';
	form.is_maintenance = false;
	form.timezone_name = 'Asia/Shanghai';
	form.timeRange = [now, twoHoursLater];
	form.cron_expr = '0 2 * * 0';
	form.cron_duration_minutes = 120;
	form.recurrence_days = [7];
	form.window_start_time = '02:00';
	form.window_end_time = '04:00';
	form.reason = '';
	form.is_active = true;
	form.apply_existing = true;
	form.matchers = [{ key: 'host', op: '=', value: '' }];
	dialogVisible.value = true;
	refreshPreview();
}

function openEdit(row: SilenceRuleItem) {
	if (!canHandle.value) return;
	editingId.value = row.id;
	form.name = row.name;
	form.mode = row.mode;
	form.is_maintenance = Boolean(row.is_maintenance);
	form.timezone_name = row.timezone_name || 'Asia/Shanghai';
	if (row.starts_at && row.ends_at) {
		form.timeRange = [new Date(row.starts_at), new Date(row.ends_at)];
	} else {
		const now = new Date();
		form.timeRange = [now, new Date(now.getTime() + 2 * 3600 * 1000)];
	}
	form.cron_expr = row.cron_expr || '0 2 * * 0';
	form.cron_duration_minutes = row.cron_duration_minutes || 120;
	form.recurrence_days =
		row.recurrence_days && row.recurrence_days.length > 0 ? [...row.recurrence_days] : row.mode === 'monthly' ? [1] : [7];
	form.window_start_time = row.window_start_time || '02:00';
	form.window_end_time = row.window_end_time || '04:00';
	form.reason = row.reason || '';
	form.is_active = row.is_active;
	form.apply_existing = false;
	form.matchers =
		row.matchers && row.matchers.length > 0
			? row.matchers.map((m) => ({
					key: m.key,
					op: m.op,
					value: Array.isArray(m.value) ? m.value.join(',') : m.value,
				}))
			: [{ key: 'host', op: '=', value: '' }];
	dialogVisible.value = true;
	refreshPreview();
}

async function submitRule() {
	if (!form.name.trim() || !form.reason.trim()) {
		ElMessage.warning(t('message.bubu.silences.nameAndReasonRequired'));
		return;
	}
	const payload: any = {
		name: form.name.trim(),
		mode: form.mode,
		is_maintenance: form.is_maintenance,
		timezone_name: form.timezone_name || 'Asia/Shanghai',
		reason: form.reason.trim(),
		is_active: form.is_active,
		matchers: form.matchers,
		apply_existing: form.apply_existing,
	};
	if (form.mode === 'once') {
		if (!form.timeRange || form.timeRange.length !== 2) {
			ElMessage.warning(t('message.bubu.silences.timeRangeRequired'));
			return;
		}
		payload.starts_at = form.timeRange[0].toISOString();
		payload.ends_at = form.timeRange[1].toISOString();
		payload.cron_expr = '';
		payload.recurrence_days = [];
		payload.window_start_time = '';
		payload.window_end_time = '';
	} else if (form.mode === 'cron') {
		payload.cron_expr = form.cron_expr.trim();
		payload.cron_duration_minutes = form.cron_duration_minutes;
		payload.starts_at = null;
		payload.ends_at = null;
		payload.recurrence_days = [];
		payload.window_start_time = '';
		payload.window_end_time = '';
	} else if (form.mode === 'weekly' || form.mode === 'monthly') {
		if (!form.recurrence_days || form.recurrence_days.length === 0) {
			ElMessage.warning(t('message.bubu.silences.recurrenceDaysRequired'));
			return;
		}
		payload.recurrence_days = form.recurrence_days;
		payload.window_start_time = form.window_start_time;
		payload.window_end_time = form.window_end_time;
		payload.starts_at = null;
		payload.ends_at = null;
		payload.cron_expr = '';
	} else {
		payload.starts_at = null;
		payload.ends_at = null;
		payload.cron_expr = '';
		payload.recurrence_days = [];
		payload.window_start_time = '';
		payload.window_end_time = '';
	}

	if (editingId.value) {
		await silenceApi.update(editingId.value, payload);
		ElMessage.success(t('message.bubu.silences.ruleUpdated'));
	} else {
		await silenceApi.create(payload);
		ElMessage.success(t('message.bubu.silences.ruleCreated'));
	}
	dialogVisible.value = false;
	await fetchRules();
}

async function toggleActive(row: SilenceRuleItem) {
	await silenceApi.update(row.id, { is_active: row.is_active });
	ElMessage.success(row.is_active ? t('message.bubu.domain.actions.enabled') : t('message.bubu.domain.actions.disabled'));
	await fetchRules();
}

async function deleteRule(row: SilenceRuleItem) {
	await ElMessageBox.confirm(
		t('message.bubu.silences.deleteConfirm', { name: row.name }),
		t('message.bubu.silences.deleteTitle'),
		{ type: 'warning' }
	);
	await silenceApi.remove(row.id);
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

watch(
	() => [
		form.mode,
		form.timezone_name,
		form.cron_expr,
		form.cron_duration_minutes,
		form.window_start_time,
		form.window_end_time,
		JSON.stringify(form.recurrence_days),
	],
	() => {
		if (dialogVisible.value) refreshPreview();
	}
);

watch(
	() => workspaceStore.activeWorkspaceId,
	() => fetchRules(true)
);

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await fetchRules();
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
				<TableSearchInput v-model="searchQuery" :placeholder="t('message.bubu.silences.searchPlaceholder')" @search="fetchRules(true)" />
				<el-radio-group v-model="filterMaintenance" size="default" @change="fetchRules(true)">
					<el-radio-button value="all">{{ t('message.bubu.domain.actions.all') }}</el-radio-button>
					<el-radio-button value="maintenance">{{ t('message.bubu.silences.filterMaintenance') }}</el-radio-button>
					<el-radio-button value="silence">{{ t('message.bubu.silences.filterSilence') }}</el-radio-button>
				</el-radio-group>
				<el-button v-if="canHandle" type="primary" @click="openCreate">{{ t('message.bubu.silences.newRuleBtn') }}</el-button>
			</div>
		</header>

		<el-table
			:data="rules"
			v-loading="loading"
			border
			class="surface-table"
			:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
			@row-dblclick="(row: SilenceRuleItem) => canHandle && openEdit(row)"
		>
			<el-table-column :label="t('message.bubu.silences.colRuleName')" min-width="200">
				<template #default="{ row }">
					<div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
						<b>{{ row.name }}</b>
						<el-tag v-if="row.is_maintenance" size="small" type="warning" effect="light">{{ t('message.bubu.silences.maintenanceTag') }}</el-tag>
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
						{{ row.mode === 'weekly' ? t('message.bubu.silences.scheduleWeeklyPrefix') : t('message.bubu.silences.scheduleMonthlyPrefix') }}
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
					<el-button link type="primary" @click.stop="viewSilencedAlerts(row)">{{ t('message.bubu.silences.viewAlertsBtn') }}</el-button>
					<el-button v-if="canHandle" link type="primary" @click.stop="openEdit(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
					<el-button v-if="canHandle" link type="danger" @click.stop="deleteRule(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
				</template>
			</el-table-column>
		</el-table>

		<PaginationBar
			v-model:page="page"
			v-model:page-size="pageSize"
			:total="total"
			@change="fetchRules()"
		/>

		<el-dialog v-model="dialogVisible" :title="editingId ? t('message.bubu.silences.editDialogTitle') : t('message.bubu.silences.createDialogTitle')" width="740px">
			<el-form label-width="124px">
				<el-form-item :label="t('message.bubu.silences.fieldRuleName')" required>
					<el-input v-model="form.name" :placeholder="t('message.bubu.silences.ruleNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.silences.fieldMaintenanceFlag')">
					<div>
						<el-switch v-model="form.is_maintenance" :active-text="t('message.bubu.silences.maintenanceSwitchText')" />
						<div class="field-help">{{ t('message.bubu.silences.maintenanceHelp') }}</div>
					</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.silences.fieldMode')">
					<el-radio-group
						v-model="form.mode"
						@change="
							(val: any) => {
								if (val === 'weekly' && (!form.recurrence_days.length || form.recurrence_days.some((d) => d > 7)))
									form.recurrence_days = [7];
								if (val === 'monthly' && !form.recurrence_days.length) form.recurrence_days = [1];
							}
						"
					>
						<el-radio value="once">{{ t('message.bubu.silences.radioOnce') }}</el-radio>
						<el-radio value="weekly">{{ t('message.bubu.silences.radioWeekly') }}</el-radio>
						<el-radio value="monthly">{{ t('message.bubu.silences.radioMonthly') }}</el-radio>
						<el-radio value="cron">{{ t('message.bubu.silences.radioCron') }}</el-radio>
						<el-radio value="eternal">{{ t('message.bubu.silences.radioEternal') }}</el-radio>
					</el-radio-group>
				</el-form-item>
				<el-form-item v-if="form.mode !== 'eternal'" :label="t('message.bubu.silences.fieldTimezone')">
					<el-select v-model="form.timezone_name" filterable allow-create style="width: 240px">
						<el-option v-for="tz in timezoneOptions" :key="tz" :label="tz" :value="tz" />
					</el-select>
				</el-form-item>
				<el-form-item v-if="form.mode === 'once'" :label="t('message.bubu.silences.fieldTimeRange')" required>
					<el-date-picker
						v-model="form.timeRange"
						type="datetimerange"
						:range-separator="t('message.bubu.silences.rangeSeparator')"
						:start-placeholder="t('message.bubu.silences.startTimePlaceholder')"
						:end-placeholder="t('message.bubu.silences.endTimePlaceholder')"
						style="width: 100%"
						@change="refreshPreview"
					/>
				</el-form-item>
				<template v-if="form.mode === 'weekly' || form.mode === 'monthly'">
					<el-form-item :label="form.mode === 'weekly' ? t('message.bubu.silences.fieldRecurrenceWeekdays') : t('message.bubu.silences.fieldRecurrenceMonthDays')" required>
						<el-select
							v-model="form.recurrence_days"
							multiple
							filterable
							style="width: 100%"
							:placeholder="form.mode === 'weekly' ? t('message.bubu.silences.selectWeekdaysPlaceholder') : t('message.bubu.silences.selectMonthDaysPlaceholder')"
						>
							<el-option
								v-for="opt in form.mode === 'weekly' ? weekdayOptions : monthDayOptions"
								:key="opt.value"
								:label="opt.label"
								:value="opt.value"
							/>
						</el-select>
						<div v-if="form.mode === 'monthly'" class="field-help">{{ t('message.bubu.silences.monthDaysHelp') }}</div>
					</el-form-item>
					<el-form-item :label="t('message.bubu.silences.fieldWindowTime')" required>
						<div style="width: 100%">
							<div style="display: flex; align-items: center; gap: 10px">
								<el-time-select
									v-model="form.window_start_time"
									start="00:00"
									step="00:15"
									end="23:45"
									:placeholder="t('message.bubu.silences.windowStartPlaceholder')"
									style="width: 150px"
								/>
								<span>{{ t('message.bubu.silences.rangeSeparator') }}</span>
								<el-time-select
									v-model="form.window_end_time"
									start="00:00"
									step="00:15"
									end="23:45"
									:placeholder="t('message.bubu.silences.windowEndPlaceholder')"
									style="width: 150px"
								/>
							</div>
							<div class="field-help">{{ t('message.bubu.silences.windowTimeHelp') }}</div>
						</div>
					</el-form-item>
				</template>
				<template v-if="form.mode === 'cron'">
					<el-form-item :label="t('message.bubu.silences.fieldCronExpr')" required>
						<el-input v-model="form.cron_expr" :placeholder="t('message.bubu.silences.cronExprPlaceholder')" />
						<div class="field-help">{{ t('message.bubu.silences.cronExprHelp') }}</div>
					</el-form-item>
					<el-form-item :label="t('message.bubu.silences.fieldCronDuration')" required>
						<el-input-number v-model="form.cron_duration_minutes" :min="1" :max="1440" />
					</el-form-item>
				</template>
				<el-form-item :label="t('message.bubu.silences.fieldPreview')">
					<div class="preview-box" v-loading="previewLoading">
						<div v-if="previewWindows.length === 0" class="tz-hint">{{ t('message.bubu.silences.previewEmpty') }}</div>
						<div v-for="(w, idx) in previewWindows" :key="idx" class="preview-row">
							<el-tag size="small" :type="w.active_now ? 'warning' : 'info'" effect="plain">
								{{ w.active_now ? t('message.bubu.silences.previewActiveNow') : t('message.bubu.silences.previewOccurrence', { index: idx + 1 }) }}
							</el-tag>
							<span class="mono">{{ w.label || `${fmtIso(w.start)} ~ ${fmtIso(w.end)}` }}</span>
							<span v-if="w.duration_minutes" class="tz-hint">({{ t('message.bubu.silences.previewDuration', { minutes: w.duration_minutes }) }})</span>
						</div>
					</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.silences.fieldMatchers')" required>
					<MatcherEditor v-model="form.matchers" :add-label="t('message.bubu.silences.addMatcherBtn')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.silences.fieldReason')" required>
					<el-input v-model="form.reason" type="textarea" :rows="2" :placeholder="t('message.bubu.silences.reasonPlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.silences.fieldEnabled')">
					<el-switch v-model="form.is_active" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.silences.fieldApplyExisting')">
					<el-checkbox v-model="form.apply_existing">{{ t('message.bubu.silences.applyExistingCheckbox') }}</el-checkbox>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="dialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitRule">{{ editingId ? t('message.bubu.silences.saveChangesBtn') : t('message.bubu.silences.createRuleBtn') }}</el-button>
			</template>
		</el-dialog>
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
.matcher-row {
	display: flex;
	gap: 6px;
	margin-bottom: 8px;
	align-items: center;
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
.field-help {
	width: 100%;
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
.preview-box {
	width: 100%;
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 8px 10px;
	display: flex;
	flex-direction: column;
	gap: 6px;
}
.preview-row {
	display: flex;
	align-items: center;
	gap: 8px;
	font-size: 12px;
}
</style>
