<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	silenceApi,
	type MatcherItem,
	type SilenceMode,
	type SilenceRuleItem,
	type SilenceWindowPreviewItem,
} from '/@/api/bubusentry/alert';
import MatcherEditor from '/@/components/bubusentry/MatcherEditor.vue';
import { weekdayLabel } from '/@/utils/bubuDomainI18n';

export interface SilenceRulePrefill {
	name?: string;
	matchers?: MatcherItem[];
	sourceLabel?: string;
}

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
	canHandle: boolean;
}>();

const emit = defineEmits<{
	(e: 'saved'): void;
}>();

const { t } = useI18n();

const dialogVisible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);
const previewLoading = ref(false);
const previewWindows = ref<SilenceWindowPreviewItem[]>([]);
const prefillSource = ref('');

let dialogSessionSeq = 0;
let previewSeq = 0;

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

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === props.getWorkspaceId() && reqScopeGen === props.getWorkspaceScopeGen();
}

function invalidateSession() {
	dialogSessionSeq += 1;
	previewSeq += 1;
	saving.value = false;
	previewLoading.value = false;
	prefillSource.value = '';
}

watch(
	dialogVisible,
	(val) => {
		if (!val) invalidateSession();
	},
	{ flush: 'sync' }
);

function fmtIso(val: string | null | undefined): string {
	if (!val) return t('message.bubu.silences.foreverLabel');
	return val.replace('T', ' ').slice(0, 16);
}

async function refreshPreview() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !dialogVisible.value) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const myPreview = ++previewSeq;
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
		if (!isScopeValid(reqWsId, reqScopeGen) || myPreview !== previewSeq) return;
		previewWindows.value = res.windows || [];
	} catch {
		if (!isScopeValid(reqWsId, reqScopeGen) || myPreview !== previewSeq) return;
		previewWindows.value = [];
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myPreview === previewSeq) {
			previewLoading.value = false;
		}
	}
}

function openCreate(prefill?: SilenceRulePrefill) {
	if (!props.canHandle) return;
	invalidateSession();
	editingId.value = null;
	const now = new Date();
	const twoHoursLater = new Date(now.getTime() + 2 * 3600 * 1000);
	form.name = prefill?.name ? String(prefill.name).trim() : '';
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
	form.matchers =
		prefill?.matchers && prefill.matchers.length > 0
			? prefill.matchers.map((m) => ({
					key: m.key,
					op: m.op,
					value: Array.isArray(m.value) ? m.value.join(',') : m.value,
				}))
			: [{ key: 'host', op: '=', value: '' }];
	prefillSource.value = prefill?.sourceLabel || '';
	previewWindows.value = [];
	dialogVisible.value = true;
	refreshPreview();
}

function openEdit(row: SilenceRuleItem) {
	if (!props.canHandle) return;
	invalidateSession();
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
	prefillSource.value = '';
	previewWindows.value = [];
	dialogVisible.value = true;
	refreshPreview();
}

function close() {
	dialogVisible.value = false;
}

function resetWorkspaceState() {
	dialogVisible.value = false;
	invalidateSession();
	editingId.value = null;
	previewWindows.value = [];
}

async function submitRule() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canHandle || saving.value) return;
	if (!form.name.trim() || !form.reason.trim()) {
		ElMessage.warning(t('message.bubu.silences.nameAndReasonRequired'));
		return;
	}
	const payload: Record<string, any> = {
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

	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = dialogSessionSeq;
	const targetEditId = editingId.value;
	saving.value = true;
	try {
		if (targetEditId) {
			await silenceApi.update(targetEditId, payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
				ElMessage.success(t('message.bubu.silences.ruleUpdated'));
			}
		} else {
			await silenceApi.create(payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
				ElMessage.success(t('message.bubu.silences.ruleCreated'));
			}
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			if (mySession === dialogSessionSeq) dialogVisible.value = false;
			emit('saved');
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
			saving.value = false;
		}
	}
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

defineExpose({ openCreate, openEdit, close, resetWorkspaceState });
</script>

<template>
	<el-dialog
		v-model="dialogVisible"
		:title="editingId ? t('message.bubu.silences.editDialogTitle') : t('message.bubu.silences.createDialogTitle')"
		width="740px"
		destroy-on-close
	>
		<el-alert
			v-if="prefillSource && !editingId"
			type="info"
			show-icon
			:closable="false"
			style="margin-bottom: 14px"
			:title="t('message.bubu.workbench.rulePrefill.bannerTitle', { source: prefillSource, count: form.matchers.length })"
			:description="t('message.bubu.workbench.rulePrefill.bannerDesc')"
		/>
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
				<el-form-item
					:label="
						form.mode === 'weekly'
							? t('message.bubu.silences.fieldRecurrenceWeekdays')
							: t('message.bubu.silences.fieldRecurrenceMonthDays')
					"
					required
				>
					<el-select
						v-model="form.recurrence_days"
						multiple
						filterable
						style="width: 100%"
						:placeholder="
							form.mode === 'weekly'
								? t('message.bubu.silences.selectWeekdaysPlaceholder')
								: t('message.bubu.silences.selectMonthDaysPlaceholder')
						"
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
							{{
								w.active_now
									? t('message.bubu.silences.previewActiveNow')
									: t('message.bubu.silences.previewOccurrence', { index: idx + 1 })
							}}
						</el-tag>
						<span class="mono">{{ w.label || `${fmtIso(w.start)} ~ ${fmtIso(w.end)}` }}</span>
						<span v-if="w.duration_minutes" class="tz-hint">
							({{ t('message.bubu.silences.previewDuration', { minutes: w.duration_minutes }) }})
						</span>
					</div>
				</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.silences.fieldMatchers')" required>
				<MatcherEditor v-model="form.matchers" :add-label="t('message.bubu.silences.addMatcherBtn')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.silences.fieldReason')" required>
				<el-input
					v-model="form.reason"
					type="textarea"
					:rows="2"
					:placeholder="t('message.bubu.silences.reasonPlaceholder')"
				/>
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
			<el-button type="primary" :loading="saving" @click="submitRule">
				{{ editingId ? t('message.bubu.silences.saveChangesBtn') : t('message.bubu.silences.createRuleBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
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
