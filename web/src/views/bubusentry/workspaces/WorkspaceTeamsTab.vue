<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	workspaceApi,
	type OrgDeptItem,
	type OrgRoleItem,
	type OrgUserItem,
	type TeamItem,
	type TeamMemberItem,
} from '/@/api/bubusentry/workspace';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

const props = defineProps<{
	selectedId: number | null;
	getScopeGen: () => number;
	teams: TeamItem[];
	total: number;
	page: number;
	pageSize: number;
	search: string;
	orgDepts: OrgDeptItem[];
	orgRoles: OrgRoleItem[];
	orgUsers: OrgUserItem[];
	canManageSelectedWorkspace: boolean;
}>();

const emit = defineEmits<{
	(e: 'update:page', val: number): void;
	(e: 'update:pageSize', val: number): void;
	(e: 'update:search', val: string): void;
	(e: 'fetch', resetPage?: boolean): void;
	(e: 'refresh-workspace'): void;
	(e: 'refresh-all'): void;
}>();

const { t } = useI18n();

function isScopeUnchanged(targetWsId: number | null, scopeGen: number): boolean {
	return targetWsId !== null && props.selectedId === targetWsId && props.getScopeGen() === scopeGen;
}

const teamDialogVisible = ref(false);
const editingTeamId = ref<number | null>(null);
const editingTeamWorkspaceId = ref<number | null>(null);
const editingTeamScopeGen = ref<number>(-1);
const teamForm = reactive({
	name: '',
	description: '',
	member_user_ids: [] as number[],
	linked_dept_ids: [] as number[],
	linked_role_ids: [] as number[],
});

const teamMembersDrawerVisible = ref(false);
const currentTeam = ref<TeamItem | null>(null);
const drawerWorkspaceId = ref<number | null>(null);
const drawerScopeGen = ref<number>(-1);
const teamMembers = ref<TeamMemberItem[]>([]);
const addTeamMemberForm = reactive({
	user_id: null as number | null,
	is_leader: false,
});

function resetWorkspaceState() {
	teamDialogVisible.value = false;
	editingTeamId.value = null;
	editingTeamWorkspaceId.value = null;
	editingTeamScopeGen.value = -1;
	teamMembersDrawerVisible.value = false;
	currentTeam.value = null;
	drawerWorkspaceId.value = null;
	drawerScopeGen.value = -1;
	teamMembers.value = [];
	addTeamMemberForm.user_id = null;
	addTeamMemberForm.is_leader = false;
}

function openCreateTeam() {
	if (!props.canManageSelectedWorkspace || !props.selectedId) return;
	editingTeamId.value = null;
	editingTeamWorkspaceId.value = props.selectedId;
	editingTeamScopeGen.value = props.getScopeGen();
	teamForm.name = '';
	teamForm.description = '';
	teamForm.member_user_ids = [];
	teamForm.linked_dept_ids = [];
	teamForm.linked_role_ids = [];
	teamDialogVisible.value = true;
}

function openEditTeam(team: TeamItem) {
	if (!props.canManageSelectedWorkspace || !props.selectedId) return;
	editingTeamId.value = team.id;
	editingTeamWorkspaceId.value = props.selectedId;
	editingTeamScopeGen.value = props.getScopeGen();
	teamForm.name = team.name;
	teamForm.description = team.description || '';
	teamForm.member_user_ids = [...(team.direct_member_ids || [])];
	teamForm.linked_dept_ids = [...(team.linked_dept_ids || [])];
	teamForm.linked_role_ids = [...(team.linked_role_ids || [])];
	teamDialogVisible.value = true;
}

async function submitTeam() {
	const targetWsId = editingTeamWorkspaceId.value;
	const scopeGen = editingTeamScopeGen.value;
	if (!isScopeUnchanged(targetWsId, scopeGen) || !targetWsId) return;
	if (!teamForm.name.trim()) {
		ElMessage.warning(t('message.bubu.workspaces.teamNameRequired'));
		return;
	}
	const payload = {
		name: teamForm.name.trim(),
		description: teamForm.description.trim(),
		member_user_ids: teamForm.member_user_ids,
		linked_dept_ids: teamForm.linked_dept_ids,
		linked_role_ids: teamForm.linked_role_ids,
	};
	if (editingTeamId.value) {
		await workspaceApi.updateTeam(targetWsId, editingTeamId.value, payload);
		if (!isScopeUnchanged(targetWsId, scopeGen)) return;
		ElMessage.success(t('message.bubu.workspaces.teamUpdated'));
	} else {
		await workspaceApi.createTeam(targetWsId, payload);
		if (!isScopeUnchanged(targetWsId, scopeGen)) return;
		ElMessage.success(t('message.bubu.workspaces.teamCreated'));
	}
	teamDialogVisible.value = false;
	emit('refresh-all');
}

async function deleteTeam(team: TeamItem) {
	if (!props.selectedId || !props.canManageSelectedWorkspace) return;
	const targetWsId = props.selectedId;
	const scopeGen = props.getScopeGen();
	await ElMessageBox.confirm(
		t('message.bubu.workspaces.teamDeleteConfirm', { name: team.name }),
		t('message.bubu.workspaces.teamDeleteTitle'),
		{ type: 'warning' }
	);
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	await workspaceApi.removeTeam(targetWsId, team.id);
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	ElMessage.success(t('message.bubu.workspaces.teamDeleted'));
	emit('refresh-all');
}

async function openTeamMembers(team: TeamItem) {
	if (!props.selectedId) return;
	const targetWsId = props.selectedId;
	const scopeGen = props.getScopeGen();
	currentTeam.value = team;
	drawerWorkspaceId.value = targetWsId;
	drawerScopeGen.value = scopeGen;
	teamMembersDrawerVisible.value = true;
	addTeamMemberForm.user_id = null;
	addTeamMemberForm.is_leader = false;
	teamMembers.value = [];
	const res = await workspaceApi.listTeamMembers(targetWsId, team.id);
	if (!isScopeUnchanged(targetWsId, scopeGen) || currentTeam.value?.id !== team.id) return;
	teamMembers.value = res.results || [];
}

async function submitAddTeamMember() {
	const targetWsId = drawerWorkspaceId.value;
	const scopeGen = drawerScopeGen.value;
	if (!isScopeUnchanged(targetWsId, scopeGen) || !targetWsId || !currentTeam.value) return;
	if (!addTeamMemberForm.user_id) {
		ElMessage.warning(t('message.bubu.workspaces.teamMemberRequired'));
		return;
	}
	const teamId = currentTeam.value.id;
	await workspaceApi.addTeamMember(targetWsId, teamId, {
		user_id: addTeamMemberForm.user_id,
		is_leader: addTeamMemberForm.is_leader,
	});
	if (!isScopeUnchanged(targetWsId, scopeGen) || currentTeam.value?.id !== teamId) return;
	ElMessage.success(t('message.bubu.workspaces.teamMemberAdded'));
	addTeamMemberForm.user_id = null;
	addTeamMemberForm.is_leader = false;
	const res = await workspaceApi.listTeamMembers(targetWsId, teamId);
	if (!isScopeUnchanged(targetWsId, scopeGen) || currentTeam.value?.id !== teamId) return;
	teamMembers.value = res.results || [];
	emit('refresh-workspace');
}

async function toggleTeamLeader(tm: TeamMemberItem) {
	const targetWsId = drawerWorkspaceId.value;
	const scopeGen = drawerScopeGen.value;
	if (!isScopeUnchanged(targetWsId, scopeGen) || !targetWsId || !currentTeam.value) return;
	await workspaceApi.updateTeamMember(targetWsId, currentTeam.value.id, tm.id, {
		is_leader: tm.is_leader,
	});
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	ElMessage.success(
		tm.is_leader ? t('message.bubu.workspaces.teamLeaderSet') : t('message.bubu.workspaces.teamLeaderUnset')
	);
}

async function removeTeamMember(tm: TeamMemberItem) {
	const targetWsId = drawerWorkspaceId.value;
	const scopeGen = drawerScopeGen.value;
	if (!isScopeUnchanged(targetWsId, scopeGen) || !targetWsId || !currentTeam.value) return;
	const teamId = currentTeam.value.id;
	await workspaceApi.removeTeamMember(targetWsId, teamId, tm.id);
	if (!isScopeUnchanged(targetWsId, scopeGen) || currentTeam.value?.id !== teamId) return;
	ElMessage.success(t('message.bubu.workspaces.teamMemberRemoved'));
	const res = await workspaceApi.listTeamMembers(targetWsId, teamId);
	if (!isScopeUnchanged(targetWsId, scopeGen) || currentTeam.value?.id !== teamId) return;
	teamMembers.value = res.results || [];
	emit('refresh-workspace');
}

defineExpose({ resetWorkspaceState });
</script>

<template>
	<div>
		<div class="tab-bar tab-bar-between">
			<TableSearchInput
				:model-value="search"
				size="small"
				:placeholder="t('message.bubu.workspaces.searchTeamsPlaceholder')"
				width="220px"
				@update:model-value="(v) => emit('update:search', v)"
				@search="emit('fetch', true)"
			/>
			<el-button
				v-if="canManageSelectedWorkspace"
				type="primary"
				size="small"
				:disabled="!selectedId"
				@click="openCreateTeam"
			>
				{{ t('message.bubu.workspaces.newTeamBtn') }}
			</el-button>
		</div>
		<el-table
			:data="teams"
			border
			:row-class-name="() => (canManageSelectedWorkspace ? 'dblclick-row' : '')"
			@row-dblclick="(row: TeamItem) => canManageSelectedWorkspace && openEditTeam(row)"
		>
			<el-table-column prop="name" :label="t('message.bubu.workspaces.colTeamName')" min-width="150" />
			<el-table-column :label="t('message.bubu.workspaces.colLinkedSubjects')" min-width="260">
				<template #default="{ row }">
					<div style="display: flex; flex-wrap: wrap; gap: 4px">
						<el-tag
							v-for="u in row.direct_members_info || []"
							:key="'u-' + u.id"
							size="small"
							type="info"
							effect="plain"
						>
							{{ t('message.bubu.workspaces.tagUserPrefix', { name: u.name || u.username }) }}
						</el-tag>
						<el-tag
							v-for="d in row.linked_depts_info || []"
							:key="'d-' + d.id"
							size="small"
							type="success"
							effect="plain"
						>
							{{ t('message.bubu.workspaces.tagDeptPrefix', { name: d.full_name || d.name }) }}
						</el-tag>
						<el-tag
							v-for="r in row.linked_roles_info || []"
							:key="'r-' + r.id"
							size="small"
							type="warning"
							effect="plain"
						>
							{{ t('message.bubu.workspaces.tagRolePrefix', { name: r.name }) }}
						</el-tag>
						<span
							v-if="
								!(
									row.direct_members_info?.length ||
									row.linked_depts_info?.length ||
									row.linked_roles_info?.length
								)
							"
							class="muted-placeholder"
						>
							{{ t('message.bubu.workspaces.teamUnlinkedHint') }}
						</span>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.workspaces.colEffectiveMembers')" width="130" align="center">
				<template #default="{ row }">
					{{ t('message.bubu.workspaces.personCount', { count: row.effective_member_count ?? row.member_count }) }}
				</template>
			</el-table-column>
			<el-table-column v-if="canManageSelectedWorkspace" :label="t('message.bubu.workspaces.colActions')" width="200">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openTeamMembers(row)">
						{{ t('message.bubu.workspaces.manageMembersBtn') }}
					</el-button>
					<el-button link type="primary" @click.stop="openEditTeam(row)">
						{{ t('message.bubu.domain.actions.edit') }}
					</el-button>
					<el-button link type="danger" @click.stop="deleteTeam(row)">
						{{ t('message.bubu.domain.actions.delete') }}
					</el-button>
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

		<el-dialog
			v-model="teamDialogVisible"
			:title="editingTeamId ? t('message.bubu.workspaces.teamEditTitle') : t('message.bubu.workspaces.teamCreateTitle')"
			width="540px"
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.workspaces.fieldTeamName')" required>
					<el-input v-model="teamForm.name" :placeholder="t('message.bubu.workspaces.teamNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.fieldDirectUsers')">
					<el-select
						v-model="teamForm.member_user_ids"
						multiple
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.workspaces.directUsersPlaceholder')"
					>
						<el-option
							v-for="u in orgUsers"
							:key="u.id"
							:label="`${u.name || u.username} (${u.username})${u.dept_name ? ' · ' + u.dept_name : ''}`"
							:value="u.id"
						/>
					</el-select>
					<div class="field-help">{{ t('message.bubu.workspaces.directUsersHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.fieldLinkedDepts')">
					<el-select
						v-model="teamForm.linked_dept_ids"
						multiple
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.workspaces.linkedDeptsPlaceholder')"
					>
						<el-option
							v-for="d in orgDepts"
							:key="d.id"
							:label="t('message.bubu.workspaces.optionDeptCount', { name: d.full_name, count: d.user_count })"
							:value="d.id"
						/>
					</el-select>
					<div class="field-help">{{ t('message.bubu.workspaces.linkedDeptsHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.fieldLinkedRoles')">
					<el-select
						v-model="teamForm.linked_role_ids"
						multiple
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.workspaces.linkedRolesPlaceholder')"
					>
						<el-option
							v-for="r in orgRoles"
							:key="r.id"
							:label="
								t('message.bubu.workspaces.optionRoleCount', {
									name: r.name,
									key: r.key,
									count: r.user_count,
								})
							"
							:value="r.id"
						/>
					</el-select>
					<div class="field-help">{{ t('message.bubu.workspaces.linkedRolesHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.fieldTeamDesc')">
					<el-input v-model="teamForm.description" type="textarea" :rows="2" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="teamDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitTeam">
					{{ editingTeamId ? t('message.bubu.workspaces.saveChangesBtn') : t('message.bubu.domain.actions.create') }}
				</el-button>
			</template>
		</el-dialog>

		<el-drawer
			v-model="teamMembersDrawerVisible"
			:title="t('message.bubu.workspaces.teamMembersDrawerTitle', { name: currentTeam?.name || '' })"
			size="500px"
		>
			<div style="display: flex; gap: 8px; margin-bottom: 14px; align-items: center">
				<el-select
					v-model="addTeamMemberForm.user_id"
					filterable
					:placeholder="t('message.bubu.workspaces.addTeamMemberPlaceholder')"
					style="flex: 1"
				>
					<el-option
						v-for="u in orgUsers"
						:key="u.id"
						:label="`${u.name || u.username} (${u.username})${u.dept_name ? ' · ' + u.dept_name : ''}`"
						:value="u.id"
					/>
				</el-select>
				<el-checkbox v-model="addTeamMemberForm.is_leader">{{ t('message.bubu.workspaces.isLeaderCheckbox') }}</el-checkbox>
				<el-button type="primary" size="small" @click="submitAddTeamMember">
					{{ t('message.bubu.workspaces.addBtn') }}
				</el-button>
			</div>
			<el-table :data="teamMembers" border size="small">
				<el-table-column :label="t('message.bubu.workspaces.colMember')">
					<template #default="{ row }">
						{{ row.user_info.name || row.user_info.username }} ({{ row.user_info.username }})
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colTeamLeader')" width="110" align="center">
					<template #default="{ row }">
						<el-switch v-model="row.is_leader" @change="toggleTeamLeader(row)" />
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colActions')" width="84">
					<template #default="{ row }">
						<el-button link type="danger" @click="removeTeamMember(row)">
							{{ t('message.bubu.workspaces.removeFromTeamBtn') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>
		</el-drawer>
	</div>
</template>

<style scoped lang="scss">
.tab-bar {
	margin-bottom: 12px;
	display: flex;
	justify-content: flex-end;
}
.tab-bar-between {
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	flex-wrap: wrap;
}
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	line-height: 1.45;
	margin-top: 4px;
}
.muted-placeholder {
	font-size: 12px;
	color: var(--ah-ink-muted, #9ca3af);
}
</style>
