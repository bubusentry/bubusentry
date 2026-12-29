<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	oncallApi,
	type MyShiftBlock,
	type NotificationChannelItem,
	type OnCallCalendarDay,
	type OnCallScheduleItem,
} from '/@/api/bubusentry/oncall';
import type { OrgUserItem, TeamItem, WorkspaceMemberItem } from '/@/api/bubusentry/workspace';

const props = defineProps<{
	selectedSchedule: OnCallScheduleItem | null;
	channels: NotificationChannelItem[];
	teams: TeamItem[];
	members: WorkspaceMemberItem[];
	orgUsers: OrgUserItem[];
}>();

const emit = defineEmits<{
	(e: 'schedule-created', created: OnCallScheduleItem): void;
	(e: 'refresh-all'): void;
}>();

const { t } = useI18n();

const scheduleDialogVisible = ref(false);
const editingScheduleId = ref<number | null>(null);
const scheduleForm = reactive({
	name: '',
	description: '',
	team: null as number | null,
	timezone_name: 'Asia/Shanghai',
	notify_channel_ids: [] as number[],
});

const overrideDialogVisible = ref(false);
const editingOverrideId = ref<number | null>(null);
const overrideForm = reactive({
	user_id: null as number | null,
	timeRange: [] as Date[],
	reason: '',
});

function buildDayRange(dateStr: string, handoffHour = 0): [Date, Date] {
	const [y, m, d] = dateStr.split('-').map(Number);
	const start = new Date(y, m - 1, d, handoffHour, 0, 0);
	const end = new Date(start.getTime() + 24 * 3600 * 1000);
	return [start, end];
}

function openCreateSchedule() {
	editingScheduleId.value = null;
	scheduleForm.name = '';
	scheduleForm.description = '';
	scheduleForm.team = props.teams[0]?.id ?? null;
	scheduleForm.timezone_name = 'Asia/Shanghai';
	scheduleForm.notify_channel_ids = props.channels.slice(0, 1).map((c) => c.id);
	scheduleDialogVisible.value = true;
}

function openEditSchedule(s: OnCallScheduleItem) {
	editingScheduleId.value = s.id;
	scheduleForm.name = s.name;
	scheduleForm.description = s.description || '';
	scheduleForm.team = s.team;
	scheduleForm.timezone_name = s.timezone_name || 'Asia/Shanghai';
	scheduleForm.notify_channel_ids = [...(s.notify_channel_ids || [])];
	scheduleDialogVisible.value = true;
}

async function submitSchedule() {
	if (!scheduleForm.name.trim()) {
		ElMessage.warning(t('message.bubu.oncall.msgScheduleNameRequired'));
		return;
	}
	const payload = {
		name: scheduleForm.name.trim(),
		description: scheduleForm.description.trim(),
		team: scheduleForm.team,
		timezone_name: scheduleForm.timezone_name,
		notify_channel_ids: scheduleForm.notify_channel_ids,
	};
	if (editingScheduleId.value) {
		await oncallApi.updateSchedule(editingScheduleId.value, payload);
		ElMessage.success(t('message.bubu.oncall.msgScheduleUpdated'));
	} else {
		const created = await oncallApi.createSchedule(payload);
		emit('schedule-created', created);
		ElMessage.success(t('message.bubu.oncall.msgScheduleCreated'));
	}
	scheduleDialogVisible.value = false;
	emit('refresh-all');
}

function openCreateOverrideForDate(dateStr: string, handoffHour = 0) {
	editingOverrideId.value = null;
	overrideForm.user_id = props.members[0]?.user_info.id ?? null;
	overrideForm.timeRange = buildDayRange(dateStr, handoffHour);
	overrideForm.reason = '';
	overrideDialogVisible.value = true;
}

function openEditOverride(row: any) {
	editingOverrideId.value = row.id;
	overrideForm.user_id = row.user_info?.id ?? null;
	overrideForm.timeRange = [new Date(row.starts_at), new Date(row.ends_at)];
	overrideForm.reason = row.reason || '';
	overrideDialogVisible.value = true;
}

function openEditOverrideFromDay(day: OnCallCalendarDay) {
	editingOverrideId.value = day.override_id ?? null;
	overrideForm.user_id = day.primary_user?.id ?? props.members[0]?.user_info.id ?? null;
	const start = day.override_starts_at ? new Date(day.override_starts_at) : buildDayRange(day.date)[0];
	const end = day.override_ends_at ? new Date(day.override_ends_at) : buildDayRange(day.date)[1];
	overrideForm.timeRange = [start, end];
	overrideForm.reason = day.override_reason || '';
	overrideDialogVisible.value = true;
}

function openOverrideForShift(shift: MyShiftBlock) {
	editingOverrideId.value = null;
	overrideForm.user_id = null;
	const start = new Date(`${shift.start_date}T${String(shift.handoff_hour || 9).padStart(2, '0')}:00:00`);
	const endDate = new Date(`${shift.end_date}T${String(shift.handoff_hour || 9).padStart(2, '0')}:00:00`);
	endDate.setDate(endDate.getDate() + 1);
	overrideForm.timeRange = [start, endDate];
	overrideForm.reason = t('message.bubu.oncall.overrideRequestReason', {
		start: shift.start_date,
		end: shift.end_date,
	});
	overrideDialogVisible.value = true;
}

async function submitOverride() {
	if (!props.selectedSchedule || !overrideForm.user_id || overrideForm.timeRange.length !== 2) {
		ElMessage.warning(t('message.bubu.oncall.msgOverrideInvalid'));
		return;
	}
	const payload = {
		user_id: overrideForm.user_id,
		starts_at: overrideForm.timeRange[0].toISOString(),
		ends_at: overrideForm.timeRange[1].toISOString(),
		reason: overrideForm.reason.trim(),
	};
	if (editingOverrideId.value) {
		await oncallApi.updateOverride(props.selectedSchedule.id, editingOverrideId.value, payload);
		ElMessage.success(t('message.bubu.oncall.msgOverrideUpdated'));
	} else {
		await oncallApi.createOverride(props.selectedSchedule.id, payload);
		ElMessage.success(t('message.bubu.oncall.msgOverrideCreated'));
	}
	overrideDialogVisible.value = false;
	emit('refresh-all');
}

function resetScheduleEditState() {
	overrideDialogVisible.value = false;
	editingOverrideId.value = null;
}

function resetWorkspaceState() {
	scheduleDialogVisible.value = false;
	editingScheduleId.value = null;
	resetScheduleEditState();
}

defineExpose({
	openCreateSchedule,
	openEditSchedule,
	openCreateOverrideForDate,
	openEditOverride,
	openEditOverrideFromDay,
	openOverrideForShift,
	resetScheduleEditState,
	resetWorkspaceState,
});
</script>

<template>
	<el-dialog
		v-model="scheduleDialogVisible"
		:title="editingScheduleId ? t('message.bubu.oncall.dialogEditSchedule') : t('message.bubu.oncall.dialogCreateSchedule')"
		width="460px"
	>
		<el-form label-position="top">
			<el-form-item :label="t('message.bubu.oncall.fieldScheduleName')" required>
				<el-input v-model="scheduleForm.name" :placeholder="t('message.bubu.oncall.placeholderScheduleName')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.oncall.fieldTeam')">
				<el-select
					v-model="scheduleForm.team"
					clearable
					:placeholder="t('message.bubu.oncall.placeholderSelectTeam')"
					style="width: 100%"
				>
					<el-option v-for="tm in teams" :key="tm.id" :label="tm.name" :value="tm.id" />
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.oncall.fieldScheduleChannels')">
				<el-select
					v-model="scheduleForm.notify_channel_ids"
					multiple
					filterable
					style="width: 100%"
					:placeholder="t('message.bubu.oncall.placeholderSelectChannels')"
				>
					<el-option v-for="c in channels" :key="c.id" :label="`${c.name} (${c.channel_type})`" :value="c.id" />
				</el-select>
				<div class="field-help">{{ t('message.bubu.oncall.helpScheduleChannels') }}</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.oncall.fieldTimezone')">
				<el-input v-model="scheduleForm.timezone_name" :placeholder="t('message.bubu.oncall.placeholderTimezone')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.oncall.fieldDescription')">
				<el-input
					v-model="scheduleForm.description"
					type="textarea"
					:rows="2"
					:placeholder="t('message.bubu.oncall.placeholderScheduleDesc')"
				/>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="scheduleDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" @click="submitSchedule">
				{{ editingScheduleId ? t('message.bubu.oncall.btnSaveChanges') : t('message.bubu.domain.actions.create') }}
			</el-button>
		</template>
	</el-dialog>

	<el-dialog
		v-model="overrideDialogVisible"
		:title="editingOverrideId ? t('message.bubu.oncall.dialogEditOverride') : t('message.bubu.oncall.dialogCreateOverride')"
		width="500px"
	>
		<el-form label-position="top">
			<el-form-item :label="t('message.bubu.oncall.fieldOverrideUser')" required>
				<el-select
					v-model="overrideForm.user_id"
					filterable
					:placeholder="t('message.bubu.oncall.placeholderSelectUser')"
					style="width: 100%"
				>
					<el-option
						v-for="u in orgUsers"
						:key="u.id"
						:label="`${u.name || u.username} (${u.username})${u.dept_name ? ' · ' + u.dept_name : ''}`"
						:value="u.id"
					/>
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.oncall.fieldOverrideRange')" required>
				<el-date-picker
					v-model="overrideForm.timeRange"
					type="datetimerange"
					:range-separator="t('message.bubu.oncall.rangeSeparator')"
					:start-placeholder="t('message.bubu.oncall.colStartTime')"
					:end-placeholder="t('message.bubu.oncall.colEndTime')"
					style="width: 100%"
				/>
			</el-form-item>
			<el-form-item :label="t('message.bubu.oncall.colOverrideReason')">
				<el-input v-model="overrideForm.reason" :placeholder="t('message.bubu.oncall.placeholderOverrideReason')" />
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="overrideDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" @click="submitOverride">{{ t('message.bubu.oncall.btnSaveOverride') }}</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
