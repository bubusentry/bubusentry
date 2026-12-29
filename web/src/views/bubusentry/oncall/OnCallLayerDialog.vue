<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { VueDraggable } from 'vue-draggable-plus';
import { oncallApi, type OnCallScheduleItem } from '/@/api/bubusentry/oncall';
import type {
	OrgDeptItem,
	OrgRoleItem,
	OrgUserItem,
	TeamItem,
	WorkspaceMemberItem,
} from '/@/api/bubusentry/workspace';

interface RotationSlot {
	key: string;
	user_id: number;
	span: number;
}

const props = defineProps<{
	selectedSchedule: OnCallScheduleItem | null;
	teams: TeamItem[];
	members: WorkspaceMemberItem[];
	orgDepts: OrgDeptItem[];
	orgRoles: OrgRoleItem[];
	orgUsers: OrgUserItem[];
	orgTeamsMap: Record<number, number[]>;
	userPillStyle: (userId?: number | null, isOverride?: boolean) => Record<string, string>;
}>();

const emit = defineEmits<{
	(e: 'saved'): void;
}>();

const { t } = useI18n();

let slotKeySeq = 1;
const visible = ref(false);
const editingLayerId = ref<number | null>(null);
const layerQuickSourceType = ref<'dept' | 'role' | 'team'>('dept');
const layerQuickSourceId = ref<number | null>(null);
const layerPickUserId = ref<number | null>(null);
const layerSlots = ref<RotationSlot[]>([]);

const layerForm = reactive({
	name: '',
	priority: 10,
	rotation_type: 'weekly' as 'daily' | 'weekly',
	rotation_interval: 1,
	handoff_hour: 9,
	start_time: new Date(),
	user_ids: [] as number[],
});

function compressUserIdsToSlots(ids: number[]): RotationSlot[] {
	const result: RotationSlot[] = [];
	for (const rawId of ids || []) {
		const uid = Number(rawId);
		if (!uid) continue;
		const prev = result[result.length - 1];
		if (prev && prev.user_id === uid) {
			prev.span += 1;
		} else {
			result.push({ key: `slot_${slotKeySeq++}`, user_id: uid, span: 1 });
		}
	}
	return result;
}

function expandSlotsToUserIds(slots: RotationSlot[]): number[] {
	const out: number[] = [];
	for (const s of slots) {
		const count = Math.max(1, Math.min(30, Number(s.span) || 1));
		for (let i = 0; i < count; i += 1) {
			out.push(s.user_id);
		}
	}
	return out;
}

function resolveUserLabel(uid: number): string {
	const u = props.orgUsers.find((x) => x.id === uid);
	if (u) return `${u.name || u.username} (${u.username})`;
	const m = props.members.find((x) => x.user_info.id === uid);
	if (m) return `${m.user_info.name || m.user_info.username} (${m.user_info.username})`;
	return t('message.bubu.oncall.userFallback', { id: uid });
}

function resolveUserShortName(uid: number): string {
	const u = props.orgUsers.find((x) => x.id === uid);
	if (u) return u.name || u.username;
	const m = props.members.find((x) => x.user_info.id === uid);
	if (m) return m.user_info.name || m.user_info.username;
	return `#${uid}`;
}

function resolveUserDept(uid: number): string {
	return props.orgUsers.find((x) => x.id === uid)?.dept_name || '';
}

function addPickedUserToLayer() {
	if (!layerPickUserId.value) return;
	layerSlots.value.push({
		key: `slot_${slotKeySeq++}`,
		user_id: layerPickUserId.value,
		span: 1,
	});
	layerPickUserId.value = null;
}

function moveLayerSlot(idx: number, delta: -1 | 1) {
	const target = idx + delta;
	if (target < 0 || target >= layerSlots.value.length) return;
	const list = [...layerSlots.value];
	const [moved] = list.splice(idx, 1);
	list.splice(target, 0, moved);
	layerSlots.value = list;
}

function removeLayerSlot(idx: number) {
	layerSlots.value.splice(idx, 1);
}

const layerUnitName = computed(() =>
	layerForm.rotation_type === 'weekly'
		? t('message.bubu.oncall.unitWeek')
		: t('message.bubu.oncall.unitDay')
);

const layerTotalUnits = computed(() => {
	const interval = Math.max(1, Number(layerForm.rotation_interval) || 1);
	return layerSlots.value.reduce((acc, s) => acc + Math.max(1, Number(s.span) || 1) * interval, 0);
});

function importUsersIntoLayer() {
	if (!layerQuickSourceId.value) return;
	let matchedIds: number[] = [];
	if (layerQuickSourceType.value === 'dept') {
		const targetDeptId = layerQuickSourceId.value;
		const deptSubtree = new Set<number>([targetDeptId]);
		let expanded = true;
		while (expanded) {
			expanded = false;
			for (const d of props.orgDepts) {
				if (d.parent && deptSubtree.has(d.parent) && !deptSubtree.has(d.id)) {
					deptSubtree.add(d.id);
					expanded = true;
				}
			}
		}
		matchedIds = props.orgUsers.filter((u) => u.dept_id && deptSubtree.has(u.dept_id)).map((u) => u.id);
	} else if (layerQuickSourceType.value === 'role') {
		matchedIds = props.orgUsers.filter((u) => u.role_ids.includes(layerQuickSourceId.value!)).map((u) => u.id);
	} else {
		matchedIds = props.orgTeamsMap[layerQuickSourceId.value] || [];
	}
	if (matchedIds.length === 0) {
		ElMessage.info(t('message.bubu.oncall.msgNoImportableUsers'));
		return;
	}
	const existingIds = new Set(layerSlots.value.map((s) => s.user_id));
	let added = 0;
	for (const uid of matchedIds) {
		if (!existingIds.has(uid)) {
			layerSlots.value.push({ key: `slot_${slotKeySeq++}`, user_id: uid, span: 1 });
			existingIds.add(uid);
			added += 1;
		}
	}
	ElMessage.success(
		added > 0
			? t('message.bubu.oncall.msgUsersImported', { count: added })
			: t('message.bubu.oncall.msgAllUsersAlreadyInLayer')
	);
}

function openCreate() {
	editingLayerId.value = null;
	layerForm.name = '';
	layerForm.priority = 10;
	layerForm.rotation_type = 'daily';
	layerForm.rotation_interval = 1;
	layerForm.handoff_hour = 9;
	layerForm.start_time = new Date();
	const defaultIds = props.members.slice(0, 2).map((m) => m.user_info.id);
	layerForm.user_ids = defaultIds;
	layerSlots.value = compressUserIdsToSlots(defaultIds);
	layerPickUserId.value = null;
	visible.value = true;
}

function openEdit(row: any) {
	editingLayerId.value = row.id;
	layerForm.name = row.name;
	layerForm.priority = row.priority ?? 10;
	layerForm.rotation_type = row.rotation_type || 'weekly';
	layerForm.rotation_interval = row.rotation_interval || 1;
	layerForm.handoff_hour = row.handoff_hour ?? 9;
	layerForm.start_time = row.start_time ? new Date(row.start_time) : new Date();
	layerForm.user_ids = [...(row.user_ids || [])];
	layerSlots.value = compressUserIdsToSlots(layerForm.user_ids);
	layerPickUserId.value = null;
	visible.value = true;
}

async function submitLayer() {
	if (!props.selectedSchedule) return;
	const expandedIds = expandSlotsToUserIds(layerSlots.value);
	layerForm.user_ids = expandedIds;
	if (!layerForm.name.trim() || expandedIds.length === 0) {
		ElMessage.warning(t('message.bubu.oncall.msgLayerInvalid'));
		return;
	}
	const payload = {
		name: layerForm.name.trim(),
		priority: layerForm.priority,
		rotation_type: layerForm.rotation_type,
		rotation_interval: layerForm.rotation_interval,
		handoff_hour: layerForm.handoff_hour,
		start_time:
			layerForm.start_time instanceof Date
				? layerForm.start_time.toISOString()
				: String(layerForm.start_time),
		user_ids: expandedIds,
	};
	if (editingLayerId.value) {
		await oncallApi.updateLayer(props.selectedSchedule.id, editingLayerId.value, payload);
		ElMessage.success(t('message.bubu.oncall.msgLayerUpdated'));
	} else {
		await oncallApi.createLayer(props.selectedSchedule.id, payload);
		ElMessage.success(t('message.bubu.oncall.msgLayerCreated'));
	}
	visible.value = false;
	emit('saved');
}

function resetWorkspaceState() {
	visible.value = false;
	editingLayerId.value = null;
}

defineExpose({ openCreate, openEdit, resetWorkspaceState });
</script>

<template>
	<el-dialog
		v-model="visible"
		:title="editingLayerId ? t('message.bubu.oncall.dialogEditLayer') : t('message.bubu.oncall.dialogCreateLayer')"
		width="620px"
	>
		<el-form label-position="top">
			<el-row :gutter="12">
				<el-col :span="14">
					<el-form-item :label="t('message.bubu.oncall.fieldLayerName')" required>
						<el-input v-model="layerForm.name" :placeholder="t('message.bubu.oncall.placeholderLayerName')" />
					</el-form-item>
				</el-col>
				<el-col :span="10">
					<el-form-item :label="t('message.bubu.oncall.fieldRotationType')">
						<el-select v-model="layerForm.rotation_type" style="width: 100%">
							<el-option :label="t('message.bubu.oncall.rotationTypeWeekly')" value="weekly" />
							<el-option :label="t('message.bubu.oncall.rotationTypeDaily')" value="daily" />
						</el-select>
					</el-form-item>
				</el-col>
			</el-row>
			<el-row :gutter="12">
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.oncall.fieldRotationInterval')">
						<el-input-number v-model="layerForm.rotation_interval" :min="1" :max="30" style="width: 100%" />
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.oncall.fieldHandoffHour')">
						<el-input-number v-model="layerForm.handoff_hour" :min="0" :max="23" style="width: 100%" />
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.oncall.fieldStartTime')">
						<el-date-picker v-model="layerForm.start_time" type="datetime" style="width: 100%" />
					</el-form-item>
				</el-col>
			</el-row>
			<el-form-item :label="t('message.bubu.oncall.fieldQuickImport')">
				<div style="display: flex; gap: 8px; width: 100%">
					<el-select v-model="layerQuickSourceType" style="width: 130px" @change="layerQuickSourceId = null">
						<el-option :label="t('message.bubu.oncall.sourceDept')" value="dept" />
						<el-option :label="t('message.bubu.oncall.sourceRole')" value="role" />
						<el-option :label="t('message.bubu.oncall.sourceTeam')" value="team" />
					</el-select>
					<el-select
						v-model="layerQuickSourceId"
						filterable
						clearable
						style="flex: 1"
						:placeholder="t('message.bubu.oncall.placeholderQuickSource')"
					>
						<template v-if="layerQuickSourceType === 'dept'">
							<el-option
								v-for="d in orgDepts"
								:key="d.id"
								:label="`${d.full_name} (${t('message.bubu.oncall.optionMemberCount', { count: d.user_count })})`"
								:value="d.id"
							/>
						</template>
						<template v-else-if="layerQuickSourceType === 'role'">
							<el-option
								v-for="r in orgRoles"
								:key="r.id"
								:label="`${r.name} [${r.key}] (${t('message.bubu.oncall.optionMemberCount', { count: r.user_count })})`"
								:value="r.id"
							/>
						</template>
						<template v-else>
							<el-option
								v-for="tm in teams"
								:key="tm.id"
								:label="`${tm.name} (${t('message.bubu.oncall.optionMemberCount', { count: tm.effective_member_count ?? tm.member_count })})`"
								:value="tm.id"
							/>
						</template>
					</el-select>
					<el-button @click="importUsersIntoLayer">{{ t('message.bubu.oncall.btnQuickImport') }}</el-button>
				</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.oncall.fieldRotationMembers')" required>
				<div class="rot-editor">
					<div class="rot-add-bar">
						<el-select
							v-model="layerPickUserId"
							filterable
							clearable
							style="flex: 1"
							:placeholder="t('message.bubu.oncall.placeholderPickMember')"
							@change="addPickedUserToLayer"
						>
							<el-option
								v-for="u in orgUsers"
								:key="u.id"
								:label="`${u.name || u.username} (${u.username})${u.dept_name ? ' · ' + u.dept_name : ''}`"
								:value="u.id"
							/>
						</el-select>
						<el-button type="primary" plain :disabled="!layerPickUserId" @click="addPickedUserToLayer">
							{{ t('message.bubu.oncall.btnAddToSequence') }}
						</el-button>
					</div>

					<div v-if="layerSlots.length === 0" class="rot-empty">
						{{ t('message.bubu.oncall.emptyRotationSlots') }}
					</div>
					<VueDraggable
						v-else
						v-model="layerSlots"
						handle=".slot-drag-handle"
						:animation="180"
						ghost-class="slot-ghost"
						class="rot-slot-list"
					>
						<div v-for="(slot, idx) in layerSlots" :key="slot.key" class="rot-slot-item">
							<span class="slot-drag-handle" :title="t('message.bubu.oncall.dragToReorder')">⋮⋮</span>
							<span class="slot-order">#{{ idx + 1 }}</span>
							<span class="mini-pill slot-user" :style="userPillStyle(slot.user_id)">
								<i class="pill-dot" />
								{{ resolveUserLabel(slot.user_id) }}
							</span>
							<span v-if="resolveUserDept(slot.user_id)" class="slot-dept">{{ resolveUserDept(slot.user_id) }}</span>
							<div class="slot-span-box">
								<span class="muted">{{ t('message.bubu.oncall.consecutiveLabel') }}</span>
								<el-input-number
									v-model="slot.span"
									:min="1"
									:max="30"
									size="small"
									controls-position="right"
									style="width: 74px"
								/>
								<span class="muted">
									{{
										layerForm.rotation_interval > 1
											? t('message.bubu.oncall.spanRoundsDetail', {
													total: slot.span * layerForm.rotation_interval,
													unit: layerUnitName,
												})
											: layerUnitName
									}}
								</span>
							</div>
							<div class="slot-ops">
								<el-button link size="small" :disabled="idx === 0" :title="t('message.bubu.oncall.moveUp')" @click="moveLayerSlot(idx, -1)">↑</el-button>
								<el-button link size="small" :disabled="idx === layerSlots.length - 1" :title="t('message.bubu.oncall.moveDown')" @click="moveLayerSlot(idx, 1)">↓</el-button>
								<el-button link type="danger" size="small" @click="removeLayerSlot(idx)">{{ t('message.bubu.domain.actions.remove') }}</el-button>
							</div>
						</div>
					</VueDraggable>

					<div v-if="layerSlots.length > 0" class="rot-cycle-preview">
						<span class="rot-cycle-badge">
							{{ t('message.bubu.oncall.cycleTotalBadge', { total: layerTotalUnits, unit: layerUnitName }) }}
						</span>
						<span class="rot-cycle-chain">
							{{
								t('message.bubu.oncall.cycleChainRepeat', {
									chain: layerSlots
										.map((s) => `${resolveUserShortName(s.user_id)} (${s.span * Math.max(1, layerForm.rotation_interval)}${layerUnitName})`)
										.join(' → '),
								})
							}}
						</span>
					</div>
				</div>
				<div class="field-help">{{ t('message.bubu.oncall.helpRotationMembers') }}</div>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="visible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" @click="submitLayer">{{ t('message.bubu.oncall.btnSaveLayer') }}</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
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
.muted {
	font-size: 12px;
	color: #71717a;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
.rot-editor {
	width: 100%;
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.rot-add-bar {
	display: flex;
	gap: 8px;
	width: 100%;
}
.rot-empty {
	padding: 16px 12px;
	border: 1px dashed var(--ah-border-strong, #d1d5db);
	border-radius: 8px;
	text-align: center;
	font-size: 12px;
	color: #9ca3af;
	background: var(--ah-surface-subtle, #fafafa);
}
.rot-slot-list {
	display: flex;
	flex-direction: column;
	gap: 6px;
	max-height: 260px;
	overflow-y: auto;
	padding: 2px;
}
.rot-slot-item {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 7px 10px;
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
	background: var(--ah-surface, #ffffff);
	transition: border-color 0.15s, box-shadow 0.15s;
}
.rot-slot-item:hover {
	border-color: var(--ah-tint-info-border, #93c5fd);
	box-shadow: 0 1px 4px rgba(37, 99, 235, 0.08);
}
.slot-ghost {
	opacity: 0.5;
	background: var(--ah-tint-info-bg, #eff6ff);
	border-color: #2563eb;
}
.slot-drag-handle {
	cursor: grab;
	color: #9ca3af;
	font-weight: 700;
	font-size: 14px;
	padding: 0 2px;
	user-select: none;
}
.slot-drag-handle:active {
	cursor: grabbing;
}
.slot-order {
	font-size: 11px;
	font-weight: 700;
	color: var(--ah-ink-muted, #6b7280);
	min-width: 24px;
	font-family: ui-monospace, monospace;
}
.slot-user {
	max-width: 190px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.slot-dept {
	font-size: 11px;
	color: #9ca3af;
	max-width: 80px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.slot-span-box {
	margin-left: auto;
	display: flex;
	align-items: center;
	gap: 4px;
	flex-shrink: 0;
}
.slot-ops {
	display: flex;
	align-items: center;
	gap: 2px;
	flex-shrink: 0;
}
.rot-cycle-preview {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	padding: 7px 10px;
	border-radius: 6px;
	background: var(--ah-tint-info-bg, #f0f9ff);
	border: 1px solid var(--ah-tint-info-border, #bae6fd);
	font-size: 12px;
	color: var(--ah-tint-info-fg, #0369a1);
}
.rot-cycle-badge {
	font-weight: 700;
	background: #0284c7;
	color: #ffffff;
	padding: 1px 7px;
	border-radius: 4px;
	font-size: 11px;
}
.rot-cycle-chain {
	line-height: 1.4;
}
</style>
