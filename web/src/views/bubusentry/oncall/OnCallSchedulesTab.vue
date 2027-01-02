<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	oncallApi,
	type MyShiftBlock,
	type NotificationChannelItem,
	type OnCallCalendarDay,
	type OnCallScheduleItem,
} from '/@/api/bubusentry/oncall';
import type {
	OrgDeptItem,
	OrgRoleItem,
	OrgUserItem,
	TeamItem,
	WorkspaceMemberItem,
} from '/@/api/bubusentry/workspace';
import { resolvedIsDark } from '/@/utils/appearance';
import OnCallCalendarCard from './OnCallCalendarCard.vue';
import OnCallLayerDialog from './OnCallLayerDialog.vue';
import OnCallScheduleDialogs from './OnCallScheduleDialogs.vue';

const props = defineProps<{
	schedules: OnCallScheduleItem[];
	selectedSchedule: OnCallScheduleItem | null;
	scopeGen?: number;
	channels: NotificationChannelItem[];
	teams: TeamItem[];
	members: WorkspaceMemberItem[];
	orgDepts: OrgDeptItem[];
	orgRoles: OrgRoleItem[];
	orgUsers: OrgUserItem[];
	orgTeamsMap: Record<number, number[]>;
	canHandle: boolean;
	canConfigure: boolean;
}>();

const emit = defineEmits<{
	(e: 'update:selectedSchedule', val: OnCallScheduleItem | null): void;
	(e: 'refresh-all'): void;
}>();

const { t } = useI18n();

const channelActiveMap = computed<Record<number, boolean>>(() =>
	Object.fromEntries((props.channels || []).map((c) => [c.id, Boolean(c.is_active)]))
);

function isNotifyChannelActive(ch: { id: number; is_active?: boolean }): boolean {
	if (typeof ch.is_active === 'boolean') return ch.is_active;
	if (ch.id in channelActiveMap.value) return channelActiveMap.value[ch.id];
	return true;
}

const overrides = ref<any[]>([]);
const loadedOverridesScheduleId = ref<number | null>(null);
const overridesLoading = ref(false);
let overridesGen = 0;
const calendarCardRef = ref<InstanceType<typeof OnCallCalendarCard> | null>(null);
const layerDialogRef = ref<InstanceType<typeof OnCallLayerDialog> | null>(null);
const dialogsRef = ref<InstanceType<typeof OnCallScheduleDialogs> | null>(null);

const pillPalettesLight = [
	{ bg: '#eef2ff', border: '#c7d2fe', text: '#3730a3', dot: '#4f46e5' },
	{ bg: '#ecfdf5', border: '#a7f3d0', text: '#065f46', dot: '#059669' },
	{ bg: '#f5f3ff', border: '#ddd6fe', text: '#5b21b6', dot: '#7c3aed' },
	{ bg: '#f0f9ff', border: '#bae6fd', text: '#075985', dot: '#0284c7' },
	{ bg: '#fff1f2', border: '#fecdd3', text: '#9f1239', dot: '#e11d48' },
	{ bg: '#f0fdfa', border: '#99f6e4', text: '#115e59', dot: '#0d9488' },
];
const pillPalettesDark = [
	{ bg: 'rgba(99, 102, 241, 0.22)', border: 'rgba(129, 140, 248, 0.42)', text: '#e0e7ff', dot: '#818cf8' },
	{ bg: 'rgba(16, 185, 129, 0.20)', border: 'rgba(52, 211, 153, 0.40)', text: '#d1fae5', dot: '#34d399' },
	{ bg: 'rgba(139, 92, 246, 0.22)', border: 'rgba(167, 139, 250, 0.42)', text: '#ede9fe', dot: '#a78bfa' },
	{ bg: 'rgba(14, 165, 233, 0.20)', border: 'rgba(56, 189, 248, 0.40)', text: '#e0f2fe', dot: '#38bdf8' },
	{ bg: 'rgba(244, 63, 94, 0.20)', border: 'rgba(251, 113, 133, 0.40)', text: '#ffe4e6', dot: '#fb7185' },
	{ bg: 'rgba(20, 184, 166, 0.20)', border: 'rgba(45, 212, 191, 0.40)', text: '#ccfbf1', dot: '#2dd4bf' },
];

function userPillStyle(userId?: number | null, isOverride = false) {
	const dark = resolvedIsDark.value;
	if (isOverride) {
		return dark
			? {
					backgroundColor: 'rgba(245, 158, 11, 0.22)',
					borderColor: 'rgba(251, 191, 36, 0.45)',
					color: '#fef3c7',
					'--dot-color': '#fbbf24',
				}
			: {
					backgroundColor: '#fffbeb',
					borderColor: '#fde68a',
					color: '#92400e',
					'--dot-color': '#d97706',
				};
	}
	const palettes = dark ? pillPalettesDark : pillPalettesLight;
	const p = palettes[(userId || 0) % palettes.length];
	return {
		backgroundColor: p.bg,
		borderColor: p.border,
		color: p.text,
		'--dot-color': p.dot,
	};
}

function summarizeLayerRowSlots(row: any): Array<{ user_id: number; name: string; totalUnits: number; unitLabel: string }> {
	const usersInfo: any[] = row.users_info || [];
	const interval = Math.max(1, Number(row.rotation_interval) || 1);
	const unitLabel =
		row.rotation_type === 'weekly'
			? t('message.bubu.oncall.unitWeek')
			: t('message.bubu.oncall.unitDay');
	const runs: Array<{ user_id: number; name: string; span: number }> = [];
	for (const u of usersInfo) {
		const prev = runs[runs.length - 1];
		if (prev && prev.user_id === u.id) {
			prev.span += 1;
		} else {
			runs.push({ user_id: u.id, name: u.name || u.username, span: 1 });
		}
	}
	return runs.map((r) => ({
		user_id: r.user_id,
		name: r.name,
		totalUnits: r.span * interval,
		unitLabel,
	}));
}

async function loadOverrides(scheduleId: number) {
	const gen = ++overridesGen;
	if (loadedOverridesScheduleId.value !== scheduleId) {
		overrides.value = [];
		loadedOverridesScheduleId.value = null;
	}
	overridesLoading.value = true;
	try {
		const ovRes = await oncallApi.listOverrides(scheduleId);
		if (gen !== overridesGen || props.selectedSchedule?.id !== scheduleId) return;
		overrides.value = (ovRes as any).results || [];
		loadedOverridesScheduleId.value = scheduleId;
	} catch {
		if (gen === overridesGen) {
			overrides.value = [];
			loadedOverridesScheduleId.value = null;
		}
	} finally {
		if (gen === overridesGen) overridesLoading.value = false;
	}
}

async function loadScheduleDetail(scheduleId: number) {
	await Promise.all([
		calendarCardRef.value?.loadCalendar?.(scheduleId),
		loadOverrides(scheduleId),
	]);
}

function clearDetail() {
	overridesGen += 1;
	overrides.value = [];
	loadedOverridesScheduleId.value = null;
	overridesLoading.value = false;
	calendarCardRef.value?.clear?.();
	dialogsRef.value?.resetWorkspaceState?.();
	layerDialogRef.value?.resetWorkspaceState?.();
}

function selectSchedule(s: OnCallScheduleItem) {
	if (props.selectedSchedule?.id === s.id) return;
	overridesGen += 1;
	overrides.value = [];
	loadedOverridesScheduleId.value = null;
	calendarCardRef.value?.clear?.();
	dialogsRef.value?.resetScheduleEditState?.();
	layerDialogRef.value?.resetWorkspaceState?.();
	emit('update:selectedSchedule', s);
}

watch(
	[() => props.selectedSchedule?.id ?? null, () => props.scopeGen ?? 0],
	([scheduleId]) => {
		if (!scheduleId) {
			overridesGen += 1;
			overrides.value = [];
			loadedOverridesScheduleId.value = null;
			overridesLoading.value = false;
			return;
		}
		if (loadedOverridesScheduleId.value !== scheduleId) {
			overrides.value = [];
			loadedOverridesScheduleId.value = null;
		}
		loadOverrides(scheduleId);
	},
	{ immediate: true }
);

function handleDayDoubleClick(day: OnCallCalendarDay) {
	if (day.is_override && day.override_id) {
		const existing = overrides.value.find((o) => o.id === day.override_id);
		if (existing) {
			dialogsRef.value?.openEditOverride(existing);
			return;
		}
		dialogsRef.value?.openEditOverrideFromDay(day);
		return;
	}
	dialogsRef.value?.openCreateOverrideForDate(day.date, day.handoff_hour ?? 9);
}

function openCreateOverride() {
	const dateStr = calendarCardRef.value?.getSelectedDate() || new Date().toISOString().slice(0, 10);
	dialogsRef.value?.openCreateOverrideForDate(dateStr, 0);
}

async function deleteSchedule(s: OnCallScheduleItem) {
	await ElMessageBox.confirm(
		t('message.bubu.oncall.confirmDeleteSchedule', { name: s.name }),
		t('message.bubu.oncall.confirmDeleteScheduleTitle'),
		{ type: 'warning' }
	);
	await oncallApi.removeSchedule(s.id);
	if (props.selectedSchedule?.id === s.id) emit('update:selectedSchedule', null);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	emit('refresh-all');
}

async function deleteLayer(layerId: number) {
	const scheduleId = props.selectedSchedule?.id;
	if (!scheduleId) return;
	const gen = overridesGen;
	await ElMessageBox.confirm(
		t('message.bubu.oncall.confirmRemoveLayer'),
		t('message.bubu.oncall.confirmRemoveLayerTitle'),
		{ type: 'warning' }
	);
	if (props.selectedSchedule?.id !== scheduleId || overridesGen !== gen) return;
	await oncallApi.removeLayer(scheduleId, layerId);
	if (props.selectedSchedule?.id !== scheduleId || overridesGen !== gen) return;
	ElMessage.success(t('message.bubu.oncall.msgLayerRemoved'));
	emit('refresh-all');
}

async function deleteOverride(row: any) {
	const scheduleId = props.selectedSchedule?.id;
	if (!scheduleId || loadedOverridesScheduleId.value !== scheduleId) return;
	const gen = overridesGen;
	await ElMessageBox.confirm(
		t('message.bubu.oncall.confirmDeleteOverride'),
		t('message.bubu.oncall.confirmDeleteOverrideTitle'),
		{ type: 'warning' }
	);
	if (props.selectedSchedule?.id !== scheduleId || overridesGen !== gen) return;
	await oncallApi.removeOverride(scheduleId, row.id);
	if (props.selectedSchedule?.id !== scheduleId || overridesGen !== gen) return;
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	emit('refresh-all');
}

async function deleteOverrideById(overrideId: number) {
	const scheduleId = props.selectedSchedule?.id;
	if (!scheduleId) return;
	const gen = overridesGen;
	await ElMessageBox.confirm(
		t('message.bubu.oncall.confirmRevokeOverride'),
		t('message.bubu.oncall.confirmRevokeOverrideTitle'),
		{ type: 'warning' }
	);
	if (props.selectedSchedule?.id !== scheduleId || overridesGen !== gen) return;
	await oncallApi.removeOverride(scheduleId, overrideId);
	if (props.selectedSchedule?.id !== scheduleId || overridesGen !== gen) return;
	ElMessage.success(t('message.bubu.oncall.msgOverrideRevoked'));
	emit('refresh-all');
}

defineExpose({
	openCreateSchedule: () => dialogsRef.value?.openCreateSchedule(),
	loadScheduleDetail,
	clearDetail,
	openOverrideForShift: (shift: MyShiftBlock) => dialogsRef.value?.openOverrideForShift(shift),
});
</script>

<template>
	<div>
		<div class="schedule-layout">
			<aside class="schedule-list">
				<div class="rail-title">{{ t('message.bubu.oncall.allSchedulesTitle', { count: schedules.length }) }}</div>
				<el-empty v-if="schedules.length === 0" :description="t('message.bubu.oncall.emptySchedules')" />
				<div
					v-for="s in schedules"
					:key="s.id"
					class="sched-item"
					:class="{ active: selectedSchedule?.id === s.id }"
					:title="canConfigure ? t('message.bubu.oncall.scheduleCardHintEdit') : t('message.bubu.oncall.scheduleCardHintView')"
					@click="selectSchedule(s)"
					@dblclick.stop="canConfigure && dialogsRef?.openEditSchedule(s)"
				>
					<div class="sched-head">
						<span class="sched-name">{{ s.name }}</span>
						<span v-if="canConfigure" class="sched-ops" @click.stop>
							<el-button link type="primary" size="small" @click="dialogsRef?.openEditSchedule(s)">
								{{ t('message.bubu.domain.actions.edit') }}
							</el-button>
							<el-button link type="danger" size="small" @click="deleteSchedule(s)">
								{{ t('message.bubu.domain.actions.delete') }}
							</el-button>
						</span>
					</div>
					<div class="sched-meta">
						<span>{{ s.timezone_name }}</span>
						<span v-if="s.team_name">{{ s.team_name }}</span>
					</div>
					<div class="oncall-now">
						<span class="muted">{{ t('message.bubu.oncall.oncallNow') }}</span>
						<span
							v-if="s.current_oncall"
							class="mini-pill"
							:style="userPillStyle(s.current_oncall.user.id, s.current_oncall.source === 'override')"
						>
							<i class="pill-dot" />
							{{ s.current_oncall.user.name || s.current_oncall.user.username }}
							<template v-if="s.current_oncall.source === 'override'">{{ t('message.bubu.oncall.overrideTagInline') }}</template>
						</span>
						<span v-else class="muted">{{ t('message.bubu.oncall.noLayersConfigured') }}</span>
					</div>
				</div>
			</aside>

			<section class="schedule-detail">
				<el-empty v-if="!selectedSchedule" :description="t('message.bubu.oncall.selectOrCreateSchedule')" />
				<template v-else>
					<div class="section-bar">
						<div
							class="sec-identity"
							:title="canConfigure ? t('message.bubu.oncall.dblclickEditSchedule') : undefined"
							@dblclick="canConfigure && dialogsRef?.openEditSchedule(selectedSchedule)"
						>
							<h3 class="sec-title">{{ selectedSchedule.name }}</h3>
							<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
								<span class="muted">
									{{ t('message.bubu.oncall.currentOnCallLabel') }}
									<strong v-if="selectedSchedule.current_oncall" style="color: var(--ah-ink-strong, #18181b)">
										{{ selectedSchedule.current_oncall.user.name || selectedSchedule.current_oncall.user.username }}
									</strong>
									<span v-else>{{ t('message.bubu.oncall.noCurrentOnCall') }}</span>
								</span>
								<el-tag
									v-for="ch in selectedSchedule.notify_channels_info || []"
									:key="ch.id"
									size="small"
									:type="isNotifyChannelActive(ch) ? 'success' : 'danger'"
									effect="plain"
									:class="{ 'channel-tag-disabled': !isNotifyChannelActive(ch) }"
								>
									<span :class="{ 'channel-name-disabled': !isNotifyChannelActive(ch) }">
										{{ t('message.bubu.oncall.channelTag', { name: ch.name }) }}
									</span>
									<span v-if="!isNotifyChannelActive(ch)" class="channel-disabled-badge">
										· {{ t('message.bubu.oncall.channelDisabledSuffix') }}
									</span>
								</el-tag>
							</div>
						</div>
						<div class="sec-btns">
							<el-button v-if="canConfigure" size="small" @click="dialogsRef?.openEditSchedule(selectedSchedule)">
								{{ t('message.bubu.oncall.btnEditSchedule') }}
							</el-button>
							<el-button v-if="canConfigure" size="small" type="primary" @click="layerDialogRef?.openCreate()">
								{{ t('message.bubu.oncall.btnAddLayer') }}
							</el-button>
							<el-button v-if="canHandle" size="small" @click="openCreateOverride">
								{{ t('message.bubu.oncall.btnAddOverride') }}
							</el-button>
						</div>
					</div>

					<OnCallCalendarCard
						ref="calendarCardRef"
						:selected-schedule="selectedSchedule"
						:scope-gen="scopeGen"
						:can-handle="canHandle"
						:user-pill-style="userPillStyle"
						@day-dblclick="handleDayDoubleClick"
						@revoke-override="deleteOverrideById"
					/>

					<div class="sub-block">
						<div class="sub-title">{{ t('message.bubu.oncall.layersSectionTitle', { count: selectedSchedule.layers.length }) }}</div>
						<el-table
							:data="selectedSchedule.layers"
							size="small"
							:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
							@row-dblclick="(row: any) => canConfigure && layerDialogRef?.openEdit(row)"
						>
							<el-table-column prop="name" :label="t('message.bubu.oncall.colLayerName')" width="150" />
							<el-table-column :label="t('message.bubu.oncall.colRotationCycle')" width="180">
								<template #default="{ row }">
									{{
										t(
											row.rotation_type === 'weekly'
												? 'message.bubu.oncall.rotationEveryWeeks'
												: 'message.bubu.oncall.rotationEveryDays',
											{ interval: row.rotation_interval, hour: row.handoff_hour }
										)
									}}
								</template>
							</el-table-column>
							<el-table-column :label="t('message.bubu.oncall.colRotationSequence')">
								<template #default="{ row }">
									<div class="seq-wrap">
										<span
											v-for="(item, idx) in summarizeLayerRowSlots(row)"
											:key="`${item.user_id}_${idx}`"
											class="mini-pill"
											:style="userPillStyle(item.user_id)"
										>
											<i class="pill-dot" />
											{{ idx + 1 }}. {{ item.name }}
											<em class="pill-span">×{{ item.totalUnits }}{{ item.unitLabel }}</em>
										</span>
									</div>
								</template>
							</el-table-column>
							<el-table-column v-if="canConfigure" :label="t('message.bubu.oncall.colActions')" width="120">
								<template #default="{ row }">
									<el-button link type="primary" @click.stop="layerDialogRef?.openEdit(row)">
										{{ t('message.bubu.domain.actions.edit') }}
									</el-button>
									<el-button link type="danger" @click.stop="deleteLayer(row.id)">
										{{ t('message.bubu.domain.actions.remove') }}
									</el-button>
								</template>
							</el-table-column>
						</el-table>
					</div>

					<div v-if="overrides.length > 0" class="sub-block">
						<div class="sub-title">{{ t('message.bubu.oncall.overridesSectionTitle', { count: overrides.length }) }}</div>
						<el-table
							:data="overrides"
							size="small"
							:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
							@row-dblclick="(row: any) => canHandle && dialogsRef?.openEditOverride(row)"
						>
							<el-table-column :label="t('message.bubu.oncall.colOverrideUser')" width="140">
								<template #default="{ row }">
									{{ row.user_info?.name || row.user_info?.username }}
								</template>
							</el-table-column>
							<el-table-column prop="starts_at" :label="t('message.bubu.oncall.colStartTime')" width="180" />
							<el-table-column prop="ends_at" :label="t('message.bubu.oncall.colEndTime')" width="180" />
							<el-table-column prop="reason" :label="t('message.bubu.oncall.colOverrideReason')" />
							<el-table-column v-if="canHandle" :label="t('message.bubu.oncall.colActions')" width="120">
								<template #default="{ row }">
									<el-button link type="primary" @click.stop="dialogsRef?.openEditOverride(row)">
										{{ t('message.bubu.domain.actions.edit') }}
									</el-button>
									<el-button link type="danger" @click.stop="deleteOverride(row)">
										{{ t('message.bubu.domain.actions.delete') }}
									</el-button>
								</template>
							</el-table-column>
						</el-table>
					</div>
				</template>
			</section>
		</div>

		<OnCallScheduleDialogs
			ref="dialogsRef"
			:selected-schedule="selectedSchedule"
			:channels="channels"
			:teams="teams"
			:members="members"
			:org-users="orgUsers"
			@schedule-created="(created) => emit('update:selectedSchedule', created)"
			@refresh-all="emit('refresh-all')"
		/>

		<OnCallLayerDialog
			ref="layerDialogRef"
			:selected-schedule="selectedSchedule"
			:teams="teams"
			:members="members"
			:org-depts="orgDepts"
			:org-roles="orgRoles"
			:org-users="orgUsers"
			:org-teams-map="orgTeamsMap"
			:user-pill-style="userPillStyle"
			@saved="emit('refresh-all')"
		/>
	</div>
</template>

<style scoped lang="scss">
.schedule-layout {
	display: grid;
	grid-template-columns: 290px minmax(0, 1fr);
	align-items: start;
	gap: 16px;
}
@container bubu-main (max-width: 1360px) {
	.schedule-layout { grid-template-columns: 240px minmax(0, 1fr); gap: 12px; }
}
@container bubu-main (max-width: 960px) {
	.schedule-layout { grid-template-columns: 1fr; }
}
.schedule-list,
.schedule-detail {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e6e8ec);
	border-radius: 12px;
	padding: 16px;
	min-width: 0;
	overflow: hidden;
}
.rail-title {
	font-size: 12px;
	font-weight: 600;
	color: var(--ah-ink-muted, #71717a);
	margin-bottom: 10px;
}
.sched-item {
	border: 1px solid var(--ah-border, #eceef2);
	border-radius: 10px;
	padding: 11px 12px;
	margin-bottom: 8px;
	cursor: pointer;
	transition: border-color 0.14s ease, background-color 0.14s ease;
	&:hover {
		background: var(--ah-surface-subtle, #fafafa);
		border-color: var(--ah-border-strong, #d4d4d8);
	}
	&.active {
		border-color: var(--el-color-primary, #2563eb);
		background: var(--ah-surface-subtle, #fafafa);
		box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
	}
}
.sched-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
}
.sched-name {
	font-weight: 600;
	font-size: 13.5px;
	color: var(--ah-ink-strong, #18181b);
}
.sched-ops {
	display: inline-flex;
	gap: 2px;
}
.sched-meta {
	display: flex;
	gap: 10px;
	font-size: 12px;
	color: #71717a;
	margin: 4px 0 8px;
}
.oncall-now {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 6px;
	font-size: 12px;
}
.section-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	flex-wrap: wrap;
	gap: 10px;
	padding-bottom: 12px;
	border-bottom: 1px solid var(--ah-border, #f1f3f6);
	margin-bottom: 16px;
}
.sec-identity {
	cursor: pointer;
}
.sec-title {
	margin: 0 0 3px;
	font-size: 16px;
	font-weight: 600;
	color: var(--ah-ink-strong, #18181b);
}
.sec-btns {
	display: flex;
	gap: 8px;
}
.mini-pill {
	display: inline-flex;
	align-items: center;
	gap: 5px;
	padding: 3px 7px;
	border-radius: 6px;
	border: 1px solid transparent;
	font-size: 11.5px;
	font-weight: 500;
	max-width: 100%;
}
.pill-dot {
	width: 6px;
	height: 6px;
	border-radius: 999px;
	background: var(--dot-color, #4f46e5);
	flex-shrink: 0;
}
.sub-block {
	margin-bottom: 18px;
}
.sub-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink, #3f3f46);
	margin-bottom: 8px;
}
.seq-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
}
.muted {
	font-size: 12px;
	color: #71717a;
}
.pill-span {
	font-style: normal;
	font-weight: 700;
	opacity: 0.85;
	margin-left: 2px;
}
.channel-tag-disabled {
	border-style: dashed;
}
.channel-name-disabled {
	text-decoration: line-through;
}
.channel-disabled-badge {
	margin-left: 3px;
	font-weight: 600;
}
</style>
