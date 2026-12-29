<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	oncallApi,
	type ServiceCalendarExceptionItem,
	type ServiceCalendarItem,
	type TimeWindowItem,
} from '/@/api/bubusentry/oncall';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { weekdayLabel } from '/@/utils/bubuDomainI18n';

const props = defineProps<{
	getWorkspaceScopeGen?: () => number;
}>();

const { t } = useI18n();

const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const loading = ref(false);
const calendars = ref<ServiceCalendarItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);

const weekdayLabels = computed<Array<{ value: number; label: string }>>(() => [
	{ value: 1, label: weekdayLabel(1) },
	{ value: 2, label: weekdayLabel(2) },
	{ value: 3, label: weekdayLabel(3) },
	{ value: 4, label: weekdayLabel(4) },
	{ value: 5, label: weekdayLabel(5) },
	{ value: 6, label: weekdayLabel(6) },
	{ value: 7, label: weekdayLabel(0) },
]);

// Create / Edit Calendar Dialog
const calDialogVisible = ref(false);
const editingCalId = ref<number | null>(null);
const calSubmitting = ref(false);
const calForm = reactive({
	name: '',
	description: '',
	timezone_name: 'Asia/Shanghai',
	work_days: [1, 2, 3, 4, 5] as number[],
	time_windows: [{ start: '09:00', end: '18:00' }] as TimeWindowItem[],
	is_active: true,
});

// Exceptions & Dry-Run Drawer
const exDrawerVisible = ref(false);
const currentCal = ref<ServiceCalendarItem | null>(null);
const exceptions = ref<ServiceCalendarExceptionItem[]>([]);
const exTotal = ref(0);
const exPage = ref(1);
const exPageSize = ref(20);
const exLoading = ref(false);

const exDialogVisible = ref(false);
const editingExId = ref<number | null>(null);
const exSubmitting = ref(false);
const exForm = reactive({
	date: '',
	exception_type: 'off' as 'off' | 'work',
	name: '',
	custom_time_windows: [] as TimeWindowItem[],
});

// Dry-run time checker
const checkAt = ref<string>('');
const checkResult = ref<{ matched: boolean; local_time: string; reason: string } | null>(null);
const checking = ref(false);

const searchQuery = ref('');

let localScopeGen = 0;
let calFetchGen = 0;
let exFetchGen = 0;
let checkGen = 0;
let calSessionSeq = 0;
let activeCalSessionId = 0;
let calSessionWsId: number | null = null;
let calSessionScopeGen = -1;
let exSessionSeq = 0;
let activeExSessionId = 0;
let exSessionWsId: number | null = null;
let exSessionScopeGen = -1;
let exSessionCalId: number | null = null;

function currentScopeGen(): number {
	return props.getWorkspaceScopeGen ? props.getWorkspaceScopeGen() : localScopeGen;
}

function isScopeCurrent(wsId: number | null, scopeGen: number): boolean {
	return Boolean(wsId) && wsId === workspaceStore.activeWorkspaceId && scopeGen === currentScopeGen();
}

function isCalSessionCurrent(wsId: number | null, scopeGen: number, sessionId: number): boolean {
	return sessionId > 0 && sessionId === activeCalSessionId && isScopeCurrent(wsId, scopeGen);
}

function invalidateCalSession() {
	calSessionSeq += 1;
	activeCalSessionId = 0;
	calSessionWsId = null;
	calSessionScopeGen = -1;
	calSubmitting.value = false;
}

function isExSessionCurrent(
	wsId: number | null,
	scopeGen: number,
	calId: number | null,
	sessionId: number
): boolean {
	return (
		sessionId > 0 &&
		sessionId === activeExSessionId &&
		Boolean(calId) &&
		currentCal.value?.id === calId &&
		isScopeCurrent(wsId, scopeGen)
	);
}

function invalidateExSession() {
	exSessionSeq += 1;
	activeExSessionId = 0;
	exSessionWsId = null;
	exSessionScopeGen = -1;
	exSessionCalId = null;
	exSubmitting.value = false;
}

function resetCalForm() {
	calForm.name = '';
	calForm.description = '';
	calForm.timezone_name = 'Asia/Shanghai';
	calForm.work_days = [1, 2, 3, 4, 5];
	calForm.time_windows = [{ start: '09:00', end: '18:00' }];
	calForm.is_active = true;
}

function resetExForm() {
	exForm.date = '';
	exForm.exception_type = 'off';
	exForm.name = '';
	exForm.custom_time_windows = [];
}

function resetWorkspaceState() {
	localScopeGen += 1;
	calFetchGen += 1;
	exFetchGen += 1;
	checkGen += 1;
	loading.value = false;
	calendars.value = [];
	total.value = 0;
	page.value = 1;
	searchQuery.value = '';
	invalidateCalSession();
	calDialogVisible.value = false;
	editingCalId.value = null;
	resetCalForm();
	exDrawerVisible.value = false;
	currentCal.value = null;
	exceptions.value = [];
	exTotal.value = 0;
	exPage.value = 1;
	exLoading.value = false;
	invalidateExSession();
	exDialogVisible.value = false;
	editingExId.value = null;
	resetExForm();
	checkAt.value = '';
	checkResult.value = null;
	checking.value = false;
}

async function fetchCalendars(resetPage = false) {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) {
		resetWorkspaceState();
		return;
	}
	const scopeGen = currentScopeGen();
	const gen = ++calFetchGen;
	if (resetPage) page.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: page.value, page_size: pageSize.value };
		if (searchQuery.value.trim()) params.search = searchQuery.value.trim();
		const res = await oncallApi.listCalendars(params);
		if (!isScopeCurrent(wsId, scopeGen) || gen !== calFetchGen) return;
		calendars.value = res.results || [];
		total.value = res.count || 0;
	} catch {
		if (!isScopeCurrent(wsId, scopeGen) || gen !== calFetchGen) return;
		calendars.value = [];
		total.value = 0;
	} finally {
		if (isScopeCurrent(wsId, scopeGen) && gen === calFetchGen) {
			loading.value = false;
		}
	}
}

function formatWorkDays(days: number[]): string {
	if (!days || days.length === 0) return t('message.bubu.oncallSub.calendar.noWorkdays');
	const sorted = [...days].sort((a, b) => a - b);
	if (sorted.join(',') === '1,2,3,4,5') return t('message.bubu.oncallSub.calendar.weekdaysMonToFri');
	if (sorted.join(',') === '1,2,3,4,5,6,7') return t('message.bubu.oncallSub.calendar.everyDay');
	return sorted.map((d) => weekdayLabel(d === 7 ? 0 : d)).join(', ');
}

function openCreateCalendar() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	activeCalSessionId = ++calSessionSeq;
	calSessionWsId = wsId;
	calSessionScopeGen = currentScopeGen();
	calSubmitting.value = false;
	editingCalId.value = null;
	resetCalForm();
	calDialogVisible.value = true;
}

function openEditCalendar(row: ServiceCalendarItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	activeCalSessionId = ++calSessionSeq;
	calSessionWsId = wsId;
	calSessionScopeGen = currentScopeGen();
	calSubmitting.value = false;
	editingCalId.value = row.id;
	calForm.name = row.name;
	calForm.description = row.description || '';
	calForm.timezone_name = row.timezone_name || 'Asia/Shanghai';
	calForm.work_days = [...(row.work_days || [])];
	calForm.time_windows =
		row.time_windows && row.time_windows.length > 0
			? row.time_windows.map((w) => ({ start: w.start, end: w.end }))
			: [];
	calForm.is_active = row.is_active;
	calDialogVisible.value = true;
}

function addTimeWindow(list: TimeWindowItem[]) {
	list.push({ start: '09:00', end: '18:00' });
}

function setAllDayWindow(list: TimeWindowItem[]) {
	list.splice(0, list.length, { start: '00:00', end: '24:00' });
}

function applyCalendarPreset(preset: '7x24' | '5x8' | 'night') {
	if (preset === '7x24') {
		calForm.work_days = [1, 2, 3, 4, 5, 6, 7];
		calForm.time_windows = [{ start: '00:00', end: '24:00' }];
	} else if (preset === '5x8') {
		calForm.work_days = [1, 2, 3, 4, 5];
		calForm.time_windows = [{ start: '09:00', end: '18:00' }];
	} else {
		calForm.work_days = [1, 2, 3, 4, 5, 6, 7];
		calForm.time_windows = [{ start: '22:00', end: '08:00' }];
	}
}

function removeTimeWindow(list: TimeWindowItem[], idx: number) {
	list.splice(idx, 1);
}

async function submitCalendar() {
	const wsId = calSessionWsId;
	const scopeGen = calSessionScopeGen;
	const sessionId = activeCalSessionId;
	if (!calDialogVisible.value || !isCalSessionCurrent(wsId, scopeGen, sessionId)) return;
	if (!calForm.name.trim()) {
		ElMessage.warning(t('message.bubu.oncallSub.calendar.nameRequired'));
		return;
	}
	const editId = editingCalId.value;
	calSubmitting.value = true;
	try {
		const payload = {
			name: calForm.name.trim(),
			description: calForm.description.trim(),
			timezone_name: calForm.timezone_name.trim() || 'Asia/Shanghai',
			work_days: calForm.work_days,
			time_windows: calForm.time_windows.filter((w) => w.start && w.end),
			is_active: calForm.is_active,
		};
		if (!isCalSessionCurrent(wsId, scopeGen, sessionId)) return;
		if (editId) {
			await oncallApi.updateCalendar(editId, payload);
		} else {
			await oncallApi.createCalendar(payload);
		}
		if (!isCalSessionCurrent(wsId, scopeGen, sessionId)) {
			if (isScopeCurrent(wsId, scopeGen)) await fetchCalendars();
			return;
		}
		ElMessage.success(
			editId ? t('message.bubu.oncallSub.calendar.updated') : t('message.bubu.oncallSub.calendar.created')
		);
		calDialogVisible.value = false;
		await fetchCalendars();
	} finally {
		if (isCalSessionCurrent(wsId, scopeGen, sessionId)) {
			calSubmitting.value = false;
		}
	}
}

async function toggleActive(row: ServiceCalendarItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	const scopeGen = currentScopeGen();
	if (!wsId) return;
	await oncallApi.updateCalendar(row.id, { is_active: row.is_active });
	if (!isScopeCurrent(wsId, scopeGen)) return;
	ElMessage.success(
		row.is_active ? t('message.bubu.oncallSub.calendar.enabledMsg') : t('message.bubu.oncallSub.calendar.disabledMsg')
	);
}

async function deleteCalendar(row: ServiceCalendarItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	const scopeGen = currentScopeGen();
	if (!wsId) return;
	await ElMessageBox.confirm(
		t('message.bubu.oncallSub.calendar.deleteConfirm', { name: row.name }),
		t('message.bubu.oncallSub.calendar.deleteTitle'),
		{ type: 'warning' }
	);
	if (!isScopeCurrent(wsId, scopeGen)) return;
	await oncallApi.removeCalendar(row.id);
	if (!isScopeCurrent(wsId, scopeGen)) return;
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchCalendars();
}

async function openExceptionsDrawer(row: ServiceCalendarItem) {
	if (!workspaceStore.activeWorkspaceId) return;
	exFetchGen += 1;
	checkGen += 1;
	currentCal.value = row;
	exceptions.value = [];
	exTotal.value = 0;
	exPage.value = 1;
	invalidateExSession();
	exDialogVisible.value = false;
	editingExId.value = null;
	checkResult.value = null;
	checkAt.value = '';
	checking.value = false;
	exDrawerVisible.value = true;
	await fetchExceptions(true);
}

async function fetchExceptions(resetPage = false) {
	const wsId = workspaceStore.activeWorkspaceId;
	const calId = currentCal.value?.id ?? null;
	if (!wsId || !calId) return;
	const scopeGen = currentScopeGen();
	const gen = ++exFetchGen;
	if (resetPage) exPage.value = 1;
	exLoading.value = true;
	try {
		const res = await oncallApi.listCalendarExceptions(calId, {
			page: exPage.value,
			page_size: exPageSize.value,
		});
		if (!isScopeCurrent(wsId, scopeGen) || gen !== exFetchGen || currentCal.value?.id !== calId) return;
		exceptions.value = res.results || [];
		exTotal.value = res.count || 0;
	} catch {
		if (!isScopeCurrent(wsId, scopeGen) || gen !== exFetchGen || currentCal.value?.id !== calId) return;
		exceptions.value = [];
		exTotal.value = 0;
	} finally {
		if (isScopeCurrent(wsId, scopeGen) && gen === exFetchGen) {
			exLoading.value = false;
		}
	}
}

function openCreateException() {
	const wsId = workspaceStore.activeWorkspaceId;
	const calId = currentCal.value?.id ?? null;
	if (!wsId || !calId) return;
	activeExSessionId = ++exSessionSeq;
	exSessionWsId = wsId;
	exSessionScopeGen = currentScopeGen();
	exSessionCalId = calId;
	exSubmitting.value = false;
	editingExId.value = null;
	resetExForm();
	exDialogVisible.value = true;
}

function openEditException(row: ServiceCalendarExceptionItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	const calId = currentCal.value?.id ?? null;
	if (!wsId || !calId) return;
	activeExSessionId = ++exSessionSeq;
	exSessionWsId = wsId;
	exSessionScopeGen = currentScopeGen();
	exSessionCalId = calId;
	exSubmitting.value = false;
	editingExId.value = row.id;
	exForm.date = row.date;
	exForm.exception_type = row.exception_type;
	exForm.name = row.name || '';
	exForm.custom_time_windows = (row.custom_time_windows || []).map((w) => ({ start: w.start, end: w.end }));
	exDialogVisible.value = true;
}

async function submitException() {
	const wsId = exSessionWsId;
	const scopeGen = exSessionScopeGen;
	const calId = exSessionCalId;
	const sessionId = activeExSessionId;
	if (!exDialogVisible.value || !isExSessionCurrent(wsId, scopeGen, calId, sessionId) || !calId) return;
	if (!exForm.date) {
		ElMessage.warning(t('message.bubu.oncallSub.calendar.exDateRequired'));
		return;
	}
	const editId = editingExId.value;
	exSubmitting.value = true;
	try {
		const payload = {
			date: exForm.date,
			exception_type: exForm.exception_type,
			name: exForm.name.trim(),
			custom_time_windows:
				exForm.exception_type === 'work' ? exForm.custom_time_windows.filter((w) => w.start && w.end) : [],
		};
		if (!isExSessionCurrent(wsId, scopeGen, calId, sessionId)) return;
		if (editId) {
			await oncallApi.updateCalendarException(calId, editId, payload);
		} else {
			await oncallApi.createCalendarException(calId, payload);
		}
		if (!isExSessionCurrent(wsId, scopeGen, calId, sessionId)) {
			if (isScopeCurrent(wsId, scopeGen)) {
				const tasks: Promise<any>[] = [fetchCalendars()];
				if (currentCal.value?.id === calId) tasks.push(fetchExceptions());
				await Promise.all(tasks);
			}
			return;
		}
		ElMessage.success(
			editId ? t('message.bubu.oncallSub.calendar.exUpdated') : t('message.bubu.oncallSub.calendar.exCreated')
		);
		exDialogVisible.value = false;
		await Promise.all([fetchExceptions(), fetchCalendars()]);
	} finally {
		if (isExSessionCurrent(wsId, scopeGen, calId, sessionId)) {
			exSubmitting.value = false;
		}
	}
}

async function deleteException(row: ServiceCalendarExceptionItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	const scopeGen = currentScopeGen();
	const calId = currentCal.value?.id ?? null;
	if (!wsId || !calId) return;
	await ElMessageBox.confirm(
		t('message.bubu.oncallSub.calendar.exDeleteConfirm', { date: row.date }),
		t('message.bubu.oncallSub.calendar.exDeleteTitle'),
		{ type: 'warning' }
	);
	if (!isScopeCurrent(wsId, scopeGen) || currentCal.value?.id !== calId) return;
	await oncallApi.removeCalendarException(calId, row.id);
	if (!isScopeCurrent(wsId, scopeGen) || currentCal.value?.id !== calId) return;
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await Promise.all([fetchExceptions(), fetchCalendars()]);
}

async function runDryRunCheck() {
	const wsId = workspaceStore.activeWorkspaceId;
	const calId = currentCal.value?.id ?? null;
	if (!wsId || !calId) return;
	const scopeGen = currentScopeGen();
	const gen = ++checkGen;
	checking.value = true;
	try {
		const res = await oncallApi.checkCalendar(calId, checkAt.value || undefined);
		if (!isScopeCurrent(wsId, scopeGen) || gen !== checkGen || currentCal.value?.id !== calId) return;
		checkResult.value = res;
	} catch {
		if (!isScopeCurrent(wsId, scopeGen) || gen !== checkGen || currentCal.value?.id !== calId) return;
		checkResult.value = null;
	} finally {
		if (isScopeCurrent(wsId, scopeGen) && gen === checkGen) {
			checking.value = false;
		}
	}
}

watch(
	calDialogVisible,
	(visible) => {
		if (!visible) invalidateCalSession();
	},
	{ flush: 'sync' }
);

watch(
	exDialogVisible,
	(visible) => {
		if (!visible) invalidateExSession();
	},
	{ flush: 'sync' }
);

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		resetWorkspaceState();
		if (wsId) fetchCalendars(true);
	}
);

onMounted(() => {
	fetchCalendars();
});

defineExpose({ fetchCalendars, openCreateCalendar, resetWorkspaceState });
</script>

<template>
	<div class="svc-cal-wrap">
		<div class="cal-toolbar">
			<p class="cal-hint">
				{{ t('message.bubu.oncallSub.calendar.toolbarHint') }}
			</p>
			<div class="cal-actions">
				<TableSearchInput v-model="searchQuery" size="small" :placeholder="t('message.bubu.oncallSub.calendar.searchPlaceholder')" width="220px" @search="fetchCalendars(true)" />
				<el-button size="small" @click="fetchCalendars()">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
				<el-button v-if="canConfigure" type="primary" size="small" @click="openCreateCalendar">{{ t('message.bubu.oncallSub.calendar.newBtn') }}</el-button>
			</div>
		</div>

		<el-table
			:data="calendars"
			v-loading="loading"
			border
			:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
			@row-dblclick="(row: ServiceCalendarItem) => canConfigure && openEditCalendar(row)"
		>
			<el-table-column :label="t('message.bubu.oncallSub.calendar.colName')" min-width="180">
				<template #default="{ row }">
					<div class="cell-name">{{ row.name }}</div>
					<div v-if="row.description" class="cell-sub">{{ row.description }}</div>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.calendar.colWorkdays')" width="160">
				<template #default="{ row }">
					{{ formatWorkDays(row.work_days) }}
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.calendar.colWindows')" min-width="180">
				<template #default="{ row }">
					<div v-if="row.time_windows?.length" class="chip-wrap">
						<el-tag v-for="(w, idx) in row.time_windows" :key="idx" size="small" effect="plain" class="mono">
							{{ w.start }} - {{ w.end }}
						</el-tag>
					</div>
					<span v-else class="muted">{{ t('message.bubu.oncallSub.calendar.allDayLabel') }}</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.calendar.colLiveStatus')" min-width="210">
				<template #default="{ row }">
					<el-tag
						v-if="row.current_status"
						size="small"
						:type="row.current_status.matched ? 'success' : 'info'"
						effect="light"
					>
						{{ row.current_status.matched ? t('message.bubu.oncallSub.calendar.inHours') : t('message.bubu.oncallSub.calendar.offHours') }}
					</el-tag>
					<span v-if="row.current_status" class="cell-sub" style="margin-left: 6px">
						{{ row.current_status.reason }}
					</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.calendar.colExceptions')" width="120" align="center">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openExceptionsDrawer(row)">
						{{ t('message.bubu.oncallSub.calendar.exceptionCount', { count: row.exception_count }) }}
					</el-button>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.domain.actions.enable')" width="76" align="center">
				<template #default="{ row }">
					<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleActive(row)" />
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.oncallSub.my.colActions')" width="210" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openExceptionsDrawer(row)">{{ t('message.bubu.oncallSub.calendar.exceptionsAndTestBtn') }}</el-button>
					<el-button v-if="canConfigure" link type="primary" @click.stop="openEditCalendar(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
					<el-button v-if="canConfigure" link type="danger" @click.stop="deleteCalendar(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
				</template>
			</el-table-column>
		</el-table>

		<PaginationBar
			v-model:page="page"
			v-model:page-size="pageSize"
			:total="total"
			@change="fetchCalendars()"
		/>

		<!-- Create / Edit ServiceCalendar Dialog -->
		<el-dialog v-model="calDialogVisible" :title="editingCalId ? t('message.bubu.oncallSub.calendar.editDialogTitle') : t('message.bubu.oncallSub.calendar.createDialogTitle')" width="580px">
			<el-form label-width="110px">
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldName')" required>
					<el-input v-model="calForm.name" :placeholder="t('message.bubu.oncallSub.calendar.fieldNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldTimezone')">
					<el-input v-model="calForm.timezone_name" placeholder="Asia/Shanghai" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldPreset')">
					<div style="display: flex; gap: 8px; flex-wrap: wrap">
						<el-button size="small" plain @click="applyCalendarPreset('7x24')">{{ t('message.bubu.oncallSub.calendar.preset7x24') }}</el-button>
						<el-button size="small" plain @click="applyCalendarPreset('5x8')">{{ t('message.bubu.oncallSub.calendar.preset5x8') }}</el-button>
						<el-button size="small" plain @click="applyCalendarPreset('night')">{{ t('message.bubu.oncallSub.calendar.presetNight') }}</el-button>
					</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldWorkdays')">
					<el-checkbox-group v-model="calForm.work_days">
						<el-checkbox v-for="w in weekdayLabels" :key="w.value" :value="w.value">
							{{ w.label }}
						</el-checkbox>
					</el-checkbox-group>
				</el-form-item>
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldWindows')">
					<div class="windows-box">
						<div v-for="(w, idx) in calForm.time_windows" :key="idx" class="win-row">
							<el-time-select
								v-model="w.start"
								start="00:00"
								step="00:30"
								end="23:30"
								:placeholder="t('message.bubu.oncallSub.calendar.startPlaceholder')"
								style="width: 120px"
							/>
							<span>{{ t('message.bubu.oncallSub.calendar.toSep') }}</span>
							<el-time-select
								v-model="w.end"
								start="00:00"
								step="00:30"
								end="24:00"
								:placeholder="t('message.bubu.oncallSub.calendar.endPlaceholder')"
								style="width: 120px"
							/>
							<el-button link type="danger" @click="removeTimeWindow(calForm.time_windows, idx)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
						</div>
						<div style="display: flex; gap: 8px; flex-wrap: wrap">
							<el-button size="small" @click="addTimeWindow(calForm.time_windows)">{{ t('message.bubu.oncallSub.calendar.addWindowBtn') }}</el-button>
							<el-button size="small" plain @click="setAllDayWindow(calForm.time_windows)">{{ t('message.bubu.oncallSub.calendar.setAllDayBtn') }}</el-button>
						</div>
						<div class="field-tip">{{ t('message.bubu.oncallSub.calendar.windowsHelp') }}</div>
					</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldDesc')">
					<el-input v-model="calForm.description" type="textarea" :rows="2" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldActive')">
					<el-switch v-model="calForm.is_active" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="calDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="calSubmitting" @click="submitCalendar">
					{{ editingCalId ? t('message.bubu.oncallSub.calendar.saveChangesBtn') : t('message.bubu.oncallSub.calendar.createSubmitBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<!-- Exceptions & Dry-Run Time Checker Drawer -->
		<el-drawer
			v-model="exDrawerVisible"
			size="680px"
			:title="currentCal ? t('message.bubu.oncallSub.calendar.drawerTitle', { name: currentCal.name }) : t('message.bubu.oncallSub.calendar.drawerTitleFallback')"
		>
			<div class="dry-run-box">
				<div class="sec-label">{{ t('message.bubu.oncallSub.calendar.dryRunTitle') }}</div>
				<div class="dry-run-row">
					<el-date-picker
						v-model="checkAt"
						type="datetime"
						value-format="YYYY-MM-DDTHH:mm:ss"
						:placeholder="t('message.bubu.oncallSub.calendar.dryRunPlaceholder')"
						style="flex: 1"
					/>
					<el-button type="primary" :loading="checking" @click="runDryRunCheck">{{ t('message.bubu.oncallSub.calendar.dryRunBtn') }}</el-button>
				</div>
				<div v-if="checkResult" class="dry-run-result">
					<el-tag :type="checkResult.matched ? 'success' : 'info'" effect="dark" size="small">
						{{ checkResult.matched ? t('message.bubu.oncallSub.calendar.dryRunMatched') : t('message.bubu.oncallSub.calendar.dryRunUnmatched') }}
					</el-tag>
					<span style="margin-left: 8px; font-size: 12px">{{ checkResult.reason }}</span>
				</div>
			</div>

			<div class="ex-header">
				<span class="sec-label">{{ t('message.bubu.oncallSub.calendar.exListTitle', { count: exTotal }) }}</span>
				<el-button v-if="canConfigure" type="primary" size="small" @click="openCreateException">{{ t('message.bubu.oncallSub.calendar.addExBtn') }}</el-button>
			</div>

			<el-table
				:data="exceptions"
				v-loading="exLoading"
				border
				size="small"
				:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
				@row-dblclick="(row: ServiceCalendarExceptionItem) => canConfigure && openEditException(row)"
			>
				<el-table-column prop="date" :label="t('message.bubu.oncallSub.calendar.colDate')" width="120" />
				<el-table-column :label="t('message.bubu.oncallSub.calendar.colType')" width="160">
					<template #default="{ row }">
						<el-tag size="small" :type="row.exception_type === 'off' ? 'warning' : 'success'" effect="plain">
							{{ row.exception_type === 'off' ? t('message.bubu.oncallSub.calendar.typeOff') : t('message.bubu.oncallSub.calendar.typeWork') }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column prop="name" :label="t('message.bubu.oncallSub.calendar.colNote')" min-width="160" />
				<el-table-column v-if="canConfigure" :label="t('message.bubu.oncallSub.my.colActions')" width="120">
					<template #default="{ row }">
						<el-button link type="primary" @click.stop="openEditException(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
						<el-button link type="danger" @click.stop="deleteException(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				v-model:page="exPage"
				v-model:page-size="exPageSize"
				:total="exTotal"
				small
				@change="fetchExceptions()"
			/>
		</el-drawer>

		<!-- Create / Edit Exception Dialog -->
		<el-dialog v-model="exDialogVisible" :title="editingExId ? t('message.bubu.oncallSub.calendar.editExTitle') : t('message.bubu.oncallSub.calendar.createExTitle')" width="480px">
			<el-form label-width="110px">
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldExDate')" required>
					<el-date-picker
						v-model="exForm.date"
						type="date"
						value-format="YYYY-MM-DD"
						:placeholder="t('message.bubu.oncallSub.calendar.fieldExDatePlaceholder')"
						style="width: 100%"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldExType')" required>
					<el-radio-group v-model="exForm.exception_type">
						<el-radio value="off">{{ t('message.bubu.oncallSub.calendar.radioOff') }}</el-radio>
						<el-radio value="work">{{ t('message.bubu.oncallSub.calendar.radioWork') }}</el-radio>
					</el-radio-group>
				</el-form-item>
				<el-form-item :label="t('message.bubu.oncallSub.calendar.fieldExNote')">
					<el-input v-model="exForm.name" :placeholder="t('message.bubu.oncallSub.calendar.fieldExNotePlaceholder')" />
				</el-form-item>
				<el-form-item v-if="exForm.exception_type === 'work'" :label="t('message.bubu.oncallSub.calendar.fieldExWindows')">
					<div class="windows-box">
						<div v-for="(w, idx) in exForm.custom_time_windows" :key="idx" class="win-row">
							<el-time-select v-model="w.start" start="00:00" step="00:30" end="23:30" style="width: 110px" />
							<span>{{ t('message.bubu.oncallSub.calendar.toSep') }}</span>
							<el-time-select v-model="w.end" start="00:00" step="00:30" end="24:00" style="width: 110px" />
							<el-button link type="danger" @click="removeTimeWindow(exForm.custom_time_windows, idx)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
						</div>
						<div style="display: flex; gap: 8px; flex-wrap: wrap">
							<el-button size="small" @click="addTimeWindow(exForm.custom_time_windows)">{{ t('message.bubu.oncallSub.calendar.addCustomWindowBtn') }}</el-button>
							<el-button size="small" plain @click="setAllDayWindow(exForm.custom_time_windows)">{{ t('message.bubu.oncallSub.calendar.setAllDayBtn') }}</el-button>
						</div>
						<div class="field-tip">{{ t('message.bubu.oncallSub.calendar.exWindowsHelp') }}</div>
					</div>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="exDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitException">{{ t('message.bubu.domain.actions.save') }}</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.cal-toolbar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.cal-hint {
	margin: 0;
	font-size: 12.5px;
	color: var(--ah-ink-muted, #64748b);
}
.cal-actions {
	display: flex;
	gap: 8px;
}
.cell-name {
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.cell-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.chip-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.windows-box {
	width: 100%;
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.win-row {
	display: flex;
	align-items: center;
	gap: 8px;
}
.field-tip {
	font-size: 11.5px;
	color: #94a3b8;
	line-height: 1.4;
}
.dry-run-box {
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 12px;
	margin-bottom: 16px;
}
.dry-run-row {
	display: flex;
	gap: 8px;
	margin-top: 8px;
}
.dry-run-result {
	margin-top: 10px;
	display: flex;
	align-items: center;
}
.ex-header {
	display: flex;
	align-items: center;
	justify-content: space-between;
	margin-bottom: 10px;
}
.sec-label {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink, #1e293b);
}
.muted {
	color: #94a3b8;
	font-size: 12px;
}
.mono {
	font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
}
</style>
