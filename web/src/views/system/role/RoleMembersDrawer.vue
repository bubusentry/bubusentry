<script setup lang="ts">
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import * as roleApi from './api';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

const emit = defineEmits<{
	(e: 'changed'): void;
}>();

const { t } = useI18n();

// Role Members Drawer
const drawerVisible = ref(false);
const currentRole = ref<Record<string, any> | null>(null);
const membersLoading = ref(false);
const memberRows = ref<Array<Record<string, any>>>([]);
const memberTotal = ref(0);
const memberPage = ref(1);
const memberPageSize = ref(20);
const memberSearch = ref('');
const selectedMemberIds = ref<number[]>([]);

// Cohesive Add Members Sub-Dialog
const addMemberDialogVisible = ref(false);
const candidatesLoading = ref(false);
const candidateRows = ref<Array<Record<string, any>>>([]);
const candidateTotal = ref(0);
const candidatePage = ref(1);
const candidatePageSize = ref(20);
const candidateSearch = ref('');
const selectedCandidateIds = ref<number[]>([]);
const addingMembers = ref(false);

let drawerScopeGen = 0;
let membersFetchGen = 0;
let candidateSessionGen = 0;

function invalidateCandidateSession() {
	candidateSessionGen += 1;
	candidatesLoading.value = false;
	addingMembers.value = false;
	candidateRows.value = [];
	candidateTotal.value = 0;
	selectedCandidateIds.value = [];
}

function invalidateDrawerScope() {
	drawerScopeGen += 1;
	membersFetchGen += 1;
	membersLoading.value = false;
	memberRows.value = [];
	memberTotal.value = 0;
	selectedMemberIds.value = [];
	addMemberDialogVisible.value = false;
	invalidateCandidateSession();
}

watch(
	drawerVisible,
	(val) => {
		if (!val) {
			invalidateDrawerScope();
			currentRole.value = null;
		}
	},
	{ flush: 'sync' }
);

watch(
	addMemberDialogVisible,
	(val) => {
		if (!val) {
			invalidateCandidateSession();
		}
	},
	{ flush: 'sync' }
);

function open(row: Record<string, any>) {
	invalidateDrawerScope();
	currentRole.value = { ...row };
	memberSearch.value = '';
	memberPage.value = 1;
	selectedMemberIds.value = [];
	drawerVisible.value = true;
	fetchRoleMembers();
}

function close() {
	drawerVisible.value = false;
}

async function fetchRoleMembers() {
	if (!currentRole.value) return;
	const myScope = drawerScopeGen;
	membersFetchGen += 1;
	const myFetch = membersFetchGen;
	const roleId = Number(currentRole.value.id);
	membersLoading.value = true;
	try {
		const res: any = await roleApi.getRoleUsers({
			role_id: roleId,
			authorized: 1,
			name: memberSearch.value.trim() || undefined,
			page: memberPage.value,
			limit: memberPageSize.value,
		});
		if (myScope !== drawerScopeGen || myFetch !== membersFetchGen) return;
		memberRows.value = Array.isArray(res?.data) ? res.data : [];
		memberTotal.value = Number(res?.total ?? memberRows.value.length);
	} finally {
		if (myScope === drawerScopeGen && myFetch === membersFetchGen) {
			membersLoading.value = false;
		}
	}
}

async function handleRemoveMembers(ids: number[]) {
	if (!currentRole.value || ids.length === 0) return;
	const myScope = drawerScopeGen;
	const roleId = Number(currentRole.value.id);
	const snapshotIds = [...ids];
	try {
		await ElMessageBox.confirm(
			t('message.bubu.sysRoleUser.searchUsers.batchDeleteConfirm', { count: snapshotIds.length }),
			t('message.bubu.common.tip'),
			{ type: 'warning' }
		);
		if (myScope !== drawerScopeGen || !currentRole.value || Number(currentRole.value.id) !== roleId) return;
		await roleApi.removeRoleUsers(roleId, snapshotIds);
		if (myScope === drawerScopeGen) {
			ElMessage.success(t('message.bubu.systemAdmin.role.memberRemovedMsg'));
			selectedMemberIds.value = [];
			fetchRoleMembers();
		}
		emit('changed');
	} catch {
		// cancelled
	}
}

function openAddMembersDialog() {
	if (!currentRole.value) return;
	invalidateCandidateSession();
	candidateSearch.value = '';
	candidatePage.value = 1;
	selectedCandidateIds.value = [];
	addMemberDialogVisible.value = true;
	fetchCandidateUsers();
}

async function fetchCandidateUsers() {
	if (!currentRole.value) return;
	const myScope = drawerScopeGen;
	const myCand = candidateSessionGen;
	const roleId = Number(currentRole.value.id);
	candidatesLoading.value = true;
	try {
		const res: any = await roleApi.getRoleUsers({
			role_id: roleId,
			authorized: 0,
			name: candidateSearch.value.trim() || undefined,
			page: candidatePage.value,
			limit: candidatePageSize.value,
		});
		if (myScope !== drawerScopeGen || myCand !== candidateSessionGen) return;
		candidateRows.value = Array.isArray(res?.data) ? res.data : [];
		candidateTotal.value = Number(res?.total ?? candidateRows.value.length);
	} finally {
		if (myScope === drawerScopeGen && myCand === candidateSessionGen) {
			candidatesLoading.value = false;
		}
	}
}

async function confirmAddMembers() {
	if (!currentRole.value || selectedCandidateIds.value.length === 0) {
		ElMessage.warning(t('message.bubu.sysRoleUser.searchUsers.selectUserFirst'));
		return;
	}
	const myScope = drawerScopeGen;
	const myCand = candidateSessionGen;
	const roleId = Number(currentRole.value.id);
	const snapshotIds = [...selectedCandidateIds.value];
	addingMembers.value = true;
	try {
		await roleApi.addRoleUsers(roleId, snapshotIds);
		if (myScope === drawerScopeGen && myCand === candidateSessionGen) {
			ElMessage.success(t('message.bubu.systemAdmin.role.memberAddedMsg'));
			addMemberDialogVisible.value = false;
			fetchRoleMembers();
		}
		emit('changed');
	} finally {
		if (myScope === drawerScopeGen && myCand === candidateSessionGen) {
			addingMembers.value = false;
		}
	}
}

defineExpose({ open, close });
</script>

<template>
	<el-drawer
		v-model="drawerVisible"
		:title="t('message.bubu.systemAdmin.role.membersDrawerTitle', { role: currentRole?.name || '' })"
		size="640px"
		append-to-body
	>
		<div class="role-drawer-body">
			<div class="sys-filter-bar">
				<TableSearchInput
					v-model="memberSearch"
					:placeholder="t('message.bubu.systemAdmin.role.searchUserPlaceholder')"
					width="220px"
					@search="() => { memberPage = 1; fetchRoleMembers(); }"
				/>
				<el-button type="primary" @click="openAddMembersDialog">
					{{ t('message.bubu.systemAdmin.role.addMembersBtn') }}
				</el-button>
				<el-button
					v-if="selectedMemberIds.length > 0"
					type="danger"
					plain
					@click="handleRemoveMembers(selectedMemberIds)"
				>
					{{ t('message.bubu.systemAdmin.role.removeMembersBtn') }} ({{ selectedMemberIds.length }})
				</el-button>
			</div>

			<el-table
				v-loading="membersLoading"
				:data="memberRows"
				row-key="id"
				@selection-change="(sel: any[]) => (selectedMemberIds = sel.map((u) => Number(u.id)))"
			>
				<el-table-column type="selection" width="44" />
				<el-table-column prop="name" :label="t('message.bubu.systemCrud.user.name')" min-width="140" />
				<el-table-column prop="dept__name" :label="t('message.bubu.sysRoleUser.common.department')" min-width="160">
					<template #default="{ row }">{{ row.dept__name || '—' }}</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.sysRoleUser.common.actions')" width="96">
					<template #default="{ row }">
						<el-button link type="danger" size="small" @click="handleRemoveMembers([Number(row.id)])">
							{{ t('message.bubu.systemAdmin.common.removeRow') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>

			<PaginationBar
				v-model:page="memberPage"
				v-model:page-size="memberPageSize"
				:total="memberTotal"
				small
				@change="fetchRoleMembers"
			/>
		</div>
	</el-drawer>

	<el-dialog
		v-model="addMemberDialogVisible"
		:title="t('message.bubu.systemAdmin.role.addMembersTitle', { role: currentRole?.name || '' })"
		width="580px"
		append-to-body
	>
		<div class="sys-filter-bar">
			<TableSearchInput
				v-model="candidateSearch"
				:placeholder="t('message.bubu.systemAdmin.role.searchUserPlaceholder')"
				width="240px"
				@search="() => { candidatePage = 1; fetchCandidateUsers(); }"
			/>
		</div>
		<el-table
			v-loading="candidatesLoading"
			:data="candidateRows"
			row-key="id"
			max-height="360"
			@selection-change="(sel: any[]) => (selectedCandidateIds = sel.map((u) => Number(u.id)))"
		>
			<el-table-column type="selection" width="44" />
			<el-table-column prop="name" :label="t('message.bubu.systemCrud.user.name')" min-width="150" />
			<el-table-column prop="dept__name" :label="t('message.bubu.sysRoleUser.common.department')" min-width="160">
				<template #default="{ row }">{{ row.dept__name || '—' }}</template>
			</el-table-column>
		</el-table>
		<PaginationBar
			v-model:page="candidatePage"
			v-model:page-size="candidatePageSize"
			:total="candidateTotal"
			small
			@change="fetchCandidateUsers"
		/>
		<template #footer>
			<el-button @click="addMemberDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="addingMembers" @click="confirmAddMembers">
				{{ t('message.bubu.domain.actions.confirm') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.sys-filter-bar {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
	padding-bottom: var(--ah-space-3, 12px);
	margin-bottom: var(--ah-space-3, 12px);
	border-bottom: 1px solid var(--ah-border-subtle, var(--el-border-color-lighter));
}

.role-drawer-body {
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-2, 8px);
}
</style>
