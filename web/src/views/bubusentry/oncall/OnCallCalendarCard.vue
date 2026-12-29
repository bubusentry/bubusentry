<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { oncallApi, type OnCallCalendarDay, type OnCallScheduleItem } from '/@/api/bubusentry/oncall';
import { weekdayLabel } from '/@/utils/bubuDomainI18n';

const props = defineProps<{
	selectedSchedule: OnCallScheduleItem | null;
	scopeGen?: number;
	canHandle: boolean;
	userPillStyle: (userId?: number | null, isOverride?: boolean) => Record<string, string>;
}>();

const emit = defineEmits<{
	(e: 'day-dblclick', day: OnCallCalendarDay): void;
	(e: 'revoke-override', overrideId: number): void;
}>();

const { t } = useI18n();

function formatLocalDate(d: Date): string {
	const y = d.getFullYear();
	const m = String(d.getMonth() + 1).padStart(2, '0');
	const day = String(d.getDate()).padStart(2, '0');
	return `${y}-${m}-${day}`;
}

const calendarLoading = ref(false);
const calendarDays = ref<OnCallCalendarDay[]>([]);
const loadedScheduleId = ref<number | null>(null);
const viewYear = ref(new Date().getFullYear());
const viewMonth = ref(new Date().getMonth() + 1);
const calendarViewMode = ref<'month' | 'agenda'>('month');
const selectedDateStr = ref(formatLocalDate(new Date()));
const weekdayIndices = [1, 2, 3, 4, 5, 6, 0];
const todayStr = formatLocalDate(new Date());
let fetchGen = 0;

function getMonthGridStartDate(year: number, month: number): string {
	const firstDay = new Date(year, month - 1, 1);
	const jsDay = firstDay.getDay();
	const mondayOffset = jsDay === 0 ? -6 : 1 - jsDay;
	const gridStart = new Date(year, month - 1, 1 + mondayOffset);
	return formatLocalDate(gridStart);
}

const currentMonthPrefix = computed(() => `${viewYear.value}-${String(viewMonth.value).padStart(2, '0')}-`);

const selectedDayDetail = computed(() => {
	return calendarDays.value.find((d) => d.date === selectedDateStr.value) || null;
});

const currentMonthAgendaDays = computed(() => {
	return calendarDays.value.filter((d) => d.date.startsWith(currentMonthPrefix.value));
});

const monthPickerValue = computed({
	get: () => `${viewYear.value}-${String(viewMonth.value).padStart(2, '0')}`,
	set: (val: string) => {
		if (!val) return;
		const [y, m] = val.split('-').map(Number);
		if (y && m) {
			viewYear.value = y;
			viewMonth.value = m;
			if (props.selectedSchedule) loadCalendar(props.selectedSchedule.id);
		}
	},
});

function formatWeekdayFromDate(dateStr: string): string {
	const [y, m, d] = dateStr.split('-').map(Number);
	const dt = new Date(y, m - 1, d);
	return weekdayLabel(dt.getDay());
}

function formatSelectedDate(dateStr: string): string {
	const [y, m, d] = dateStr.split('-').map(Number);
	const dt = new Date(y, m - 1, d);
	const wk = weekdayLabel(dt.getDay());
	return t('message.bubu.oncall.calendarDateFull', {
		year: y,
		month: String(m).padStart(2, '0'),
		day: String(d).padStart(2, '0'),
		weekday: wk,
	});
}

function prevMonth() {
	if (viewMonth.value === 1) {
		viewYear.value -= 1;
		viewMonth.value = 12;
	} else {
		viewMonth.value -= 1;
	}
	if (props.selectedSchedule) loadCalendar(props.selectedSchedule.id);
}

function nextMonth() {
	if (viewMonth.value === 12) {
		viewYear.value += 1;
		viewMonth.value = 1;
	} else {
		viewMonth.value += 1;
	}
	if (props.selectedSchedule) loadCalendar(props.selectedSchedule.id);
}

function jumpToday() {
	const now = new Date();
	viewYear.value = now.getFullYear();
	viewMonth.value = now.getMonth() + 1;
	selectedDateStr.value = todayStr;
	if (props.selectedSchedule) loadCalendar(props.selectedSchedule.id);
}

async function loadCalendar(scheduleId: number) {
	const gen = ++fetchGen;
	if (loadedScheduleId.value !== scheduleId) {
		calendarDays.value = [];
		loadedScheduleId.value = null;
	}
	calendarLoading.value = true;
	try {
		const start = getMonthGridStartDate(viewYear.value, viewMonth.value);
		const calRes = await oncallApi.calendar(scheduleId, { start, days: 42 });
		if (gen !== fetchGen || props.selectedSchedule?.id !== scheduleId) return;
		calendarDays.value = calRes.days || [];
		loadedScheduleId.value = scheduleId;
		if (calendarDays.value.length > 0 && !calendarDays.value.some((d) => d.date === selectedDateStr.value)) {
			const firstInMonth = calendarDays.value.find((d) => d.date.startsWith(currentMonthPrefix.value));
			selectedDateStr.value = firstInMonth?.date || calendarDays.value[0].date;
		}
	} catch {
		if (gen === fetchGen) {
			calendarDays.value = [];
			loadedScheduleId.value = null;
		}
	} finally {
		if (gen === fetchGen) calendarLoading.value = false;
	}
}

function clear() {
	fetchGen += 1;
	calendarDays.value = [];
	loadedScheduleId.value = null;
	calendarLoading.value = false;
}

watch(
	[() => props.selectedSchedule?.id ?? null, () => props.scopeGen ?? 0],
	([scheduleId]) => {
		if (!scheduleId) {
			clear();
			return;
		}
		if (loadedScheduleId.value !== scheduleId) {
			calendarDays.value = [];
			loadedScheduleId.value = null;
		}
		loadCalendar(scheduleId);
	},
	{ immediate: true }
);

function getSelectedDate(): string {
	return selectedDateStr.value || todayStr;
}

function handleDayDblClick(day: OnCallCalendarDay) {
	selectedDateStr.value = day.date;
	emit('day-dblclick', day);
}

defineExpose({ loadCalendar, clear, getSelectedDate });
</script>

<template>
	<div class="ios-cal-card" v-loading="calendarLoading">
		<div class="ios-cal-toolbar">
			<div class="ios-cal-title-group">
				<span class="ios-cal-ym">
					{{ t('message.bubu.oncall.calendarYearMonth', { year: viewYear, month: String(viewMonth).padStart(2, '0') }) }}
				</span>
				<el-date-picker
					v-model="monthPickerValue"
					type="month"
					value-format="YYYY-MM"
					:format="t('message.bubu.oncall.monthPickerFormat')"
					:clearable="false"
					size="small"
					style="width: 145px"
				/>
			</div>
			<div class="ios-cal-controls">
				<el-radio-group v-model="calendarViewMode" size="small">
					<el-radio-button value="month">{{ t('message.bubu.oncall.viewModeMonth') }}</el-radio-button>
					<el-radio-button value="agenda">{{ t('message.bubu.oncall.viewModeAgenda') }}</el-radio-button>
				</el-radio-group>
				<div class="ios-nav-group">
					<button type="button" class="ios-nav-btn" :title="t('message.bubu.oncall.prevMonth')" @click="prevMonth">‹</button>
					<button type="button" class="ios-nav-btn today" @click="jumpToday">{{ t('message.bubu.oncall.today') }}</button>
					<button type="button" class="ios-nav-btn" :title="t('message.bubu.oncall.nextMonth')" @click="nextMonth">›</button>
				</div>
			</div>
		</div>

		<template v-if="calendarViewMode === 'month'">
			<div class="ios-wk-header">
				<div v-for="(dayIdx, i) in weekdayIndices" :key="dayIdx" class="ios-wk-cell" :class="{ weekend: i >= 5 }">
					{{ weekdayLabel(dayIdx) }}
				</div>
			</div>
			<div class="ios-month-grid">
				<div
					v-for="day in calendarDays"
					:key="day.date"
					class="ios-day-cell"
					:class="{
						'is-outside': !day.date.startsWith(currentMonthPrefix),
						'is-today': day.date === todayStr,
						'is-selected': day.date === selectedDateStr,
						'is-weekend': day.weekday === 'Sat' || day.weekday === 'Sun',
					}"
					:title="canHandle ? t('message.bubu.oncall.dayCellHintEdit') : t('message.bubu.oncall.dayCellHintView')"
					@click="selectedDateStr = day.date"
					@dblclick.stop="canHandle && handleDayDblClick(day)"
				>
					<div class="ios-day-top">
						<span class="ios-day-num" :class="{ 'today-dot': day.date === todayStr }">
							{{ Number(day.date.slice(8, 10)) }}
						</span>
						<span v-if="day.is_override" class="ov-badge">{{ t('message.bubu.oncall.overrideBadgeShort') }}</span>
					</div>
					<div class="ios-day-events">
						<div
							v-if="day.primary_user"
							class="ios-event-pill"
							:style="userPillStyle(day.primary_user.id, day.is_override)"
						>
							<i class="pill-dot" />
							<span class="pill-text">
								{{ day.primary_user.name || day.primary_user.username }}
							</span>
						</div>
						<div v-else class="ios-empty-slot">{{ t('message.bubu.oncall.emptyShift') }}</div>
						<div v-for="bk in (day.layers || []).slice(1, 2)" :key="bk.layer_name" class="ios-backup-pill">
							{{ t('message.bubu.oncall.backupUserPill', { name: bk.user.name || bk.user.username }) }}
						</div>
					</div>
				</div>
			</div>
		</template>

		<div v-else class="ios-agenda-list">
			<div
				v-for="day in currentMonthAgendaDays"
				:key="day.date"
				class="agenda-row"
				:class="{ 'is-today': day.date === todayStr, 'is-selected': day.date === selectedDateStr }"
				@click="selectedDateStr = day.date"
				@dblclick.stop="canHandle && handleDayDblClick(day)"
			>
				<div class="agenda-date">
					<span class="agenda-day-num" :class="{ 'today-dot': day.date === todayStr }">
						{{ Number(day.date.slice(8, 10)) }}
					</span>
					<span class="agenda-meta">{{ day.date.slice(0, 7) }} · {{ formatWeekdayFromDate(day.date) }}</span>
				</div>
				<div class="agenda-body">
					<span
						v-if="day.primary_user"
						class="ios-event-pill inline"
						:style="userPillStyle(day.primary_user.id, day.is_override)"
					>
						<i class="pill-dot" />
						{{ day.primary_user.name || day.primary_user.username }}
						<template v-if="day.is_override">
							{{
								day.override_reason
									? t('message.bubu.oncall.agendaOverrideWithReason', { reason: day.override_reason })
									: t('message.bubu.oncall.agendaOverrideNoReason')
							}}
						</template>
					</span>
					<span v-else class="muted">{{ t('message.bubu.oncall.unscheduledDay') }}</span>
				</div>
				<el-button v-if="canHandle" link type="primary" size="small" @click.stop="handleDayDblClick(day)">
					{{ day.is_override ? t('message.bubu.oncall.btnEditOverride') : t('message.bubu.oncall.btnCreateOverride') }}
				</el-button>
			</div>
		</div>

		<div v-if="selectedDayDetail" class="day-inspector">
			<div class="inspector-left">
				<div class="inspector-date">{{ formatSelectedDate(selectedDayDetail.date) }}</div>
				<div class="inspector-info">
					<template v-if="selectedDayDetail.primary_user">
						<span
							class="ios-event-pill inline"
							:style="userPillStyle(selectedDayDetail.primary_user.id, selectedDayDetail.is_override)"
						>
							<i class="pill-dot" />
							{{ t('message.bubu.oncall.primaryOnCallUser', { name: selectedDayDetail.primary_user.name || selectedDayDetail.primary_user.username }) }}
						</span>
						<span v-if="selectedDayDetail.is_override" class="muted">
							{{
								t('message.bubu.oncall.overrideReasonDisplay', {
									reason: selectedDayDetail.override_reason || t('message.bubu.oncall.defaultOverrideReason'),
								})
							}}
						</span>
						<span v-for="ly in (selectedDayDetail.layers || []).slice(1)" :key="ly.layer_name" class="muted">
							{{ t('message.bubu.oncall.secondaryLayerUser', { layer: ly.layer_name, name: ly.user.name || ly.user.username }) }}
						</span>
					</template>
					<span v-else class="muted">{{ t('message.bubu.oncall.emptyDayInspectorHint') }}</span>
				</div>
			</div>
			<div v-if="canHandle" class="inspector-actions">
				<el-button size="small" type="primary" @click="handleDayDblClick(selectedDayDetail)">
					{{ selectedDayDetail.is_override ? t('message.bubu.oncall.btnEditDayOverride') : t('message.bubu.oncall.btnCreateDayOverride') }}
				</el-button>
				<el-button
					v-if="selectedDayDetail.is_override && selectedDayDetail.override_id"
					size="small"
					type="danger"
					plain
					@click="emit('revoke-override', selectedDayDetail.override_id)"
				>
					{{ t('message.bubu.oncall.btnRevokeOverride') }}
				</el-button>
			</div>
		</div>
	</div>
</template>

<style scoped lang="scss">
.ios-cal-card {
	border: 1px solid var(--ah-border, #e6e8ec);
	border-radius: 12px;
	overflow: hidden;
	background: var(--ah-surface, #ffffff);
	margin-bottom: 20px;
}
.ios-cal-toolbar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	flex-wrap: wrap;
	gap: 12px;
	padding: 12px 16px;
	background: var(--ah-surface-subtle, #fafafa);
	border-bottom: 1px solid var(--ah-border, #eceef2);
}
.ios-cal-title-group {
	display: flex;
	align-items: center;
	gap: 12px;
}
.ios-cal-ym {
	font-size: 17px;
	font-weight: 700;
	color: var(--ah-ink-strong, #18181b);
	letter-spacing: -0.02em;
	font-variant-numeric: tabular-nums;
}
.ios-cal-controls {
	display: flex;
	align-items: center;
	gap: 10px;
}
.ios-nav-group {
	display: inline-flex;
	border: 1px solid var(--ah-border, #e4e4e7);
	border-radius: 8px;
	overflow: hidden;
	background: var(--ah-surface, #ffffff);
}
.ios-nav-btn {
	border: none;
	background: transparent;
	padding: 4px 10px;
	font-size: 13px;
	font-weight: 500;
	color: var(--ah-ink, #27272a);
	cursor: pointer;
	transition: background-color 0.12s;
	& + .ios-nav-btn {
		border-left: 1px solid var(--ah-border, #eceef2);
	}
	&:hover {
		background: var(--ah-surface-hover, #f4f4f5);
		color: var(--ah-ink-strong, #18181b);
	}
	&.today {
		font-size: 12px;
		padding: 4px 12px;
	}
}
.ios-wk-header {
	display: grid;
	grid-template-columns: repeat(7, minmax(0, 1fr));
	border-bottom: 1px solid var(--ah-border, #eceef2);
	background: var(--ah-surface, #ffffff);
}
.ios-wk-cell {
	padding: 8px 10px;
	font-size: 12px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #71717a);
	text-align: right;
	&.weekend {
		color: var(--ah-ink-muted, #a1a1aa);
	}
}
.ios-month-grid {
	display: grid;
	grid-template-columns: repeat(7, minmax(0, 1fr));
	background: var(--ah-border, #eceef2);
	gap: 1px;
}
.ios-day-cell {
	background: var(--ah-surface, #ffffff);
	min-height: 92px;
	padding: 6px 7px;
	cursor: pointer;
	display: flex;
	flex-direction: column;
	gap: 5px;
	transition: background-color 0.12s ease;
	user-select: none;
	&.is-weekend {
		background: var(--ah-surface-subtle, #fcfcfd);
	}
	&.is-outside {
		opacity: 0.42;
	}
	&:hover {
		background: var(--ah-surface-subtle, #f8f9fb);
	}
	&.is-selected {
		background: var(--ah-surface-hover, #f4f5f8);
		box-shadow: inset 0 0 0 1.5px var(--el-color-primary, #2563eb);
	}
}
.ios-day-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
}
.ios-day-num {
	width: 24px;
	height: 24px;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-ink-strong, #27272a);
	border-radius: 999px;
	font-variant-numeric: tabular-nums;
	&.today-dot {
		background: #ef4444;
		color: #ffffff;
	}
}
.ov-badge {
	font-size: 10px;
	font-weight: 600;
	color: var(--ah-tint-warn-fg, #b45309);
	background: var(--ah-tint-warn-pill, #fef3c7);
	border-radius: 4px;
	padding: 1px 5px;
}
.ios-day-events {
	display: flex;
	flex-direction: column;
	gap: 3px;
}
.ios-event-pill {
	display: inline-flex;
	align-items: center;
	gap: 5px;
	padding: 3px 7px;
	border-radius: 6px;
	border: 1px solid transparent;
	font-size: 11.5px;
	font-weight: 500;
	max-width: 100%;
	&.inline {
		padding: 3px 9px;
		font-size: 12px;
	}
}
.pill-dot {
	width: 6px;
	height: 6px;
	border-radius: 999px;
	background: var(--dot-color, #4f46e5);
	flex-shrink: 0;
}
.pill-text {
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.ios-empty-slot {
	font-size: 11px;
	color: var(--ah-ink-muted, #94a3b8);
	padding-left: 2px;
}
.ios-backup-pill {
	font-size: 10.5px;
	color: var(--ah-ink-secondary, #71717a);
	background: var(--ah-surface-subtle, #f4f4f5);
	border-radius: 5px;
	padding: 2px 6px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.ios-agenda-list {
	max-height: 460px;
	overflow-y: auto;
}
.agenda-row {
	display: flex;
	align-items: center;
	gap: 14px;
	padding: 10px 16px;
	border-bottom: 1px solid var(--ah-border, #f1f3f6);
	cursor: pointer;
	&:hover {
		background: var(--ah-surface-subtle, #fafafa);
	}
	&.is-selected {
		background: var(--ah-surface-subtle, #f4f4f5);
	}
}
.agenda-date {
	display: flex;
	align-items: center;
	gap: 8px;
	min-width: 145px;
}
.agenda-day-num {
	width: 26px;
	height: 26px;
	border-radius: 999px;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #18181b);
	&.today-dot {
		background: #ef4444;
		color: #ffffff;
	}
}
.agenda-meta {
	font-size: 12px;
	color: #71717a;
	font-variant-numeric: tabular-nums;
}
.agenda-body {
	flex: 1;
}
.day-inspector {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	flex-wrap: wrap;
	padding: 12px 16px;
	background: var(--ah-surface-subtle, #fafafa);
	border-top: 1px solid var(--ah-border, #eceef2);
}
.inspector-date {
	font-size: 13.5px;
	font-weight: 600;
	color: var(--ah-ink-strong, #18181b);
	margin-bottom: 4px;
}
.inspector-info {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
}
.inspector-actions {
	display: flex;
	gap: 8px;
}
.muted {
	font-size: 12px;
	color: #71717a;
}
</style>
