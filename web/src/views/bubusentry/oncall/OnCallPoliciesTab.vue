<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	oncallApi,
	type EscalationPolicyItem,
	type EscalationSimulationResult,
	type EscalationStepItem,
	type NotificationChannelItem,
	type OnCallScheduleItem,
	type ServiceCalendarItem,
} from '/@/api/bubusentry/oncall';
import type { OrgDeptItem, OrgRoleItem, OrgUserItem, TeamItem } from '/@/api/bubusentry/workspace';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { severityLabel } from '/@/utils/bubuDomainI18n';

const props = defineProps<{
	policies: EscalationPolicyItem[];
	total: number;
	page: number;
	pageSize: number;
	search: string;
	schedules: OnCallScheduleItem[];
	channels: NotificationChannelItem[];
	teams: TeamItem[];
	orgDepts: OrgDeptItem[];
	orgRoles: OrgRoleItem[];
	orgUsers: OrgUserItem[];
	canConfigure: boolean;
	getWorkspaceScopeGen?: () => number;
}>();

const emit = defineEmits<{
	(e: 'update:page', val: number): void;
	(e: 'update:pageSize', val: number): void;
	(e: 'update:search', val: string): void;
	(e: 'fetch', resetPage?: boolean): void;
	(e: 'refresh-all'): void;
}>();

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();

const policyDialogVisible = ref(false);
const editingPolicyId = ref<number | null>(null);
const policySubmitting = ref(false);
const policyForm = reactive({
	name: '',
	description: '',
	team: null as number | null,
	repeat_times: 0,
	repeat_interval_minutes: 15,
	steps: [] as EscalationStepItem[],
});

const simDrawerVisible = ref(false);
const simLoading = ref(false);
const simPolicy = ref<EscalationPolicyItem | null>(null);
const simCalendars = ref<ServiceCalendarItem[]>([]);
const simForm = reactive({
	at_time: new Date().toISOString().slice(0, 19),
	severity: 'P1',
	calendar_id: null as number | null,
	calendar_match_mode: 'always' as 'always' | 'in_hours' | 'off_hours',
});
const simResult = ref<EscalationSimulationResult | null>(null);
let simSeq = 0;
let localScopeGen = 0;
let policySessionSeq = 0;
let activePolicySessionId = 0;
let policySessionWsId: number | null = null;
let policySessionScopeGen = -1;

function currentScopeGen(): number {
	return props.getWorkspaceScopeGen ? props.getWorkspaceScopeGen() : localScopeGen;
}

function isScopeCurrent(wsId: number | null, scopeGen: number): boolean {
	return Boolean(wsId) && wsId === workspaceStore.activeWorkspaceId && scopeGen === currentScopeGen();
}

function isPolicySessionCurrent(wsId: number | null, scopeGen: number, sessionId: number): boolean {
	return sessionId > 0 && sessionId === activePolicySessionId && isScopeCurrent(wsId, scopeGen);
}

function invalidatePolicySession() {
	policySessionSeq += 1;
	activePolicySessionId = 0;
	policySessionWsId = null;
	policySessionScopeGen = -1;
	policySubmitting.value = false;
}

function resetWorkspaceState() {
	localScopeGen += 1;
	simSeq += 1;
	invalidatePolicySession();
	policyDialogVisible.value = false;
	editingPolicyId.value = null;
	simDrawerVisible.value = false;
	simLoading.value = false;
	simPolicy.value = null;
	simCalendars.value = [];
	simResult.value = null;
}

watch(
	policyDialogVisible,
	(visible) => {
		if (!visible) invalidatePolicySession();
	},
	{ flush: 'sync' }
);

const canConfigure = computed(() => props.canConfigure);

async function openPolicySimulator(row: EscalationPolicyItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	const scopeGen = currentScopeGen();
	const seq = ++simSeq;
	simPolicy.value = row;
	simForm.at_time = new Date().toISOString().slice(0, 19);
	simForm.severity = 'P1';
	simForm.calendar_id = null;
	simForm.calendar_match_mode = 'always';
	simResult.value = null;
	simDrawerVisible.value = true;
	try {
		const calRes = await oncallApi.listCalendars({ page_size: 100 });
		if (seq !== simSeq || !isScopeCurrent(wsId, scopeGen)) return;
		simCalendars.value = calRes.results || [];
	} catch {
		if (seq !== simSeq || !isScopeCurrent(wsId, scopeGen)) return;
		simCalendars.value = [];
	}
	if (seq !== simSeq || !isScopeCurrent(wsId, scopeGen)) return;
	await runPolicySimulation();
}

async function runPolicySimulation() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId || !simPolicy.value) return;
	const scopeGen = currentScopeGen();
	const seq = ++simSeq;
	const policyId = simPolicy.value.id;
	simLoading.value = true;
	try {
		const res = await oncallApi.simulatePolicy(policyId, {
			at_time: simForm.at_time || undefined,
			severity: simForm.severity,
			calendar_id: simForm.calendar_id,
			calendar_match_mode: simForm.calendar_id ? simForm.calendar_match_mode : 'always',
		});
		if (seq !== simSeq || simPolicy.value?.id !== policyId || !isScopeCurrent(wsId, scopeGen)) return;
		simResult.value = res;
	} finally {
		if (seq === simSeq && isScopeCurrent(wsId, scopeGen)) simLoading.value = false;
	}
}

function openCreatePolicy() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	activePolicySessionId = ++policySessionSeq;
	policySessionWsId = wsId;
	policySessionScopeGen = currentScopeGen();
	policySubmitting.value = false;
	editingPolicyId.value = null;
	policyForm.name = '';
	policyForm.description = '';
	policyForm.team = props.teams[0]?.id ?? null;
	policyForm.repeat_times = 0;
	policyForm.repeat_interval_minutes = 15;
	policyForm.steps = [
		{
			step_order: 1,
			delay_minutes: 0,
			target_type: 'schedule',
			schedule: props.schedules[0]?.id ?? null,
			target_team: null,
			target_dept_ids: [],
			target_role_ids: [],
			target_user_ids: [],
			notify_channel_ids: props.channels.slice(0, 1).map((c) => c.id),
		},
	];
	policyDialogVisible.value = true;
}

function openEditPolicy(p: EscalationPolicyItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	activePolicySessionId = ++policySessionSeq;
	policySessionWsId = wsId;
	policySessionScopeGen = currentScopeGen();
	policySubmitting.value = false;
	editingPolicyId.value = p.id;
	policyForm.name = p.name;
	policyForm.description = p.description || '';
	policyForm.team = p.team;
	policyForm.repeat_times = p.repeat_times || 0;
	policyForm.repeat_interval_minutes = p.repeat_interval_minutes ?? 15;
	policyForm.steps = (p.steps || []).map((st, idx) => ({
		step_order: st.step_order || idx + 1,
		delay_minutes: st.delay_minutes ?? 0,
		target_type: st.target_type,
		schedule: st.schedule ?? null,
		target_team: st.target_team ?? null,
		target_dept_ids: [...(st.target_dept_ids || [])],
		target_role_ids: [...(st.target_role_ids || [])],
		target_user_ids: [...(st.target_user_ids || [])],
		notify_channel_ids: [...(st.notify_channel_ids || [])],
	}));
	if (policyForm.steps.length === 0) addStep();
	policyDialogVisible.value = true;
}

function addStep() {
	const nextOrder = policyForm.steps.length + 1;
	policyForm.steps.push({
		step_order: nextOrder,
		delay_minutes: nextOrder === 2 ? 10 : 20,
		target_type: 'role',
		schedule: null,
		target_team: null,
		target_dept_ids: [],
		target_role_ids: [],
		target_user_ids: [],
		notify_channel_ids: props.channels.slice(0, 1).map((c) => c.id),
	});
}

function removeStep(idx: number) {
	policyForm.steps.splice(idx, 1);
	policyForm.steps.forEach((s, i) => {
		s.step_order = i + 1;
	});
}

function formatStepTarget(st: EscalationStepItem): string {
	const sep = t('message.bubu.oncall.listSeparator');
	if (st.target_type === 'schedule') {
		return t('message.bubu.oncall.stepTargetSchedule', { value: st.schedule_name || st.schedule || '-' });
	}
	if (st.target_type === 'team') {
		return t('message.bubu.oncall.stepTargetTeam', { value: st.target_team_name || st.target_team || '-' });
	}
	if (st.target_type === 'dept') {
		const names = (st.target_depts_info || []).map((d) => d.name).join(sep);
		return names
			? t('message.bubu.oncall.stepTargetDept', { value: names })
			: t('message.bubu.oncall.stepTargetDeptCount', { count: st.target_dept_ids?.length || 0 });
	}
	if (st.target_type === 'role') {
		const names = (st.target_roles_info || []).map((r) => r.name).join(sep);
		return names
			? t('message.bubu.oncall.stepTargetRole', { value: names })
			: t('message.bubu.oncall.stepTargetRoleCount', { count: st.target_role_ids?.length || 0 });
	}
	return t('message.bubu.oncall.stepTargetUsersCount', { count: st.target_user_ids?.length || 0 });
}

async function submitPolicy() {
	const wsId = policySessionWsId;
	const scopeGen = policySessionScopeGen;
	const sessionId = activePolicySessionId;
	if (!policyDialogVisible.value || !isPolicySessionCurrent(wsId, scopeGen, sessionId)) return;
	if (!policyForm.name.trim() || policyForm.steps.length === 0) {
		ElMessage.warning(t('message.bubu.oncall.msgPolicyInvalid'));
		return;
	}
	const editId = editingPolicyId.value;
	policySubmitting.value = true;
	try {
		const payload = {
			name: policyForm.name.trim(),
			description: policyForm.description.trim(),
			team: policyForm.team,
			repeat_times: policyForm.repeat_times,
			repeat_interval_minutes: policyForm.repeat_interval_minutes,
			steps: policyForm.steps,
		};
		if (!isPolicySessionCurrent(wsId, scopeGen, sessionId)) return;
		if (editId) {
			await oncallApi.updatePolicy(editId, payload);
		} else {
			await oncallApi.createPolicy(payload);
		}
		if (!isPolicySessionCurrent(wsId, scopeGen, sessionId)) {
			if (isScopeCurrent(wsId, scopeGen)) emit('refresh-all');
			return;
		}
		ElMessage.success(
			editId ? t('message.bubu.oncall.msgPolicyUpdated') : t('message.bubu.oncall.msgPolicyCreated')
		);
		policyDialogVisible.value = false;
		emit('refresh-all');
	} finally {
		if (isPolicySessionCurrent(wsId, scopeGen, sessionId)) {
			policySubmitting.value = false;
		}
	}
}

async function deletePolicy(p: EscalationPolicyItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	const scopeGen = currentScopeGen();
	if (!wsId) return;
	await ElMessageBox.confirm(
		t('message.bubu.oncall.confirmDeletePolicy', { name: p.name }),
		t('message.bubu.oncall.confirmDeletePolicyTitle'),
		{ type: 'warning' }
	);
	if (!isScopeCurrent(wsId, scopeGen)) return;
	await oncallApi.removePolicy(p.id);
	if (!isScopeCurrent(wsId, scopeGen)) return;
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	emit('refresh-all');
}

defineExpose({ openCreatePolicy, resetWorkspaceState });
</script>

<template>
	<div>
		<el-card shadow="never" class="table-card">
			<div style="display: flex; justify-content: flex-end; margin-bottom: 10px">
				<TableSearchInput
					:model-value="search"
					:placeholder="t('message.bubu.oncall.searchPoliciesPlaceholder')"
					@update:model-value="(v) => emit('update:search', v)"
					@search="emit('fetch', true)"
				/>
			</div>
			<el-table
				:data="policies"
				stripe
				:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
				@row-dblclick="(row: EscalationPolicyItem) => canConfigure && openEditPolicy(row)"
			>
				<el-table-column prop="name" :label="t('message.bubu.oncall.colPolicyName')" width="200" />
				<el-table-column prop="team_name" :label="t('message.bubu.oncall.colOwnerTeam')" width="140" />
				<el-table-column :label="t('message.bubu.oncall.colRepeatStrategy')" width="165">
					<template #default="{ row }">
						<el-tag v-if="row.repeat_times > 0" size="small" type="warning" effect="plain">
							{{
								t('message.bubu.oncall.repeatRoundsBadge', {
									times: row.repeat_times,
									minutes: row.repeat_interval_minutes ?? 15,
								})
							}}
						</el-tag>
						<el-tag v-else size="small" type="info" effect="plain">{{ t('message.bubu.oncall.repeatNoneBadge') }}</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.oncall.colEscalationSteps')">
					<template #default="{ row }">
						<div class="steps-flow">
							<div v-for="st in row.steps" :key="st.step_order" class="step-chip">
								<span class="step-lvl">L{{ st.step_order }}</span>
								<span class="step-delay">+{{ t('message.bubu.domain.time.minutes', { n: st.delay_minutes }) }}</span>
								<span class="step-target">{{ formatStepTarget(st) }}</span>
							</div>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.oncall.colActions')" width="180">
					<template #default="{ row }">
						<el-button link type="success" @click.stop="openPolicySimulator(row)">{{ t('message.bubu.oncall.btnSimulate') }}</el-button>
						<template v-if="canConfigure">
							<el-button link type="primary" @click.stop="openEditPolicy(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
							<el-button link type="danger" @click.stop="deletePolicy(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
						</template>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				:page="page"
				:page-size="pageSize"
				:total="total"
				@update:page="(v) => emit('update:page', v)"
				@update:page-size="(v) => emit('update:pageSize', v)"
				@change="emit('fetch', false)"
			/>
		</el-card>

		<el-dialog
			v-model="policyDialogVisible"
			:title="editingPolicyId ? t('message.bubu.oncall.dialogEditPolicy') : t('message.bubu.oncall.dialogCreatePolicy')"
			width="720px"
		>
			<el-form label-position="top">
				<el-row :gutter="12">
					<el-col :span="14">
						<el-form-item :label="t('message.bubu.oncall.colPolicyName')" required>
							<el-input v-model="policyForm.name" :placeholder="t('message.bubu.oncall.placeholderPolicyName')" />
						</el-form-item>
					</el-col>
					<el-col :span="10">
						<el-form-item :label="t('message.bubu.oncall.colOwnerTeam')">
							<el-select
								v-model="policyForm.team"
								clearable
								:placeholder="t('message.bubu.oncall.placeholderSelectTeam')"
								style="width: 100%"
							>
								<el-option v-for="tm in teams" :key="tm.id" :label="tm.name" :value="tm.id" />
							</el-select>
						</el-form-item>
					</el-col>
				</el-row>

				<el-row :gutter="12" align="bottom">
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.oncall.fieldRepeatTimes')">
							<el-input-number v-model="policyForm.repeat_times" :min="0" :max="10" style="width: 100%" />
						</el-form-item>
					</el-col>
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.oncall.fieldRepeatInterval')">
							<el-input-number
								v-model="policyForm.repeat_interval_minutes"
								:min="1"
								:max="1440"
								:disabled="policyForm.repeat_times <= 0"
								style="width: 100%"
							/>
						</el-form-item>
					</el-col>
				</el-row>
				<div class="field-help" style="margin: -10px 0 12px">
					{{ t('message.bubu.oncall.helpRepeatPolicy') }}
				</div>

				<div class="sub-title" style="margin-bottom: 8px">{{ t('message.bubu.oncall.stepsSectionTitle') }}</div>
				<div v-for="(st, idx) in policyForm.steps" :key="idx" class="step-editor">
					<div class="step-ed-head">
						<b>{{ t('message.bubu.oncall.stepLevelTitle', { level: st.step_order }) }}</b>
						<el-button v-if="policyForm.steps.length > 1" link type="danger" @click="removeStep(idx)">
							{{ t('message.bubu.domain.actions.delete') }}
						</el-button>
					</div>
					<el-row :gutter="10">
						<el-col :span="6">
							<el-form-item :label="t('message.bubu.oncall.fieldStepDelay')">
								<el-input-number v-model="st.delay_minutes" :min="0" :max="1440" style="width: 100%" />
							</el-form-item>
						</el-col>
						<el-col :span="6">
							<el-form-item :label="t('message.bubu.oncall.fieldTargetType')">
								<el-select v-model="st.target_type" style="width: 100%">
									<el-option :label="t('message.bubu.oncall.targetTypeSchedule')" value="schedule" />
									<el-option :label="t('message.bubu.oncall.targetTypeTeam')" value="team" />
									<el-option :label="t('message.bubu.oncall.targetTypeDept')" value="dept" />
									<el-option :label="t('message.bubu.oncall.targetTypeRole')" value="role" />
									<el-option :label="t('message.bubu.oncall.targetTypeUsers')" value="users" />
								</el-select>
							</el-form-item>
						</el-col>
						<el-col :span="12">
							<el-form-item v-if="st.target_type === 'schedule'" :label="t('message.bubu.oncall.fieldSelectSchedule')">
								<el-select v-model="st.schedule" style="width: 100%">
									<el-option v-for="s in schedules" :key="s.id" :label="s.name" :value="s.id" />
								</el-select>
							</el-form-item>
							<el-form-item v-else-if="st.target_type === 'team'" :label="t('message.bubu.oncall.fieldSelectTeam')">
								<el-select v-model="st.target_team" style="width: 100%">
									<el-option
										v-for="tm in teams"
										:key="tm.id"
										:label="`${tm.name} (${t('message.bubu.oncall.optionMemberCount', { count: tm.effective_member_count ?? tm.member_count })})`"
										:value="tm.id"
									/>
								</el-select>
							</el-form-item>
							<el-form-item v-else-if="st.target_type === 'dept'" :label="t('message.bubu.oncall.fieldSelectDept')">
								<el-select v-model="st.target_dept_ids" multiple filterable style="width: 100%">
									<el-option
										v-for="d in orgDepts"
										:key="d.id"
										:label="`${d.full_name} (${t('message.bubu.oncall.optionMemberCount', { count: d.user_count })})`"
										:value="d.id"
									/>
								</el-select>
							</el-form-item>
							<el-form-item v-else-if="st.target_type === 'role'" :label="t('message.bubu.oncall.fieldSelectRole')">
								<el-select v-model="st.target_role_ids" multiple filterable style="width: 100%">
									<el-option
										v-for="r in orgRoles"
										:key="r.id"
										:label="`${r.name} [${r.key}] (${t('message.bubu.oncall.optionMemberCount', { count: r.user_count })})`"
										:value="r.id"
									/>
								</el-select>
							</el-form-item>
							<el-form-item v-else :label="t('message.bubu.oncall.fieldSelectUsers')">
								<el-select v-model="st.target_user_ids" multiple filterable style="width: 100%">
									<el-option
										v-for="u in orgUsers"
										:key="u.id"
										:label="`${u.name || u.username} (${u.username})${u.dept_name ? ' · ' + u.dept_name : ''}`"
										:value="u.id"
									/>
								</el-select>
							</el-form-item>
						</el-col>
					</el-row>
					<el-form-item :label="t('message.bubu.oncall.fieldStepChannels')">
						<el-select
							v-model="st.notify_channel_ids"
							multiple
							:placeholder="t('message.bubu.oncall.placeholderSelectChannels')"
							style="width: 100%"
						>
							<el-option
								v-for="c in channels"
								:key="c.id"
								:label="`${c.name} (${c.channel_type})`"
								:value="c.id"
							/>
						</el-select>
					</el-form-item>
				</div>
				<el-button size="small" @click="addStep">{{ t('message.bubu.oncall.btnAddStep') }}</el-button>
			</el-form>
			<template #footer>
				<el-button @click="policyDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitPolicy">{{ t('message.bubu.oncall.btnSavePolicy') }}</el-button>
			</template>
		</el-dialog>

		<el-drawer
			v-model="simDrawerVisible"
			:title="t('message.bubu.oncall.simDrawerTitle', { name: simPolicy?.name || '' })"
			size="62%"
			destroy-on-close
		>
			<div v-loading="simLoading" style="display: flex; flex-direction: column; gap: 12px">
				<el-form :inline="true" size="small">
					<el-form-item :label="t('message.bubu.oncall.simFieldTime')">
						<el-date-picker
							v-model="simForm.at_time"
							type="datetime"
							value-format="YYYY-MM-DDTHH:mm:ss"
							:placeholder="t('message.bubu.oncall.simPlaceholderTime')"
							style="width: 200px"
						/>
					</el-form-item>
					<el-form-item :label="t('message.bubu.oncall.simFieldSeverity')">
						<el-select v-model="simForm.severity" style="width: 130px">
							<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="severityLabel(s)" :value="s" />
						</el-select>
					</el-form-item>
					<el-form-item :label="t('message.bubu.oncall.simFieldCalendar')">
						<el-select
							v-model="simForm.calendar_id"
							clearable
							:placeholder="t('message.bubu.oncall.simPlaceholderCalendar')"
							style="width: 160px"
						>
							<el-option v-for="c in simCalendars" :key="c.id" :label="c.name" :value="c.id" />
						</el-select>
					</el-form-item>
					<el-form-item v-if="simForm.calendar_id" :label="t('message.bubu.oncall.simFieldMatchMode')">
						<el-select v-model="simForm.calendar_match_mode" style="width: 160px">
							<el-option :label="t('message.bubu.oncall.simModeAlways')" value="always" />
							<el-option :label="t('message.bubu.oncall.simModeInHours')" value="in_hours" />
							<el-option :label="t('message.bubu.oncall.simModeOffHours')" value="off_hours" />
						</el-select>
					</el-form-item>
					<el-form-item>
						<el-button type="primary" @click="runPolicySimulation">{{ t('message.bubu.oncall.btnRunSimulation') }}</el-button>
					</el-form-item>
				</el-form>

				<template v-if="simResult">
					<el-alert
						v-for="(w, wi) in simResult.warnings"
						:key="wi"
						type="warning"
						:closable="false"
						show-icon
						:title="w"
					/>
					<div style="display: flex; gap: 8px; flex-wrap: wrap">
						<el-tag size="small" type="info" effect="plain">
							{{ t('message.bubu.oncall.simTotalSteps', { count: simResult.total_steps }) }}
						</el-tag>
						<el-tag size="small" :type="simResult.reachable_steps > 0 ? 'success' : 'warning'" effect="light">
							{{ t('message.bubu.oncall.simReachableSteps', { count: simResult.reachable_steps }) }}
						</el-tag>
						<el-tag size="small" type="primary" effect="plain">
							{{ t('message.bubu.oncall.simUniqueRecipients', { count: simResult.total_unique_recipients }) }}
						</el-tag>
						<el-tag v-if="simResult.calendar_check" size="small" :type="simResult.calendar_check.matched ? 'success' : 'warning'" effect="plain">
							{{
								t('message.bubu.oncall.simCalendarCheck', {
									name: simResult.calendar_check.calendar_name,
									status: simResult.calendar_check.matched
										? t('message.bubu.oncall.simMatched')
										: t('message.bubu.oncall.simNotMatched'),
									reason: simResult.calendar_check.reason,
								})
							}}
						</el-tag>
					</div>

					<div v-for="st in simResult.steps" :key="st.step_order" class="sim-step-card">
						<div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px">
							<div style="font-weight: 600; font-size: 13.5px; color: var(--ah-ink-strong, #0f172a)">
								L{{ st.step_order }} · {{ st.target_label }}
								<span style="font-weight: 400; font-size: 12px; color: var(--ah-ink-muted, #64748b); margin-left: 6px">
									(+{{ t('message.bubu.domain.time.minutes', { n: st.offset_minutes }) }} · {{ st.simulated_at }})
								</span>
							</div>
							<el-tag size="small" :type="st.will_notify_any ? 'success' : 'warning'" effect="light">
								{{ st.will_notify_any ? t('message.bubu.oncall.simStepReachable') : t('message.bubu.oncall.simStepSkipped') }}
							</el-tag>
						</div>
						<div style="font-size: 12.5px; color: var(--ah-ink, #334155); margin-bottom: 6px">
							{{ st.step_summary }}
						</div>
						<div style="font-size: 12px; color: var(--ah-ink-muted, #475569); margin-bottom: 6px">
							{{ t('message.bubu.oncall.simCandidatesLabel', { source: st.source_detail }) }}
							<span v-if="st.resolved_users.length > 0">
								{{ st.resolved_users.map((u) => u.name || u.username).join(t('message.bubu.oncall.listSeparator')) }}
							</span>
							<span v-else>{{ t('message.bubu.oncall.simNoSpecificUsers') }}</span>
						</div>
						<div v-if="st.channel_deliveries.length > 0" style="display: flex; flex-direction: column; gap: 4px">
							<div
								v-for="ch in st.channel_deliveries"
								:key="ch.channel_id"
								style="font-size: 12px; display: flex; align-items: center; gap: 6px; flex-wrap: wrap"
							>
								<el-tag size="small" :type="ch.will_deliver ? 'success' : 'warning'" effect="plain">
									{{ ch.will_deliver ? t('message.bubu.oncall.simDeliverSend') : t('message.bubu.oncall.simDeliverSkip') }}
								</el-tag>
								<b>{{ ch.channel_name }}</b>
								<span style="color: #64748b">({{ ch.channel_type }})</span>
								<span v-if="ch.delivered_users.length > 0" style="color: #059669">
									→ {{ ch.delivered_users.map((u) => u.name || u.username).join(t('message.bubu.oncall.listSeparator')) }}
								</span>
								<span v-if="ch.skip_reason" style="color: #d97706">
									{{ t('message.bubu.oncall.simSkipReason', { reason: ch.skip_reason }) }}
								</span>
							</div>
						</div>
					</div>
				</template>
			</div>
		</el-drawer>
	</div>
</template>

<style scoped lang="scss">
.sub-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink, #3f3f46);
	margin-bottom: 8px;
}
.sim-step-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
	padding: 12px;
	background: var(--ah-surface-subtle, #fafcff);
}
.steps-flow {
	display: flex;
	flex-wrap: wrap;
	gap: 8px;
}
.step-chip {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	background: var(--ah-surface-subtle, #fafafa);
	border: 1px solid var(--ah-border, #e4e4e7);
	border-radius: 7px;
	padding: 3px 9px;
	font-size: 12px;
}
.step-lvl {
	font-weight: 700;
	color: var(--ah-ink-strong, #18181b);
}
.step-delay {
	color: #d97706;
	font-family: ui-monospace, monospace;
}
.step-editor {
	border: 1px solid #e6e8ec;
	border-radius: 10px;
	padding: 12px 14px 2px;
	margin-bottom: 10px;
	background: var(--ah-surface-subtle, #fafafa);
}
.step-ed-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	margin-bottom: 8px;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
