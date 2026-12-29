<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	workspaceApi,
	type AvailableUserItem,
	type OrgDeptItem,
	type OrgRoleItem,
	type WorkspaceMemberItem,
	type WorkspaceRbacGrantItem,
	type WorkspaceRoleCode,
} from '/@/api/bubusentry/workspace';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';

const props = defineProps<{
	selectedId: number | null;
	getScopeGen: () => number;
	members: WorkspaceMemberItem[];
	total: number;
	page: number;
	pageSize: number;
	search: string;
	rbacGrants: WorkspaceRbacGrantItem[];
	rbacGrantsLoading: boolean;
	rbacGrantsLoadedWorkspaceId: number | null;
	orgDepts: OrgDeptItem[];
	orgRoles: OrgRoleItem[];
	roleLabelMap: Record<string, string>;
	workspaceRoleOptions: Array<{ value: WorkspaceRoleCode; label: string }>;
	canManageSelectedWorkspace: boolean;
}>();

const emit = defineEmits<{
	(e: 'update:page', val: number): void;
	(e: 'update:pageSize', val: number): void;
	(e: 'update:search', val: string): void;
	(e: 'update:rbacGrants', val: WorkspaceRbacGrantItem[], wsId?: number, scopeGen?: number): void;
	(e: 'fetch', resetPage?: boolean): void;
	(e: 'refresh-workspace'): void;
	(e: 'refresh-all'): void;
}>();

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();

const canWriteGrants = computed(
	() =>
		props.canManageSelectedWorkspace &&
		props.selectedId !== null &&
		!props.rbacGrantsLoading &&
		props.rbacGrantsLoadedWorkspaceId === props.selectedId
);

function isScopeUnchanged(targetWsId: number | null, scopeGen: number): boolean {
	return targetWsId !== null && props.selectedId === targetWsId && props.getScopeGen() === scopeGen;
}

const grantDialogVisible = ref(false);
const editingGrantIndex = ref<number | null>(null);
const editingGrantWorkspaceId = ref<number | null>(null);
const editingGrantScopeGen = ref<number>(-1);
const grantForm = reactive<{
	id?: string;
	subject_type: 'role' | 'dept';
	subject_id: number | null;
	role_code: 'viewer' | 'member' | 'admin';
	include_children: boolean;
	note: string;
}>({
	subject_type: 'role',
	subject_id: null,
	role_code: 'viewer',
	include_children: true,
	note: '',
});

const memberDialogVisible = ref(false);
const editingMember = ref<WorkspaceMemberItem | null>(null);
const editingMemberWorkspaceId = ref<number | null>(null);
const editingMemberScopeGen = ref<number>(-1);
const memberRole = ref<'owner' | 'admin' | 'member' | 'viewer'>('member');

const addMemberVisible = ref(false);
const addMemberWorkspaceId = ref<number | null>(null);
const addMemberScopeGen = ref<number>(-1);
const availableUsers = ref<AvailableUserItem[]>([]);
const addMemberForm = reactive({
	user_id: null as number | null,
	role_code: 'member' as 'owner' | 'admin' | 'member' | 'viewer',
});

const batchImportVisible = ref(false);
const batchImportWorkspaceId = ref<number | null>(null);
const batchImportScopeGen = ref<number>(-1);
const batchImportForm = reactive({
	dept_ids: [] as number[],
	role_ids: [] as number[],
	role_code: 'member' as 'owner' | 'admin' | 'member' | 'viewer',
});

function resetWorkspaceState() {
	grantDialogVisible.value = false;
	editingGrantIndex.value = null;
	editingGrantWorkspaceId.value = null;
	editingGrantScopeGen.value = -1;
	memberDialogVisible.value = false;
	editingMember.value = null;
	editingMemberWorkspaceId.value = null;
	editingMemberScopeGen.value = -1;
	addMemberVisible.value = false;
	addMemberWorkspaceId.value = null;
	addMemberScopeGen.value = -1;
	availableUsers.value = [];
	batchImportVisible.value = false;
	batchImportWorkspaceId.value = null;
	batchImportScopeGen.value = -1;
}

function openCreateGrant() {
	if (!canWriteGrants.value || !props.selectedId) return;
	editingGrantIndex.value = null;
	editingGrantWorkspaceId.value = props.selectedId;
	editingGrantScopeGen.value = props.getScopeGen();
	grantForm.id = undefined;
	grantForm.subject_type = 'role';
	grantForm.subject_id = props.orgRoles[0]?.id ?? null;
	grantForm.role_code = 'viewer';
	grantForm.include_children = true;
	grantForm.note = '';
	grantDialogVisible.value = true;
}

function openEditGrant(row: WorkspaceRbacGrantItem) {
	if (!canWriteGrants.value || !props.selectedId) return;
	const idx = props.rbacGrants.findIndex(
		(g) => g.subject_type === row.subject_type && g.subject_id === row.subject_id
	);
	editingGrantIndex.value = idx >= 0 ? idx : null;
	editingGrantWorkspaceId.value = props.selectedId;
	editingGrantScopeGen.value = props.getScopeGen();
	grantForm.id = row.id;
	grantForm.subject_type = row.subject_type;
	grantForm.subject_id = row.subject_id;
	grantForm.role_code = row.role_code;
	grantForm.include_children = row.include_children ?? true;
	grantForm.note = row.note || '';
	grantDialogVisible.value = true;
}

async function submitGrant() {
	const targetWsId = editingGrantWorkspaceId.value;
	const scopeGen = editingGrantScopeGen.value;
	if (!canWriteGrants.value || !isScopeUnchanged(targetWsId, scopeGen) || !targetWsId) return;
	if (!grantForm.subject_id) {
		ElMessage.warning(t('message.bubu.workspaces.grantSubjectRequired'));
		return;
	}
	const nextList: WorkspaceRbacGrantItem[] = props.rbacGrants.map((g) => ({
		id: g.id,
		subject_type: g.subject_type,
		subject_id: g.subject_id,
		role_code: g.role_code,
		include_children: g.include_children,
		note: g.note || '',
	}));
	const entry: WorkspaceRbacGrantItem = {
		id: grantForm.id,
		subject_type: grantForm.subject_type,
		subject_id: grantForm.subject_id,
		role_code: grantForm.role_code,
		include_children: grantForm.subject_type === 'dept' ? grantForm.include_children : false,
		note: grantForm.note.trim(),
	};
	if (editingGrantIndex.value !== null && editingGrantIndex.value >= 0) {
		nextList.splice(editingGrantIndex.value, 1, entry);
	} else {
		nextList.push(entry);
	}
	const res = await workspaceApi.updateRbacGrants(targetWsId, nextList);
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	emit('update:rbacGrants', res.grants || [], targetWsId, scopeGen);
	grantDialogVisible.value = false;
	ElMessage.success(t('message.bubu.workspaces.grantSaved'));
	await workspaceStore.fetchPermissions();
}

async function deleteGrant(row: WorkspaceRbacGrantItem) {
	if (!canWriteGrants.value || !props.selectedId) return;
	const targetWsId = props.selectedId;
	const scopeGen = props.getScopeGen();
	await ElMessageBox.confirm(
		t('message.bubu.workspaces.grantDeleteConfirm', { name: row.subject_name || row.subject_id }),
		t('message.bubu.workspaces.grantDeleteTitle'),
		{ type: 'warning' }
	);
	if (!canWriteGrants.value || !isScopeUnchanged(targetWsId, scopeGen)) return;
	const nextList = props.rbacGrants
		.filter((g) => !(g.subject_type === row.subject_type && g.subject_id === row.subject_id))
		.map((g) => ({
			id: g.id,
			subject_type: g.subject_type,
			subject_id: g.subject_id,
			role_code: g.role_code,
			include_children: g.include_children,
			note: g.note || '',
		}));
	const res = await workspaceApi.updateRbacGrants(targetWsId, nextList);
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	emit('update:rbacGrants', res.grants || [], targetWsId, scopeGen);
	ElMessage.success(t('message.bubu.workspaces.grantDeleted'));
	await workspaceStore.fetchPermissions();
}

function openBatchImportDialog() {
	if (!props.canManageSelectedWorkspace || !props.selectedId) return;
	batchImportWorkspaceId.value = props.selectedId;
	batchImportScopeGen.value = props.getScopeGen();
	batchImportForm.dept_ids = [];
	batchImportForm.role_ids = [];
	batchImportForm.role_code = 'member';
	batchImportVisible.value = true;
}

async function submitBatchImport() {
	const targetWsId = batchImportWorkspaceId.value;
	const scopeGen = batchImportScopeGen.value;
	if (!isScopeUnchanged(targetWsId, scopeGen) || !targetWsId) return;
	if (batchImportForm.dept_ids.length === 0 && batchImportForm.role_ids.length === 0) {
		ElMessage.warning(t('message.bubu.workspaces.batchImportRequired'));
		return;
	}
	const res = await workspaceApi.batchImportMembers(targetWsId, {
		dept_ids: batchImportForm.dept_ids,
		role_ids: batchImportForm.role_ids,
		role_code: batchImportForm.role_code,
	});
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	batchImportVisible.value = false;
	ElMessage.success(t('message.bubu.workspaces.batchImportResult', { added: res.added, skipped: res.skipped }));
	emit('refresh-all');
}

function openEditMember(member: WorkspaceMemberItem) {
	if (!props.canManageSelectedWorkspace || !props.selectedId) return;
	editingMember.value = member;
	editingMemberWorkspaceId.value = props.selectedId;
	editingMemberScopeGen.value = props.getScopeGen();
	memberRole.value = member.role_code;
	memberDialogVisible.value = true;
}

async function submitMemberRole() {
	const targetWsId = editingMemberWorkspaceId.value;
	const scopeGen = editingMemberScopeGen.value;
	if (!isScopeUnchanged(targetWsId, scopeGen) || !targetWsId || !editingMember.value) return;
	await workspaceApi.updateMember(targetWsId, editingMember.value.id, {
		role_code: memberRole.value,
	});
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	memberDialogVisible.value = false;
	ElMessage.success(t('message.bubu.workspaces.memberRoleUpdated'));
	emit('refresh-workspace');
}

async function removeMember(member: WorkspaceMemberItem) {
	if (!props.selectedId || !props.canManageSelectedWorkspace) return;
	const targetWsId = props.selectedId;
	const scopeGen = props.getScopeGen();
	const name = member.user_info.name || member.user_info.username;
	await ElMessageBox.confirm(
		t('message.bubu.workspaces.memberRemoveConfirm', { name }),
		t('message.bubu.workspaces.memberRemoveTitle'),
		{ type: 'warning' }
	);
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	await workspaceApi.removeMember(targetWsId, member.id);
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	ElMessage.success(t('message.bubu.workspaces.memberRemoved'));
	emit('refresh-all');
}

async function openAddMemberDialog() {
	if (!props.selectedId || !props.canManageSelectedWorkspace) return;
	const targetWsId = props.selectedId;
	const scopeGen = props.getScopeGen();
	const res = await workspaceApi.availableUsers('', targetWsId);
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	const existingIds = new Set(props.members.map((m) => m.user_info.id));
	availableUsers.value = (res.results || []).filter((u) => !existingIds.has(u.id));
	addMemberWorkspaceId.value = targetWsId;
	addMemberScopeGen.value = scopeGen;
	addMemberForm.user_id = availableUsers.value[0]?.id ?? null;
	addMemberForm.role_code = 'member';
	addMemberVisible.value = true;
}

async function submitAddMember() {
	const targetWsId = addMemberWorkspaceId.value;
	const scopeGen = addMemberScopeGen.value;
	if (!isScopeUnchanged(targetWsId, scopeGen) || !targetWsId) return;
	if (!addMemberForm.user_id) {
		ElMessage.warning(t('message.bubu.workspaces.inviteUserRequired'));
		return;
	}
	await workspaceApi.addMember(targetWsId, {
		user_id: addMemberForm.user_id,
		role_code: addMemberForm.role_code,
	});
	if (!isScopeUnchanged(targetWsId, scopeGen)) return;
	addMemberVisible.value = false;
	ElMessage.success(t('message.bubu.workspaces.memberAdded'));
	emit('refresh-all');
}

defineExpose({ openCreateGrant, resetWorkspaceState });
</script>

<template>
	<div>
		<div class="grants-section" v-loading="rbacGrantsLoading">
			<div class="grants-header">
				<div>
					<div class="grants-title">{{ t('message.bubu.workspaces.grantsTitle') }}</div>
					<div class="grants-desc">{{ t('message.bubu.workspaces.grantsDesc') }}</div>
				</div>
				<el-button
					v-if="canManageSelectedWorkspace"
					type="primary"
					plain
					size="small"
					:disabled="!canWriteGrants"
					@click="openCreateGrant"
				>
					+ {{ t('message.bubu.workspaces.addGrantBtn') }}
				</el-button>
			</div>
			<el-table
				:data="rbacGrants"
				size="small"
				border
				:row-class-name="() => (canWriteGrants ? 'dblclick-row' : '')"
				@row-dblclick="(row: WorkspaceRbacGrantItem) => canWriteGrants && openEditGrant(row)"
			>
				<el-table-column :label="t('message.bubu.workspaces.colSubjectType')" width="118">
					<template #default="{ row }">
						<el-tag size="small" :type="row.subject_type === 'role' ? 'warning' : 'success'" effect="plain">
							{{
								row.subject_type === 'role'
									? t('message.bubu.workspaces.subjectTypeRole')
									: t('message.bubu.workspaces.subjectTypeDept')
							}}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colSubjectName')" min-width="180">
					<template #default="{ row }">
						<span>{{ row.subject_name }}</span>
						<span v-if="row.subject_key" class="muted-key">[{{ row.subject_key }}]</span>
						<el-tag
							v-if="row.subject_type === 'dept' && row.include_children"
							size="small"
							type="info"
							effect="plain"
							style="margin-left: 6px"
						>
							{{ t('message.bubu.workspaces.includeChildrenTag') }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colGrantedRole')" width="128" align="center">
					<template #default="{ row }">
						<el-tag size="small">{{ roleLabelMap[row.role_code] || row.role_code }}</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colCoveredUsers')" width="120" align="center">
					<template #default="{ row }">
						{{ t('message.bubu.workspaces.personCount', { count: row.user_count ?? 0 }) }}
					</template>
				</el-table-column>
				<el-table-column prop="note" :label="t('message.bubu.workspaces.colNote')" min-width="160" show-overflow-tooltip />
				<el-table-column v-if="canManageSelectedWorkspace" :label="t('message.bubu.workspaces.colActions')" width="120">
					<template #default="{ row }">
						<el-button link type="primary" :disabled="!canWriteGrants" @click.stop="openEditGrant(row)">
							{{ t('message.bubu.domain.actions.edit') }}
						</el-button>
						<el-button link type="danger" :disabled="!canWriteGrants" @click.stop="deleteGrant(row)">
							{{ t('message.bubu.domain.actions.delete') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>
		</div>

		<div class="tab-bar tab-bar-between" style="margin-top: 16px">
			<div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
				<span class="section-sub-title">{{ t('message.bubu.workspaces.directMembersTitle') }}</span>
				<TableSearchInput
					:model-value="search"
					size="small"
					:placeholder="t('message.bubu.workspaces.searchMembersPlaceholder')"
					width="230px"
					@update:model-value="(v) => emit('update:search', v)"
					@search="emit('fetch', true)"
				/>
			</div>
			<div v-if="canManageSelectedWorkspace" style="display: flex; gap: 8px">
				<el-button type="primary" size="small" :disabled="!selectedId" @click="openAddMemberDialog">
					{{ t('message.bubu.workspaces.inviteUserBtn') }}
				</el-button>
				<el-button size="small" :disabled="!selectedId" @click="openBatchImportDialog">
					{{ t('message.bubu.workspaces.batchImportBtn') }}
				</el-button>
			</div>
		</div>
		<el-table
			:data="members"
			border
			:row-class-name="() => (canManageSelectedWorkspace ? 'dblclick-row' : '')"
			@row-dblclick="(row: WorkspaceMemberItem) => canManageSelectedWorkspace && openEditMember(row)"
		>
			<el-table-column :label="t('message.bubu.workspaces.colUser')" min-width="180">
				<template #default="{ row }">
					{{ row.user_info.name || row.user_info.username }} ({{ row.user_info.username }})
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.workspaces.colDeptAndRoles')" min-width="190">
				<template #default="{ row }">
					<span v-if="row.user_info.dept_name" style="margin-right: 6px">{{ row.user_info.dept_name }}</span>
					<el-tag
						v-for="rn in row.user_info.role_names || []"
						:key="rn"
						size="small"
						effect="plain"
						style="margin-right: 4px"
					>
						{{ rn }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.workspaces.colWorkspaceRole')" width="120">
				<template #default="{ row }">
					<el-tag size="small">{{ roleLabelMap[row.role_code] || row.role_code }}</el-tag>
				</template>
			</el-table-column>
			<el-table-column prop="joined_at" :label="t('message.bubu.workspaces.colJoinedAt')" width="170" />
			<el-table-column v-if="canManageSelectedWorkspace" :label="t('message.bubu.workspaces.colActions')" width="140">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openEditMember(row)">
						{{ t('message.bubu.workspaces.changeRoleBtn') }}
					</el-button>
					<el-button link type="danger" @click.stop="removeMember(row)">
						{{ t('message.bubu.domain.actions.remove') }}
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

		<el-dialog v-model="batchImportVisible" :title="t('message.bubu.workspaces.batchImportTitle')" width="500px">
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.workspaces.fieldImportDepts')">
					<el-select
						v-model="batchImportForm.dept_ids"
						multiple
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.workspaces.importDeptsPlaceholder')"
					>
						<el-option
							v-for="d in orgDepts"
							:key="d.id"
							:label="t('message.bubu.workspaces.optionDeptCount', { name: d.full_name, count: d.user_count })"
							:value="d.id"
						/>
					</el-select>
					<div class="field-help">{{ t('message.bubu.workspaces.importDeptsHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.fieldImportRoles')">
					<el-select
						v-model="batchImportForm.role_ids"
						multiple
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.workspaces.importRolesPlaceholder')"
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
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.fieldGrantWsRole')" required>
					<el-select v-model="batchImportForm.role_code" style="width: 100%">
						<el-option :label="t('message.bubu.workspaces.roleFullAdmin')" value="admin" />
						<el-option :label="t('message.bubu.workspaces.roleFullMember')" value="member" />
						<el-option :label="t('message.bubu.workspaces.roleFullViewer')" value="viewer" />
					</el-select>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="batchImportVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitBatchImport">
					{{ t('message.bubu.workspaces.startBatchImportBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<el-dialog v-model="memberDialogVisible" :title="t('message.bubu.workspaces.editMemberTitle')" width="420px">
			<el-form label-width="112px" v-if="editingMember">
				<el-form-item :label="t('message.bubu.workspaces.fieldMember')">
					<span>{{ editingMember.user_info.name || editingMember.user_info.username }} ({{ editingMember.user_info.username }})</span>
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.colWorkspaceRole')" required>
					<el-select v-model="memberRole" style="width: 100%">
						<el-option
							v-for="r in workspaceRoleOptions"
							:key="r.value"
							:label="r.label"
							:value="r.value"
						/>
					</el-select>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="memberDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitMemberRole">{{ t('message.bubu.domain.actions.save') }}</el-button>
			</template>
		</el-dialog>

		<el-dialog v-model="addMemberVisible" :title="t('message.bubu.workspaces.inviteMemberTitle')" width="460px">
			<el-form label-width="112px">
				<el-form-item :label="t('message.bubu.workspaces.fieldSelectUser')" required>
					<el-select
						v-model="addMemberForm.user_id"
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.workspaces.selectUserPlaceholder')"
					>
						<el-option
							v-for="u in availableUsers"
							:key="u.id"
							:label="`${u.name || u.username} (${u.username})`"
							:value="u.id"
						/>
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.colWorkspaceRole')" required>
					<el-select v-model="addMemberForm.role_code" style="width: 100%">
						<el-option
							v-for="r in workspaceRoleOptions"
							:key="r.value"
							:label="r.label"
							:value="r.value"
						/>
					</el-select>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="addMemberVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitAddMember">{{ t('message.bubu.workspaces.confirmAddBtn') }}</el-button>
			</template>
		</el-dialog>

		<el-dialog
			v-model="grantDialogVisible"
			:title="
				editingGrantIndex !== null
					? t('message.bubu.workspaces.editGrantTitle')
					: t('message.bubu.workspaces.createGrantTitle')
			"
			width="480px"
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.workspaces.fieldGrantSubjectType')" required>
					<el-radio-group
						v-model="grantForm.subject_type"
						@change="
							() => {
								grantForm.subject_id =
									grantForm.subject_type === 'role'
										? orgRoles[0]?.id ?? null
										: orgDepts[0]?.id ?? null;
							}
						"
					>
						<el-radio-button value="role">{{ t('message.bubu.workspaces.bySystemRole') }}</el-radio-button>
						<el-radio-button value="dept">{{ t('message.bubu.workspaces.bySystemDept') }}</el-radio-button>
					</el-radio-group>
				</el-form-item>
				<el-form-item v-if="grantForm.subject_type === 'role'" :label="t('message.bubu.workspaces.fieldSelectRbacRole')" required>
					<el-select
						v-model="grantForm.subject_id"
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.workspaces.selectGrantRolePlaceholder')"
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
				</el-form-item>
				<template v-else>
					<el-form-item :label="t('message.bubu.workspaces.fieldSelectDept')" required>
						<el-select
							v-model="grantForm.subject_id"
							filterable
							style="width: 100%"
							:placeholder="t('message.bubu.workspaces.importDeptsPlaceholder')"
						>
							<el-option
								v-for="d in orgDepts"
								:key="d.id"
								:label="t('message.bubu.workspaces.optionDeptCount', { name: d.full_name, count: d.user_count })"
								:value="d.id"
							/>
						</el-select>
					</el-form-item>
					<el-form-item :label="t('message.bubu.workspaces.fieldIncludeChildren')">
						<el-switch v-model="grantForm.include_children" />
					</el-form-item>
				</template>
				<el-form-item :label="t('message.bubu.workspaces.fieldAutoGrantRole')" required>
					<el-select v-model="grantForm.role_code" style="width: 100%">
						<el-option :label="t('message.bubu.workspaces.grantRoleViewerOpt')" value="viewer" />
						<el-option :label="t('message.bubu.workspaces.grantRoleMemberOpt')" value="member" />
						<el-option :label="t('message.bubu.workspaces.grantRoleAdminOpt')" value="admin" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.fieldGrantNote')">
					<el-input v-model="grantForm.note" :placeholder="t('message.bubu.workspaces.grantNotePlaceholder')" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="grantDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitGrant">{{ t('message.bubu.workspaces.saveGrantBtn') }}</el-button>
			</template>
		</el-dialog>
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
.section-sub-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	line-height: 1.45;
	margin-top: 4px;
}
.muted-key {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-left: 6px;
}
.grants-section {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 12px 14px;
	background: var(--ah-surface-subtle, #fafbfc);
}
.grants-header {
	display: flex;
	align-items: flex-start;
	justify-content: space-between;
	gap: 12px;
	margin-bottom: 10px;
}
.grants-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.grants-desc {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 2px;
}
</style>
