<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	actionItemApi,
	postmortemApi,
	type ActionItemPriority,
	type ActionItemStatus,
	type PostmortemActionItem,
	type PostmortemItem,
} from '/@/api/bubusentry/insights';
import type { OrgDeptItem } from '/@/api/bubusentry/workspace';
import MarkdownEditor from '/@/components/bubusentry/MarkdownEditor.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import {
	decodeAssigneeTarget,
	encodeAssigneeTarget,
	type OrgTeamBrief,
	type SelectableUser,
} from './postmortemUtils';

const props = defineProps<{
	canHandle: boolean;
	postmortems: PostmortemItem[];
	editingPmId: number | null;
	selectableUsers: SelectableUser[];
	orgTeams: OrgTeamBrief[];
	orgDepts: OrgDeptItem[];
	actionCategories: string[];
	getWorkspaceId?: () => number | null;
	getWorkspaceScopeGen?: () => number;
}>();

const emit = defineEmits<{
	(e: 'mutated'): void;
}>();

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();

// Action Item Create / Edit Dialog
const actionDialogVisible = ref(false);
const editingActionId = ref<number | null>(null);
const actionSaving = ref(false);
const actionForm = reactive({
	postmortem: null as number | null,
	title: '',
	description: '',
	category: '',
	priority: 'P1' as ActionItemPriority,
	status: 'open' as ActionItemStatus,
	assignee_target: '' as string,
	escalation_chain: [] as number[],
	due_date: '' as string | null,
	external_url: '',
});

// AI / Heuristic Suggested Actions Modal
const suggestDialogVisible = ref(false);
const suggestLoading = ref(false);
const suggestCreating = ref(false);
const suggestTargetPm = ref<PostmortemItem | null>(null);
const suggestMeta = reactive({ source: '' as '' | 'ai' | 'heuristic', provider_name: '', model: '', warning: '' });
const suggestRows = ref<
	Array<{
		selected: boolean;
		title: string;
		description: string;
		category: string;
		priority: ActionItemPriority;
		assignee_target: string;
		escalation_chain: number[];
		due_date: string;
	}>
>([]);

// Manual Remind Now Dialog
const remindDialogVisible = ref(false);
const remindSending = ref(false);
const remindingItem = ref<PostmortemActionItem | null>(null);
const remindForm = reactive({
	escalation_level: 1,
	note: '',
});

let actionSessionSeq = 0;
let suggestSessionSeq = 0;
let remindSessionSeq = 0;

function currentWsId(): number | null {
	return props.getWorkspaceId ? props.getWorkspaceId() : null;
}

function currentScopeGen(): number {
	return props.getWorkspaceScopeGen ? props.getWorkspaceScopeGen() : 0;
}

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId === currentWsId() && reqScopeGen === currentScopeGen();
}

watch(
	actionDialogVisible,
	(val) => {
		if (!val) {
			actionSessionSeq += 1;
			actionSaving.value = false;
			editingActionId.value = null;
		}
	},
	{ flush: 'sync' }
);

watch(
	suggestDialogVisible,
	(val) => {
		if (!val) {
			suggestSessionSeq += 1;
			suggestLoading.value = false;
			suggestCreating.value = false;
			suggestTargetPm.value = null;
			suggestRows.value = [];
		}
	},
	{ flush: 'sync' }
);

watch(
	remindDialogVisible,
	(val) => {
		if (!val) {
			remindSessionSeq += 1;
			remindSending.value = false;
			remindingItem.value = null;
		}
	},
	{ flush: 'sync' }
);

function openCreateAction(postmortemId?: number) {
	if (props.getWorkspaceId && !currentWsId()) return;
	actionSessionSeq += 1;
	actionSaving.value = false;
	editingActionId.value = null;
	actionForm.postmortem = postmortemId ?? props.editingPmId ?? props.postmortems[0]?.id ?? null;
	actionForm.title = '';
	actionForm.description = '';
	actionForm.category = '';
	actionForm.priority = 'P1';
	actionForm.status = 'open';
	actionForm.assignee_target = workspaceStore.currentUser?.id ? `user:${workspaceStore.currentUser.id}` : '';
	actionForm.escalation_chain = [];
	actionForm.due_date = null;
	actionForm.external_url = '';
	actionDialogVisible.value = true;
}

function openEditAction(row: PostmortemActionItem) {
	if (!props.canHandle) return;
	if (props.getWorkspaceId && !currentWsId()) return;
	actionSessionSeq += 1;
	actionSaving.value = false;
	editingActionId.value = row.id;
	actionForm.postmortem = row.postmortem;
	actionForm.title = row.title;
	actionForm.description = row.description || '';
	actionForm.category = row.category || '';
	actionForm.priority = row.priority;
	actionForm.status = row.status;
	actionForm.assignee_target = encodeAssigneeTarget(row);
	actionForm.escalation_chain = [...(row.escalation_chain || [])];
	actionForm.due_date = row.due_date;
	actionForm.external_url = row.external_url || '';
	actionDialogVisible.value = true;
}

async function submitAction() {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	if (!actionForm.postmortem) {
		ElMessage.warning(t('message.bubu.postmortems.selectPmRequired'));
		return;
	}
	if (!actionForm.title.trim()) {
		ElMessage.warning(t('message.bubu.postmortems.actionTitleRequired'));
		return;
	}
	const reqScopeGen = currentScopeGen();
	const mySession = actionSessionSeq;
	const targetActionId = editingActionId.value;
	actionSaving.value = true;
	try {
		const payload: Partial<PostmortemActionItem> = {
			postmortem: actionForm.postmortem,
			title: actionForm.title.trim(),
			description: actionForm.description.trim(),
			category: actionForm.category.trim(),
			priority: actionForm.priority,
			status: actionForm.status,
			...decodeAssigneeTarget(actionForm.assignee_target),
			escalation_chain: actionForm.escalation_chain,
			due_date: actionForm.due_date || null,
			external_url: actionForm.external_url.trim(),
		};
		if (targetActionId) {
			await actionItemApi.update(targetActionId, payload);
		} else {
			await actionItemApi.create(payload);
		}
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === actionSessionSeq) {
			ElMessage.success(
				targetActionId ? t('message.bubu.postmortems.actionUpdated') : t('message.bubu.postmortems.actionCreated')
			);
			actionDialogVisible.value = false;
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			emit('mutated');
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === actionSessionSeq) {
			actionSaving.value = false;
		}
	}
}

async function openSuggestActions(pm: PostmortemItem) {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = ++suggestSessionSeq;
	const targetPmId = pm.id;
	suggestTargetPm.value = pm;
	suggestDialogVisible.value = true;
	suggestLoading.value = true;
	suggestCreating.value = false;
	suggestRows.value = [];
	suggestMeta.source = '';
	suggestMeta.provider_name = '';
	suggestMeta.model = '';
	suggestMeta.warning = '';
	try {
		const res = await postmortemApi.suggestActions(targetPmId);
		if (
			!isScopeValid(reqWsId, reqScopeGen) ||
			mySession !== suggestSessionSeq ||
			suggestTargetPm.value?.id !== targetPmId
		) {
			return;
		}
		suggestMeta.source = res.source;
		suggestMeta.provider_name = res.provider_name || '';
		suggestMeta.model = res.model || '';
		suggestMeta.warning = res.warning || '';
		const defaultAssigneeId = pm.owner ?? workspaceStore.currentUser?.id ?? null;
		const defaultTarget = defaultAssigneeId ? `user:${defaultAssigneeId}` : '';
		suggestRows.value = (res.suggestions || []).map((s) => ({
			selected: true,
			title: s.title,
			description: s.description || '',
			category: s.category || t('message.bubu.postmortems.actionCatArchitecture'),
			priority: s.priority || 'P1',
			assignee_target: defaultTarget,
			escalation_chain: [],
			due_date: s.due_date || '',
		}));
	} finally {
		if (
			isScopeValid(reqWsId, reqScopeGen) &&
			mySession === suggestSessionSeq &&
			suggestTargetPm.value?.id === targetPmId
		) {
			suggestLoading.value = false;
		}
	}
}

async function confirmBulkCreateSuggested() {
	if (!suggestTargetPm.value) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const chosen = suggestRows.value.filter((r) => r.selected && r.title.trim());
	if (chosen.length === 0) {
		ElMessage.warning(t('message.bubu.postmortems.selectSuggestedRequired'));
		return;
	}
	const reqScopeGen = currentScopeGen();
	const mySession = suggestSessionSeq;
	const targetPmId = suggestTargetPm.value.id;
	suggestCreating.value = true;
	try {
		const res = await postmortemApi.bulkCreateActions(
			targetPmId,
			chosen.map((r) => ({
				title: r.title.trim(),
				description: r.description.trim(),
				category: r.category,
				priority: r.priority,
				...decodeAssigneeTarget(r.assignee_target),
				escalation_chain: r.escalation_chain,
				due_date: r.due_date || null,
				status: 'open',
			}))
		);
		if (
			isScopeValid(reqWsId, reqScopeGen) &&
			mySession === suggestSessionSeq &&
			suggestTargetPm.value?.id === targetPmId
		) {
			ElMessage.success(t('message.bubu.postmortems.bulkCreatedSuccess', { count: res.created_count }));
			suggestDialogVisible.value = false;
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			emit('mutated');
		}
	} finally {
		if (
			isScopeValid(reqWsId, reqScopeGen) &&
			mySession === suggestSessionSeq &&
			suggestTargetPm.value?.id === targetPmId
		) {
			suggestCreating.value = false;
		}
	}
}

function openRemindNow(row: PostmortemActionItem) {
	if (props.getWorkspaceId && !currentWsId()) return;
	remindSessionSeq += 1;
	remindSending.value = false;
	remindingItem.value = row;
	remindForm.escalation_level = row.is_overdue ? Math.min(3, (row.current_escalation_level || 0) + 1) : 1;
	remindForm.note = '';
	remindDialogVisible.value = true;
}

async function submitRemindNow() {
	if (!remindingItem.value) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = remindSessionSeq;
	const targetItemId = remindingItem.value.id;
	remindSending.value = true;
	try {
		const res = await actionItemApi.remindNow(targetItemId, {
			escalation_level: remindForm.escalation_level,
			note: remindForm.note.trim(),
		});
		if (
			isScopeValid(reqWsId, reqScopeGen) &&
			mySession === remindSessionSeq &&
			remindingItem.value?.id === targetItemId
		) {
			if (res.dispatch?.sent) {
				ElMessage.success(
					t('message.bubu.postmortems.remindSentSuccess', {
						level: res.dispatch.escalation_level,
						recipient: res.dispatch.recipient || t('message.bubu.postmortems.remindDeliveredFallback'),
					})
				);
			} else {
				ElMessage.warning(res.dispatch?.error || t('message.bubu.postmortems.remindSentFailed'));
			}
			remindDialogVisible.value = false;
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			emit('mutated');
		}
	} catch (err: any) {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === remindSessionSeq) {
			ElMessage.error(err?.response?.data?.detail || t('message.bubu.postmortems.remindConfigRequired'));
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === remindSessionSeq) {
			remindSending.value = false;
		}
	}
}

function closeAll() {
	actionSessionSeq += 1;
	suggestSessionSeq += 1;
	remindSessionSeq += 1;
	actionSaving.value = false;
	suggestLoading.value = false;
	suggestCreating.value = false;
	remindSending.value = false;
	editingActionId.value = null;
	suggestTargetPm.value = null;
	suggestRows.value = [];
	remindingItem.value = null;
	actionDialogVisible.value = false;
	suggestDialogVisible.value = false;
	remindDialogVisible.value = false;
}

defineExpose({ openCreateAction, openEditAction, openSuggestActions, openRemindNow, closeAll });
</script>

<template>
	<!-- Action Item Create / Edit Dialog -->
	<el-dialog
		v-model="actionDialogVisible"
		:title="editingActionId ? t('message.bubu.postmortems.actionDialogEditTitle') : t('message.bubu.postmortems.actionDialogCreateTitle')"
		width="580px"
		destroy-on-close
	>
		<el-form label-position="top">
			<el-form-item v-if="!editingActionId && !editingPmId" :label="t('message.bubu.postmortems.fieldBelongPm')" required>
				<el-select v-model="actionForm.postmortem" filterable style="width: 100%">
					<el-option v-for="pm in postmortems" :key="pm.id" :label="`${pm.incident_no} — ${pm.title}`" :value="pm.id" />
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldActionTitle')" required>
				<el-input v-model="actionForm.title" :placeholder="t('message.bubu.postmortems.fieldActionTitlePlaceholder')" />
			</el-form-item>
			<el-row :gutter="12">
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.postmortems.fieldPriority')">
						<el-select v-model="actionForm.priority" style="width: 100%">
							<el-option :label="t('message.bubu.postmortems.priorityP0')" value="P0" />
							<el-option :label="t('message.bubu.postmortems.priorityP1')" value="P1" />
							<el-option :label="t('message.bubu.postmortems.priorityP2')" value="P2" />
							<el-option :label="t('message.bubu.postmortems.priorityP3')" value="P3" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.postmortems.fieldExecStatus')">
						<el-select v-model="actionForm.status" style="width: 100%">
							<el-option :label="t('message.bubu.postmortems.actionStatusOpen')" value="open" />
							<el-option :label="t('message.bubu.postmortems.actionStatusInProgress')" value="in_progress" />
							<el-option :label="t('message.bubu.postmortems.actionStatusDone')" value="done" />
							<el-option :label="t('message.bubu.postmortems.actionStatusWontFix')" value="wont_fix" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.postmortems.fieldActionCategory')">
						<el-select
							v-model="actionForm.category"
							filterable
							allow-create
							clearable
							:placeholder="t('message.bubu.postmortems.fieldActionCategoryPlaceholder')"
							style="width: 100%"
						>
							<el-option v-for="c in actionCategories" :key="c" :label="c" :value="c" />
						</el-select>
					</el-form-item>
				</el-col>
			</el-row>
			<el-row :gutter="12">
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.postmortems.fieldAssigneeL1')">
						<el-select
							v-model="actionForm.assignee_target"
							clearable
							filterable
							style="width: 100%"
							:placeholder="t('message.bubu.postmortems.assigneeSearchPlaceholder')"
						>
							<el-option-group :label="t('message.bubu.postmortems.optGroupUsers')">
								<el-option
									v-for="u in selectableUsers"
									:key="`u-${u.id}`"
									:label="u.dept_name ? `${u.name || u.username} (${u.dept_name})` : `${u.name || u.username} (${u.username})`"
									:value="`user:${u.id}`"
								/>
							</el-option-group>
							<el-option-group v-if="orgTeams.length > 0" :label="t('message.bubu.postmortems.optGroupTeams')">
								<el-option
									v-for="team in orgTeams"
									:key="`t-${team.id}`"
									:label="t('message.bubu.postmortems.teamOptionLabel', { name: team.name, count: team.effective_user_ids?.length || 0 })"
									:value="`team:${team.id}`"
								/>
							</el-option-group>
							<el-option-group v-if="orgDepts.length > 0" :label="t('message.bubu.postmortems.optGroupDepts')">
								<el-option
									v-for="d in orgDepts"
									:key="`d-${d.id}`"
									:label="t('message.bubu.postmortems.deptOptionLabel', { name: d.full_name || d.name, count: d.user_count || 0 })"
									:value="`dept:${d.id}`"
								/>
							</el-option-group>
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.postmortems.fieldDueDate')">
						<el-date-picker
							v-model="actionForm.due_date"
							type="date"
							value-format="YYYY-MM-DD"
							style="width: 100%"
						/>
					</el-form-item>
				</el-col>
			</el-row>
			<el-form-item :label="t('message.bubu.postmortems.fieldEscalationChain')">
				<el-select
					v-model="actionForm.escalation_chain"
					multiple
					clearable
					filterable
					style="width: 100%"
					:placeholder="t('message.bubu.postmortems.escalationChainPlaceholder')"
				>
					<el-option
						v-for="u in selectableUsers"
						:key="u.id"
						:label="u.dept_name ? `${u.name || u.username} (${u.dept_name})` : `${u.name || u.username} (${u.username})`"
						:value="u.id"
					/>
				</el-select>
				<div class="field-help">{{ t('message.bubu.postmortems.fieldEscalationChainHelp') }}</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldExternalUrl')">
				<el-input v-model="actionForm.external_url" placeholder="https://..." />
				<div class="field-help">{{ t('message.bubu.postmortems.fieldExternalUrlHelp') }}</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldActionDesc')">
				<MarkdownEditor v-model="actionForm.description" mode="compact" :rows="3" />
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="actionDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="actionSaving" @click="submitAction">
				{{ t('message.bubu.domain.actions.save') }}
			</el-button>
		</template>
	</el-dialog>

	<!-- Suggested Action Items Preview & Bulk Create Dialog -->
	<el-dialog v-model="suggestDialogVisible" :title="t('message.bubu.postmortems.suggestDialogTitle')" width="960px" destroy-on-close>
		<div v-loading="suggestLoading">
			<el-alert
				v-if="suggestMeta.source === 'ai'"
				type="success"
				:closable="false"
				:title="
					t('message.bubu.postmortems.suggestAlertAi', {
						provider: suggestMeta.provider_name || suggestMeta.model,
						count: suggestRows.length,
					})
				"
				style="margin-bottom: 12px"
			/>
			<el-alert
				v-else-if="suggestMeta.source === 'heuristic'"
				type="info"
				:closable="false"
				:title="suggestMeta.warning || t('message.bubu.postmortems.suggestAlertHeuristic')"
				style="margin-bottom: 12px"
			/>
			<el-table :data="suggestRows" border size="small" max-height="400">
				<el-table-column width="46" align="center">
					<template #default="{ row }">
						<el-checkbox v-model="row.selected" />
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.postmortems.colTitleAndPlan')" min-width="260">
					<template #default="{ row }">
						<el-input
							v-model="row.title"
							size="small"
							:placeholder="t('message.bubu.postmortems.suggestTitlePlaceholder')"
							style="margin-bottom: 4px"
						/>
						<el-input
							v-model="row.description"
							size="small"
							:placeholder="t('message.bubu.postmortems.suggestDescPlaceholder')"
						/>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.postmortems.colLevel')" width="90">
					<template #default="{ row }">
						<el-select v-model="row.priority" size="small" style="width: 100%">
							<el-option v-for="p in ['P0', 'P1', 'P2', 'P3']" :key="p" :label="p" :value="p" />
						</el-select>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.postmortems.colCategory')" width="130">
					<template #default="{ row }">
						<el-select v-model="row.category" size="small" style="width: 100%">
							<el-option v-for="c in actionCategories" :key="c" :label="c" :value="c" />
						</el-select>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.postmortems.colL1Assignee')" width="195">
					<template #default="{ row }">
						<el-select
							v-model="row.assignee_target"
							size="small"
							clearable
							filterable
							style="width: 100%"
							:placeholder="t('message.bubu.postmortems.suggestAssigneePlaceholder')"
						>
							<el-option-group :label="t('message.bubu.postmortems.optGroupUsers')">
								<el-option
									v-for="u in selectableUsers"
									:key="`su-${u.id}`"
									:label="u.dept_name ? `${u.name || u.username} (${u.dept_name})` : `${u.name || u.username} (${u.username})`"
									:value="`user:${u.id}`"
								/>
							</el-option-group>
							<el-option-group v-if="orgTeams.length > 0" :label="t('message.bubu.postmortems.optGroupTeams')">
								<el-option
									v-for="team in orgTeams"
									:key="`st-${team.id}`"
									:label="t('message.bubu.postmortems.teamOptionLabel', { name: team.name, count: team.effective_user_ids?.length || 0 })"
									:value="`team:${team.id}`"
								/>
							</el-option-group>
							<el-option-group v-if="orgDepts.length > 0" :label="t('message.bubu.postmortems.optGroupDepts')">
								<el-option
									v-for="d in orgDepts"
									:key="`sd-${d.id}`"
									:label="t('message.bubu.postmortems.deptOptionLabel', { name: d.full_name || d.name, count: d.user_count || 0 })"
									:value="`dept:${d.id}`"
								/>
							</el-option-group>
						</el-select>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.postmortems.fieldDueDate')" width="140">
					<template #default="{ row }">
						<el-date-picker
							v-model="row.due_date"
							type="date"
							size="small"
							value-format="YYYY-MM-DD"
							style="width: 100%"
						/>
					</template>
				</el-table-column>
			</el-table>
		</div>
		<template #footer>
			<el-button @click="suggestDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="suggestCreating" @click="confirmBulkCreateSuggested">
				{{ t('message.bubu.postmortems.bulkCreateBtn', { count: suggestRows.filter((r) => r.selected).length }) }}
			</el-button>
		</template>
	</el-dialog>

	<!-- Manual Remind Now Dialog -->
	<el-dialog v-model="remindDialogVisible" :title="t('message.bubu.postmortems.remindDialogTitle')" width="480px">
		<div v-if="remindingItem" style="margin-bottom: 12px; font-size: 13px; color: var(--ah-ink, #334155)">
			<strong>[{{ remindingItem.priority }}] {{ remindingItem.title }}</strong>
			<div class="muted" style="margin-top: 4px">
				{{
					t('message.bubu.postmortems.remindTargetMeta', {
						assignee: remindingItem.assignee_display || remindingItem.assignee_name || t('message.bubu.postmortems.pendingAssign'),
						due: remindingItem.due_date || t('message.bubu.postmortems.dueUnset'),
					})
				}}
			</div>
		</div>
		<el-form label-position="top">
			<el-form-item :label="t('message.bubu.postmortems.fieldRemindLevel')">
				<el-radio-group v-model="remindForm.escalation_level">
					<el-radio :value="1">{{ t('message.bubu.postmortems.remindL1') }}</el-radio>
					<el-radio :value="2">{{ t('message.bubu.postmortems.remindL2') }}</el-radio>
					<el-radio :value="3">{{ t('message.bubu.postmortems.remindL3') }}</el-radio>
				</el-radio-group>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldRemindNote')">
				<el-input
					v-model="remindForm.note"
					type="textarea"
					:rows="3"
					:placeholder="t('message.bubu.postmortems.remindNotePlaceholder')"
				/>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="remindDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="remindSending" @click="submitRemindNow">
				{{ t('message.bubu.postmortems.sendRemindBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped>
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.5;
	color: var(--ah-ink-muted, #64748b);
}
.muted {
	color: #94a3b8;
}
</style>
