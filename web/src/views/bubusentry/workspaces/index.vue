<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	workspaceApi,
	type OrgDeptItem,
	type OrgRoleItem,
	type OrgUserItem,
	type TeamItem,
	type WorkspaceItem,
	type WorkspaceMemberItem,
	type WorkspaceRbacGrantItem,
	type WorkspaceRoleCode,
} from '/@/api/bubusentry/workspace';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import WorkspaceTeamsTab from './WorkspaceTeamsTab.vue';
import WorkspaceMembersTab from './WorkspaceMembersTab.vue';
import WorkspaceRbacTab from './WorkspaceRbacTab.vue';
import WorkspacePolicyTab from './WorkspacePolicyTab.vue';

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();

const loading = ref(false);
const workspaces = ref<WorkspaceItem[]>([]);
const selectedId = ref<number | null>(null);
let workspaceScopeGen = 0;
let membersFetchSeq = 0;
let teamsFetchSeq = 0;
let orgFetchSeq = 0;
let grantsFetchSeq = 0;

const members = ref<WorkspaceMemberItem[]>([]);
const membersTotal = ref(0);
const membersPage = ref(1);
const membersPageSize = ref(20);
const membersSearch = ref('');
const teams = ref<TeamItem[]>([]);
const teamsTotal = ref(0);
const teamsPage = ref(1);
const teamsPageSize = ref(20);
const teamsSearch = ref('');
const orgDepts = ref<OrgDeptItem[]>([]);
const orgRoles = ref<OrgRoleItem[]>([]);
const orgUsers = ref<OrgUserItem[]>([]);
const rbacGrants = ref<WorkspaceRbacGrantItem[]>([]);
const rbacGrantsLoading = ref(false);
const rbacGrantsLoadedWorkspaceId = ref<number | null>(null);

const activeTab = useRouteTab<'teams' | 'members' | 'rbac' | 'policy'>('teams', [
	'teams',
	'members',
	'rbac',
	'policy',
]);

const teamsTabRef = ref<InstanceType<typeof WorkspaceTeamsTab> | null>(null);
const membersTabRef = ref<InstanceType<typeof WorkspaceMembersTab> | null>(null);
const rbacTabRef = ref<InstanceType<typeof WorkspaceRbacTab> | null>(null);
const policyTabRef = ref<InstanceType<typeof WorkspacePolicyTab> | null>(null);

const wsDialogVisible = ref(false);
const editingWsId = ref<number | null>(null);
const wsForm = reactive({
	name: '',
	slug: '',
	status: 'active' as 'active' | 'disabled',
	description: '',
});

function getWorkspaceScopeGen(): number {
	return workspaceScopeGen;
}

function invalidateSelectedWorkspaceState(nextSelectedId: number | null) {
	workspaceScopeGen += 1;
	membersFetchSeq += 1;
	teamsFetchSeq += 1;
	orgFetchSeq += 1;
	grantsFetchSeq += 1;
	selectedId.value = nextSelectedId;
	members.value = [];
	membersTotal.value = 0;
	teams.value = [];
	teamsTotal.value = 0;
	orgDepts.value = [];
	orgRoles.value = [];
	orgUsers.value = [];
	rbacGrants.value = [];
	rbacGrantsLoading.value = false;
	rbacGrantsLoadedWorkspaceId.value = null;
	teamsTabRef.value?.resetWorkspaceState?.();
	membersTabRef.value?.resetWorkspaceState?.();
	rbacTabRef.value?.resetWorkspaceState?.();
	policyTabRef.value?.resetWorkspaceState?.();
}

function canManageWs(ws: WorkspaceItem | null | undefined): boolean {
	if (!ws) return false;
	if (workspaceStore.isPlatformSuperuser) return true;
	return ws.my_role === 'owner' || ws.my_role === 'admin';
}

const selectedWorkspace = computed(
	() => workspaces.value.find((w) => w.id === selectedId.value) ?? null
);
const canManageSelectedWorkspace = computed(() => canManageWs(selectedWorkspace.value));
const canCreateWorkspace = computed(() => workspaceStore.isPlatformSuperuser);

const workspaceRoleOptions = computed<Array<{ value: WorkspaceRoleCode; label: string }>>(() => [
	{ value: 'owner', label: t('message.bubu.workspaces.roleFullOwner') },
	{ value: 'admin', label: t('message.bubu.workspaces.roleFullAdmin') },
	{ value: 'member', label: t('message.bubu.workspaces.roleFullMember') },
	{ value: 'viewer', label: t('message.bubu.workspaces.roleFullViewer') },
]);

const roleLabelMap = computed<Record<string, string>>(() => ({
	owner: t('message.bubu.workspaces.roleShortOwner'),
	admin: t('message.bubu.workspaces.roleShortAdmin'),
	member: t('message.bubu.workspaces.roleShortMember'),
	viewer: t('message.bubu.workspaces.roleShortViewer'),
}));

function isScopeCurrent(wsId: number, scopeGen: number): boolean {
	return scopeGen === workspaceScopeGen && selectedId.value === wsId;
}

async function fetchMembers(resetPage = false) {
	const wsId = selectedId.value;
	if (!wsId) return;
	const scopeGen = workspaceScopeGen;
	const seq = ++membersFetchSeq;
	if (resetPage) membersPage.value = 1;
	const params: Record<string, any> = {
		page: membersPage.value,
		page_size: membersPageSize.value,
	};
	if (membersSearch.value.trim()) params.search = membersSearch.value.trim();
	const mRes = await workspaceApi.listMembers(wsId, params);
	if (!isScopeCurrent(wsId, scopeGen) || seq !== membersFetchSeq) return;
	members.value = mRes.results || [];
	membersTotal.value = mRes.count || 0;
}

async function fetchTeams(resetPage = false) {
	const wsId = selectedId.value;
	if (!wsId) return;
	const scopeGen = workspaceScopeGen;
	const seq = ++teamsFetchSeq;
	if (resetPage) teamsPage.value = 1;
	const params: Record<string, any> = {
		page: teamsPage.value,
		page_size: teamsPageSize.value,
	};
	if (teamsSearch.value.trim()) params.search = teamsSearch.value.trim();
	const tRes = await workspaceApi.listTeams(wsId, params);
	if (!isScopeCurrent(wsId, scopeGen) || seq !== teamsFetchSeq) return;
	teams.value = tRes.results || [];
	teamsTotal.value = tRes.count || 0;
}

async function fetchRbacGrants(wsId: number, expectedScopeGen?: number) {
	const scopeGen = expectedScopeGen ?? workspaceScopeGen;
	const seq = ++grantsFetchSeq;
	rbacGrantsLoading.value = true;
	rbacGrantsLoadedWorkspaceId.value = null;
	try {
		const res = await workspaceApi.getRbacGrants(wsId);
		if (!isScopeCurrent(wsId, scopeGen) || seq !== grantsFetchSeq) return;
		const respWsId = (res as any)?.workspace_id;
		if (respWsId !== undefined && respWsId !== null && Number(respWsId) !== wsId) return;
		rbacGrants.value = res.grants || [];
		rbacGrantsLoadedWorkspaceId.value = wsId;
	} finally {
		if (seq === grantsFetchSeq) rbacGrantsLoading.value = false;
	}
}

async function refreshOrgDirectoryCounts() {
	const wsId = selectedId.value;
	if (!wsId) return;
	const scopeGen = workspaceScopeGen;
	const seq = ++orgFetchSeq;
	const orgRes = await workspaceApi.orgDirectory(wsId);
	if (!isScopeCurrent(wsId, scopeGen) || seq !== orgFetchSeq) return;
	orgDepts.value = orgRes.depts || [];
	orgRoles.value = orgRes.roles || [];
	orgUsers.value = orgRes.users || [];
}

async function selectWorkspace(id: number) {
	invalidateSelectedWorkspaceState(id);
	const scopeGen = workspaceScopeGen;
	const mSeq = ++membersFetchSeq;
	const tSeq = ++teamsFetchSeq;
	const oSeq = ++orgFetchSeq;
	membersPage.value = 1;
	teamsPage.value = 1;
	workspaceStore.setActiveWorkspace(id);

	const results = await Promise.allSettled([
		workspaceApi.listMembers(id, { page: 1, page_size: membersPageSize.value }),
		workspaceApi.listTeams(id, { page: 1, page_size: teamsPageSize.value }),
		workspaceApi.orgDirectory(id),
		policyTabRef.value?.fetchAlertPolicy(id, scopeGen) ?? Promise.resolve(),
		fetchRbacGrants(id, scopeGen),
	]);

	if (!isScopeCurrent(id, scopeGen)) return;

	const [mOutcome, tOutcome, orgOutcome] = results;
	if (mOutcome.status === 'fulfilled' && mSeq === membersFetchSeq) {
		members.value = mOutcome.value.results || [];
		membersTotal.value = mOutcome.value.count || 0;
	}
	if (tOutcome.status === 'fulfilled' && tSeq === teamsFetchSeq) {
		teams.value = tOutcome.value.results || [];
		teamsTotal.value = tOutcome.value.count || 0;
	}
	if (orgOutcome.status === 'fulfilled' && oSeq === orgFetchSeq) {
		orgDepts.value = orgOutcome.value.depts || [];
		orgRoles.value = orgOutcome.value.roles || [];
		orgUsers.value = orgOutcome.value.users || [];
	}

	const firstRejected = results.find((r): r is PromiseRejectedResult => r.status === 'rejected');
	if (firstRejected) {
		throw firstRejected.reason;
	}
}

async function loadWorkspaces() {
	loading.value = true;
	const prevSelectedId = selectedId.value;
	try {
		const res = await workspaceApi.list();
		workspaces.value = res.results || [];
		if (prevSelectedId !== null) {
			if (!workspaces.value.some((w) => w.id === prevSelectedId)) {
				invalidateSelectedWorkspaceState(null);
			}
		} else if (workspaceStore.revokedSelection) {
			invalidateSelectedWorkspaceState(null);
		} else if (workspaces.value.length > 0) {
			const preferred =
				workspaceStore.activeWorkspaceId &&
				workspaces.value.some((w) => w.id === workspaceStore.activeWorkspaceId)
					? workspaceStore.activeWorkspaceId
					: workspaces.value[0].id;
			await selectWorkspace(preferred);
		} else {
			invalidateSelectedWorkspaceState(null);
		}
	} finally {
		loading.value = false;
	}
}

async function refreshWorkspaceAndList() {
	const currentId = selectedId.value;
	if (currentId) await selectWorkspace(currentId);
	await loadWorkspaces();
}

function handleUpdateRbacGrants(nextGrants: WorkspaceRbacGrantItem[], wsId?: number, scopeGen?: number) {
	if (wsId !== undefined && scopeGen !== undefined && !isScopeCurrent(wsId, scopeGen)) return;
	rbacGrants.value = nextGrants;
	if (wsId !== undefined && selectedId.value === wsId) {
		rbacGrantsLoadedWorkspaceId.value = wsId;
	}
}

function openCreateWorkspace() {
	editingWsId.value = null;
	wsForm.name = '';
	wsForm.slug = '';
	wsForm.status = 'active';
	wsForm.description = '';
	wsDialogVisible.value = true;
}

function openEditWorkspace(ws: WorkspaceItem) {
	editingWsId.value = ws.id;
	wsForm.name = ws.name;
	wsForm.slug = ws.slug;
	wsForm.status = ws.status || 'active';
	wsForm.description = ws.description || '';
	wsDialogVisible.value = true;
}

async function submitWorkspace() {
	if (!wsForm.name.trim() || !wsForm.slug.trim()) {
		ElMessage.warning(t('message.bubu.workspaces.wsNameSlugRequired'));
		return;
	}
	const payload = {
		name: wsForm.name.trim(),
		slug: wsForm.slug.trim(),
		status: wsForm.status,
		description: wsForm.description.trim(),
	};
	if (editingWsId.value) {
		await workspaceApi.update(editingWsId.value, payload);
		wsDialogVisible.value = false;
		ElMessage.success(t('message.bubu.workspaces.wsUpdated'));
		await workspaceStore.fetchPermissions();
		await loadWorkspaces();
		if (selectedId.value) await selectWorkspace(selectedId.value);
	} else {
		const created = await workspaceApi.create(payload);
		wsDialogVisible.value = false;
		ElMessage.success(t('message.bubu.workspaces.wsCreated'));
		await workspaceStore.fetchPermissions();
		await loadWorkspaces();
		await selectWorkspace(created.id);
	}
}

async function deleteWorkspace(ws: WorkspaceItem) {
	await ElMessageBox.confirm(
		t('message.bubu.workspaces.wsDeleteConfirm', { name: ws.name }),
		t('message.bubu.workspaces.wsDeleteTitle'),
		{ type: 'warning' }
	);
	await workspaceApi.remove(ws.id);
	if (selectedId.value === ws.id) invalidateSelectedWorkspaceState(null);
	ElMessage.success(t('message.bubu.workspaces.wsDeleted'));
	await workspaceStore.fetchPermissions();
	await loadWorkspaces();
}

watch(
	() => workspaceStore.revokedSelection,
	(revoked) => {
		if (revoked) invalidateSelectedWorkspaceState(null);
	}
);

onMounted(async () => {
	if (!workspaceStore.loaded) {
		await workspaceStore.fetchPermissions();
	}
	await loadWorkspaces();
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.workspaces.pageTitle') }}</h2>
				<p class="page-desc">{{ t('message.bubu.workspaces.pageDesc') }}</p>
			</div>
			<el-button v-if="canCreateWorkspace" type="primary" @click="openCreateWorkspace">
				{{ t('message.bubu.workspaces.newWorkspaceBtn') }}
			</el-button>
		</header>

		<div class="split-layout">
			<aside class="ws-rail" v-loading="loading">
				<div class="rail-header">
					{{ t('message.bubu.workspaces.allWorkspacesHeader', { count: workspaces.length }) }}
				</div>
				<div
					v-for="ws in workspaces"
					:key="ws.id"
					class="ws-item"
					:class="{ active: ws.id === selectedId }"
					:title="canManageWs(ws) ? t('message.bubu.workspaces.dblClickEditWsTitle') : ws.name"
					@click="selectWorkspace(ws.id)"
					@dblclick="canManageWs(ws) && openEditWorkspace(ws)"
				>
					<div class="ws-item-top">
						<span class="ws-name">{{ ws.name }}</span>
						<el-tag size="small" effect="plain">{{ roleLabelMap[ws.my_role || 'viewer'] }}</el-tag>
					</div>
					<div class="ws-slug">{{ ws.slug }}</div>
					<div class="ws-footer">
						<span class="ws-stats">
							{{ t('message.bubu.workspaces.wsStats', { teams: ws.team_count, members: ws.member_count }) }}
						</span>
						<span v-if="canManageWs(ws)" class="ws-actions" @click.stop>
							<el-button link type="primary" size="small" @click="openEditWorkspace(ws)">
								{{ t('message.bubu.domain.actions.edit') }}
							</el-button>
							<el-button link type="danger" size="small" @click="deleteWorkspace(ws)">
								{{ t('message.bubu.domain.actions.delete') }}
							</el-button>
						</span>
					</div>
				</div>
			</aside>

			<main class="ws-detail">
				<el-tabs v-model="activeTab">
					<el-tab-pane :label="t('message.bubu.workspaces.tabTeams')" name="teams">
						<WorkspaceTeamsTab
							ref="teamsTabRef"
							v-model:page="teamsPage"
							v-model:page-size="teamsPageSize"
							v-model:search="teamsSearch"
							:selected-id="selectedId"
							:get-scope-gen="getWorkspaceScopeGen"
							:teams="teams"
							:total="teamsTotal"
							:org-depts="orgDepts"
							:org-roles="orgRoles"
							:org-users="orgUsers"
							:can-manage-selected-workspace="canManageSelectedWorkspace"
							@fetch="fetchTeams"
							@refresh-workspace="() => selectedId && selectWorkspace(selectedId)"
							@refresh-all="refreshWorkspaceAndList"
						/>
					</el-tab-pane>

					<el-tab-pane :label="t('message.bubu.workspaces.tabMembers')" name="members">
						<WorkspaceMembersTab
							ref="membersTabRef"
							v-model:page="membersPage"
							v-model:page-size="membersPageSize"
							v-model:search="membersSearch"
							:selected-id="selectedId"
							:get-scope-gen="getWorkspaceScopeGen"
							:members="members"
							:total="membersTotal"
							:rbac-grants="rbacGrants"
							:rbac-grants-loading="rbacGrantsLoading"
							:rbac-grants-loaded-workspace-id="rbacGrantsLoadedWorkspaceId"
							:org-depts="orgDepts"
							:org-roles="orgRoles"
							:role-label-map="roleLabelMap"
							:workspace-role-options="workspaceRoleOptions"
							:can-manage-selected-workspace="canManageSelectedWorkspace"
							@update:rbac-grants="handleUpdateRbacGrants"
							@fetch="fetchMembers"
							@refresh-workspace="() => selectedId && selectWorkspace(selectedId)"
							@refresh-all="refreshWorkspaceAndList"
						/>
					</el-tab-pane>

					<el-tab-pane :label="t('message.bubu.workspaces.tabRbac')" name="rbac">
						<WorkspaceRbacTab
							ref="rbacTabRef"
							:selected-id="selectedId"
							:get-scope-gen="getWorkspaceScopeGen"
							:org-depts="orgDepts"
							:org-roles="orgRoles"
							:org-users="orgUsers"
							:rbac-grants="rbacGrants"
							:role-label-map="roleLabelMap"
							:can-manage-selected-workspace="canManageSelectedWorkspace"
							@go-teams="activeTab = 'teams'"
							@open-create-grant="membersTabRef?.openCreateGrant()"
							@refresh-org-directory="refreshOrgDirectoryCounts"
						/>
					</el-tab-pane>

					<el-tab-pane :label="t('message.bubu.workspaces.tabPolicy')" name="policy">
						<WorkspacePolicyTab
							ref="policyTabRef"
							:selected-id="selectedId"
							:get-scope-gen="getWorkspaceScopeGen"
							:org-roles="orgRoles"
							:workspace-role-options="workspaceRoleOptions"
						/>
					</el-tab-pane>
				</el-tabs>
			</main>
		</div>

		<el-dialog
			v-model="wsDialogVisible"
			:title="editingWsId ? t('message.bubu.workspaces.wsEditTitle') : t('message.bubu.workspaces.wsCreateTitle')"
			width="460px"
		>
			<el-form label-width="112px">
				<el-form-item :label="t('message.bubu.workspaces.fieldWsName')" required>
					<el-input v-model="wsForm.name" :placeholder="t('message.bubu.workspaces.wsNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.fieldWsSlug')" required>
					<el-input v-model="wsForm.slug" :placeholder="t('message.bubu.workspaces.wsSlugPlaceholder')" />
				</el-form-item>
				<el-form-item v-if="editingWsId" :label="t('message.bubu.workspaces.fieldWsStatus')">
					<el-radio-group v-model="wsForm.status">
						<el-radio value="active">{{ t('message.bubu.domain.actions.enable') }}</el-radio>
						<el-radio value="disabled">{{ t('message.bubu.domain.actions.disable') }}</el-radio>
					</el-radio-group>
				</el-form-item>
				<el-form-item :label="t('message.bubu.workspaces.fieldWsDesc')">
					<el-input v-model="wsForm.description" type="textarea" :rows="2" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="wsDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitWorkspace">
					{{ editingWsId ? t('message.bubu.workspaces.saveChangesBtn') : t('message.bubu.domain.actions.create') }}
				</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.bubusentry-page {
	padding: 20px;
	background: var(--ah-bg, #f6f7f9);
	min-height: calc(100vh - 84px);
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	margin-bottom: 16px;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #6b7280);
}
.split-layout {
	display: grid;
	grid-template-columns: 300px minmax(0, 1fr);
	gap: 16px;
	> * {
		min-width: 0;
	}
}
.ws-rail {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: 6px;
	padding: 12px;
}
.rail-header {
	font-size: 12px;
	font-weight: 600;
	color: var(--ah-ink-muted, #6b7280);
	margin-bottom: 10px;
}
.ws-item {
	padding: 10px 12px;
	border-radius: 6px;
	border: 1px solid transparent;
	cursor: pointer;
	margin-bottom: 6px;
	&:hover {
		background: var(--ah-surface-subtle, #f9fafb);
	}
	&.active {
		background: var(--ah-tint-info-bg, #eff6ff);
		border-color: var(--ah-tint-info-border, #93c5fd);
	}
}
.ws-item-top {
	display: flex;
	justify-content: space-between;
	align-items: center;
}
.ws-name {
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	font-size: 14px;
}
.ws-slug {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 2px;
}
.ws-footer {
	display: flex;
	align-items: center;
	justify-content: space-between;
	margin-top: 6px;
}
.ws-stats {
	font-size: 12px;
	color: var(--ah-ink-secondary, #4b5563);
}
.ws-actions {
	display: inline-flex;
	gap: 4px;
}
.ws-detail {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: 6px;
	padding: 16px;
}
</style>
