<script setup lang="ts" name="user">
import { computed, onDeactivated, onMounted, reactive, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox, type ElTree } from 'element-plus';
import XEUtils from 'xe-utils';
import * as userApi from './api';
import UserFormDialog, { type DeptTreeOption, type RoleOption } from './UserFormDialog.vue';
import UserResetPasswordDialog from './UserResetPasswordDialog.vue';
import UserImportDialog from './UserImportDialog.vue';
import UserImBindingsDialog from './UserImBindingsDialog.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { notificationApi, type IdentityProviderMeta } from '/@/api/bubusentry/oncall';
import { imIdentityProviderLabel, imIdentityProviderShortLabel } from '/@/utils/pluginI18n';
import {
	getActiveStatusOptions,
	getGenderLabel,
	getUserTypeLabel,
	getUserTypeOptions,
	getYesNoOptions,
} from '/@/utils/systemEnums';

const { t } = useI18n();
const router = useRouter();

// Department tree
const deptSearch = ref('');
const deptTreeRef = ref<InstanceType<typeof ElTree>>();
const flatDepts = ref<Array<Record<string, any>>>([]);
const deptTree = ref<DeptTreeOption[]>([]);
const selectedDeptId = ref<number | null>(null);

// Roles & Identity Providers
const roleOptions = ref<RoleOption[]>([]);
const identityProviders = ref<IdentityProviderMeta[]>([]);
const roleNameMap = computed(() => {
	const map: Record<number, string> = {};
	for (const r of roleOptions.value) map[r.id] = r.name;
	return map;
});
const deptNameMap = computed(() => {
	const map: Record<number, string> = {};
	for (const d of flatDepts.value) map[Number(d.id)] = String(d.name || '');
	return map;
});

// Table state
const loading = ref(false);
const rows = ref<Array<Record<string, any>>>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const selectedIds = ref<number[]>([]);
let usersFetchGen = 0;

const filters = reactive({
	search: '',
	is_active: '' as '' | boolean,
	user_type: '' as '' | number,
	is_superuser: '' as '' | boolean,
});

const statusOptions = computed(() => getActiveStatusOptions());
const userTypeOptions = computed(() => getUserTypeOptions());
const yesNoOptions = computed(() => getYesNoOptions());

// Create/Edit Dialog + Child Dialog Refs
const userDialogVisible = ref(false);
const editingUser = ref<Record<string, any> | null>(null);
const resetPwdDialogRef = ref<InstanceType<typeof UserResetPasswordDialog> | null>(null);
const importDialogRef = ref<InstanceType<typeof UserImportDialog> | null>(null);
const imBindingsDialogRef = ref<InstanceType<typeof UserImBindingsDialog> | null>(null);

watch(deptSearch, (val) => {
	deptTreeRef.value?.filter(val);
});

function filterDeptNode(value: string, data: Record<string, any>) {
	if (!value) return true;
	return String(data.name || '').toLowerCase().includes(value.toLowerCase());
}

async function fetchDepartments() {
	try {
		const res: any = await userApi.GetDept({});
		const list = Array.isArray(res?.data) ? res.data : [];
		flatDepts.value = list;
		deptTree.value = XEUtils.toArrayTree(
			list.map((d: any) => ({ ...d })),
			{ parentKey: 'parent', children: 'children' }
		) as DeptTreeOption[];
	} catch {
		flatDepts.value = [];
		deptTree.value = [];
	}
}

async function fetchRoles() {
	try {
		const res: any = await userApi.GetRoles({ limit: 999 });
		roleOptions.value = Array.isArray(res?.data) ? res.data : [];
	} catch {
		roleOptions.value = [];
	}
}

async function fetchIdentityProviders() {
	try {
		const res = await notificationApi.listIdentityProviders();
		identityProviders.value = res.results || [];
	} catch {
		identityProviders.value = [];
	}
}

async function fetchUsers() {
	usersFetchGen += 1;
	const myGen = usersFetchGen;
	loading.value = true;
	try {
		const params: Record<string, any> = {
			page: page.value,
			limit: pageSize.value,
		};
		if (filters.search.trim()) params.search = filters.search.trim();
		if (selectedDeptId.value) params.dept = selectedDeptId.value;
		if (filters.is_active !== '') params.is_active = filters.is_active;
		if (filters.user_type !== '') params.user_type = filters.user_type;
		if (filters.is_superuser !== '') params.is_superuser = filters.is_superuser;

		const res: any = await userApi.GetList(params);
		if (myGen !== usersFetchGen) return;
		rows.value = Array.isArray(res?.data) ? res.data : [];
		total.value = Number(res?.total ?? rows.value.length);
	} finally {
		if (myGen === usersFetchGen) loading.value = false;
	}
}

function handleDeptSelect(node: DeptTreeOption | null) {
	selectedDeptId.value = node ? Number(node.id) : null;
	page.value = 1;
	fetchUsers();
}

function handleSearch() {
	page.value = 1;
	fetchUsers();
}

function handleResetFilters() {
	filters.search = '';
	filters.is_active = '';
	filters.user_type = '';
	filters.is_superuser = '';
	selectedDeptId.value = null;
	deptTreeRef.value?.setCurrentKey(undefined);
	page.value = 1;
	fetchUsers();
}

function handleSelectionChange(selection: Array<Record<string, any>>) {
	selectedIds.value = selection.map((row) => Number(row.id));
}

function openCreateUser() {
	editingUser.value = null;
	userDialogVisible.value = true;
}

function openEditUser(row: Record<string, any>) {
	editingUser.value = { ...row };
	userDialogVisible.value = true;
}

async function toggleUserActive(row: Record<string, any>, nextVal: boolean) {
	const prev = !nextVal;
	try {
		await userApi.PatchObj(row.id, { is_active: nextVal });
		ElMessage.success(t('message.bubu.domain.feedback.updateSuccess'));
	} catch {
		row.is_active = prev;
	}
}

async function handleDeleteUser(row: Record<string, any>) {
	try {
		await ElMessageBox.confirm(
			t('message.bubu.systemCrud.user.deleteConfirm'),
			t('message.bubu.common.tip'),
			{ type: 'warning' }
		);
		await userApi.DelObj(row.id);
		ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
		fetchUsers();
	} catch {
		// cancelled or handled by interceptor
	}
}

async function handleBatchDelete() {
	if (selectedIds.value.length === 0) return;
	try {
		await ElMessageBox.confirm(
			t('message.bubu.systemAdmin.user.batchDeleteConfirm', { count: selectedIds.value.length }),
			t('message.bubu.common.tip'),
			{ type: 'warning' }
		);
		await userApi.MultipleDelete(selectedIds.value);
		ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
		selectedIds.value = [];
		fetchUsers();
	} catch {
		// cancelled
	}
}

async function handleResetDefaultPassword(row: Record<string, any>) {
	try {
		await ElMessageBox.confirm(
			`${t('message.bubu.systemCrud.user.resetPasswordConfirm', { username: row.username })}\n${t('message.bubu.systemAdmin.user.resetPwdNote')}`,
			t('message.bubu.systemCrud.user.resetPassword'),
			{ type: 'warning' }
		);
		await userApi.resetToDefaultPassword(row.id);
		ElMessage.success(t('message.bubu.systemCrud.user.resetPasswordSuccess'));
	} catch {
		// cancelled
	}
}

function openCustomPasswordDialog(row: Record<string, any>) {
	resetPwdDialogRef.value?.open(row);
}

function openImportDialog() {
	importDialogRef.value?.open();
}

function openImOverride(row: Record<string, any>) {
	imBindingsDialogRef.value?.open(row);
}

function handleExport() {
	const params: Record<string, any> = {};
	if (filters.search.trim()) params.search = filters.search.trim();
	if (selectedDeptId.value) params.dept = selectedDeptId.value;
	if (filters.is_active !== '') params.is_active = filters.is_active;
	if (filters.user_type !== '') params.user_type = filters.user_type;
	if (filters.is_superuser !== '') params.is_superuser = filters.is_superuser;
	userApi.exportData(params);
}

function getUserBoundIdentities(imBindings: Record<string, any> | null | undefined) {
	if (!imBindings || typeof imBindings !== 'object') return [];
	const extMap =
		imBindings.external_identities && typeof imBindings.external_identities === 'object'
			? imBindings.external_identities
			: {};
	const result: Array<{ provider: string; label: string; shortLabel: string; uid: string; accent_color?: string }> = [];
	const seen = new Set<string>();
	for (const prov of identityProviders.value) {
		const uid = String(extMap[prov.provider] ?? (prov.legacy_field ? imBindings[prov.legacy_field] : '') ?? '').trim();
		if (uid) {
			seen.add(prov.provider);
			const localizedLabel = imIdentityProviderLabel(prov.provider, prov.label);
			result.push({
				provider: prov.provider,
				label: localizedLabel,
				shortLabel: imIdentityProviderShortLabel(
					prov.provider,
					localizedLabel.replace(/\s*(OpenID\s*\/\s*)?UserID.*$/i, '').trim() || prov.provider
				),
				uid,
				accent_color: prov.accent_color,
			});
		}
	}
	for (const [k, v] of Object.entries(extMap)) {
		const uid = String(v || '').trim();
		if (uid && !seen.has(k)) {
			result.push({ provider: k, label: k, shortLabel: k, uid });
		}
	}
	return result;
}

function resolveUserRoles(row: Record<string, any>): string[] {
	if (Array.isArray(row.role_info) && row.role_info.length > 0) {
		return row.role_info.map((r: any) => String(r?.name || '')).filter(Boolean);
	}
	if (Array.isArray(row.role)) {
		return row.role.map((id: any) => roleNameMap.value[Number(id)] || '').filter(Boolean);
	}
	return [];
}

function resolveUserDeptName(row: Record<string, any>): string {
	if (row.dept_info?.dept_name) return row.dept_info.dept_name;
	if (row.dept && deptNameMap.value[Number(row.dept)]) return deptNameMap.value[Number(row.dept)];
	return t('message.bubu.systemCrud.user.deptUnassigned');
}

onMounted(() => {
	fetchDepartments();
	fetchRoles();
	fetchIdentityProviders();
	fetchUsers();
});

onDeactivated(() => {
	userDialogVisible.value = false;
	resetPwdDialogRef.value?.close();
	importDialogRef.value?.close();
	imBindingsDialogRef.value?.close();
});
</script>

<template>
	<div class="sys-page-shell">
		<div class="sys-split-layout">
			<!-- Left Department Filter Panel -->
			<aside class="sys-tree-panel">
				<div class="sys-panel-header">
					<span class="sys-panel-title">{{ t('message.bubu.sysRoleUser.userPage.deptListTitle') }}</span>
					<el-tooltip :content="t('message.bubu.sysRoleUser.userPage.deptHelpTip')" placement="right">
						<el-icon class="sys-help-icon"><ele-QuestionFilled /></el-icon>
					</el-tooltip>
				</div>
				<el-input
					v-model="deptSearch"
					:placeholder="t('message.bubu.sysRoleUser.userPage.deptSearchPlaceholder')"
					clearable
					class="sys-tree-search"
				/>
				<button
					type="button"
					class="sys-all-dept-btn"
					:class="{ 'is-active': selectedDeptId === null }"
					@click="handleDeptSelect(null)"
				>
					<el-icon><ele-OfficeBuilding /></el-icon>
					<span>{{ t('message.bubu.systemAdmin.common.allDepartments') }}</span>
				</button>
				<div class="sys-tree-scroll">
					<el-tree
						ref="deptTreeRef"
						:data="deptTree"
						:props="{ label: 'name', children: 'children' }"
						node-key="id"
						highlight-current
						default-expand-all
						:expand-on-click-node="false"
						:filter-node-method="filterDeptNode"
						@node-click="(node: any) => handleDeptSelect(node)"
					>
						<template #default="{ data }">
							<div class="sys-tree-node" :class="{ 'is-disabled': data.status === false }" :title="data.name">
								<span class="sys-tree-node-text">{{ data.name }}</span>
								<el-tag v-if="data.status === false" size="small" type="info" effect="plain">
									{{ t('message.bubu.domain.actions.disabled') }}
								</el-tag>
							</div>
						</template>
					</el-tree>
				</div>
			</aside>

			<!-- Right Main User Table Panel -->
			<section class="sys-main-panel">
				<header class="sys-page-header">
					<div>
						<h2 class="sys-page-title">{{ t('message.bubu.systemAdmin.user.pageTitle') }}</h2>
						<p class="sys-page-subtitle">{{ t('message.bubu.systemAdmin.user.pageSubtitle') }}</p>
					</div>
					<div class="sys-header-actions">
						<el-button plain @click="router.push('/system/identity')">
							{{ t('message.bubu.sysRoleUser.userPage.orgSyncBtn') }}
						</el-button>
						<el-button plain @click="openImportDialog">
							{{ t('message.bubu.systemAdmin.common.import') }}
						</el-button>
						<el-button plain @click="handleExport">
							{{ t('message.bubu.systemAdmin.common.export') }}
						</el-button>
						<el-button v-if="selectedIds.length > 0" type="danger" plain @click="handleBatchDelete">
							{{ t('message.bubu.systemAdmin.common.batchDelete') }} ({{ selectedIds.length }})
						</el-button>
						<el-button type="primary" @click="openCreateUser">
							{{ t('message.bubu.systemAdmin.user.createTitle') }}
						</el-button>
					</div>
				</header>

				<div class="sys-filter-bar">
					<TableSearchInput
						v-model="filters.search"
						:placeholder="t('message.bubu.systemAdmin.common.searchPlaceholder')"
						width="260px"
						@search="handleSearch"
					/>
					<el-select
						v-model="filters.is_active"
						:placeholder="t('message.bubu.systemCrud.user.active')"
						clearable
						style="width: 132px"
						@change="handleSearch"
					>
						<el-option v-for="opt in statusOptions" :key="String(opt.value)" :label="opt.label" :value="opt.value" />
					</el-select>
					<el-select
						v-model="filters.user_type"
						:placeholder="t('message.bubu.systemCrud.user.userType')"
						clearable
						style="width: 140px"
						@change="handleSearch"
					>
						<el-option v-for="opt in userTypeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
					</el-select>
					<el-select
						v-model="filters.is_superuser"
						:placeholder="t('message.bubu.systemCrud.user.isSuperuser')"
						clearable
						style="width: 148px"
						@change="handleSearch"
					>
						<el-option v-for="opt in yesNoOptions" :key="String(opt.value)" :label="opt.label" :value="opt.value" />
					</el-select>
					<el-button plain @click="handleResetFilters">{{ t('message.bubu.common.reset') }}</el-button>
					<el-button plain @click="fetchUsers">{{ t('message.bubu.common.refresh') }}</el-button>
					<span class="sys-hint-pill">{{ t('message.bubu.systemAdmin.common.dblclickRowHint') }}</span>
				</div>

				<div class="sys-table-wrap">
					<el-table
						v-loading="loading"
						:data="rows"
						row-key="id"
						height="100%"
						@selection-change="handleSelectionChange"
						@row-dblclick="openEditUser"
					>
						<el-table-column type="selection" width="44" />
						<el-table-column prop="username" :label="t('message.bubu.systemCrud.user.username')" min-width="128" show-overflow-tooltip>
							<template #default="{ row }">
								<span class="sys-strong-text">{{ row.username }}</span>
							</template>
						</el-table-column>
						<el-table-column prop="name" :label="t('message.bubu.systemCrud.user.name')" min-width="112" show-overflow-tooltip />
						<el-table-column :label="t('message.bubu.systemCrud.user.isSuperuser')" width="112" align="center">
							<template #default="{ row }">
								<el-tag size="small" :type="row.is_superuser ? 'warning' : 'info'" effect="plain">
									{{ row.is_superuser ? t('message.bubu.common.yes') : t('message.bubu.common.no') }}
								</el-tag>
							</template>
						</el-table-column>
						<el-table-column :label="t('message.bubu.systemCrud.user.dept')" min-width="140" show-overflow-tooltip>
							<template #default="{ row }">
								<span>{{ resolveUserDeptName(row) }}</span>
							</template>
						</el-table-column>
						<el-table-column :label="t('message.bubu.systemCrud.user.role')" min-width="148">
							<template #default="{ row }">
								<div class="sys-tag-list">
									<el-tag v-for="rName in resolveUserRoles(row)" :key="rName" size="small" effect="plain">
										{{ rName }}
									</el-tag>
									<span v-if="resolveUserRoles(row).length === 0" class="sys-muted-text">—</span>
								</div>
							</template>
						</el-table-column>
						<el-table-column prop="mobile" :label="t('message.bubu.systemCrud.user.mobile')" min-width="124" show-overflow-tooltip>
							<template #default="{ row }">
								<span>{{ row.mobile || '—' }}</span>
							</template>
						</el-table-column>
						<el-table-column prop="email" :label="t('message.bubu.systemCrud.user.email')" min-width="160" show-overflow-tooltip>
							<template #default="{ row }">
								<span>{{ row.email || '—' }}</span>
							</template>
						</el-table-column>
						<el-table-column :label="t('message.bubu.systemCrud.user.gender')" width="84" align="center">
							<template #default="{ row }">
								<span>{{ getGenderLabel(row.gender) }}</span>
							</template>
						</el-table-column>
						<el-table-column :label="t('message.bubu.systemCrud.user.userType')" width="112" align="center">
							<template #default="{ row }">
								<el-tag size="small" effect="plain" type="info">{{ getUserTypeLabel(row.user_type) }}</el-tag>
							</template>
						</el-table-column>
						<el-table-column :label="t('message.bubu.systemCrud.user.active')" width="96" align="center">
							<template #default="{ row }">
								<el-switch
									v-model="row.is_active"
									size="small"
									@click.stop
									@change="(val: any) => toggleUserActive(row, Boolean(val))"
								/>
							</template>
						</el-table-column>
						<el-table-column :label="t('message.bubu.systemCrud.user.imBinding')" min-width="168">
							<template #default="{ row }">
								<div class="sys-im-cell">
									<el-tooltip
										v-for="item in getUserBoundIdentities(row.im_bindings)"
										:key="item.provider"
										:content="`${item.label}: ${item.uid}`"
									>
										<el-tag
											size="small"
											effect="light"
											:style="item.accent_color ? { borderColor: item.accent_color, color: item.accent_color } : undefined"
										>
											{{ item.shortLabel }}
										</el-tag>
									</el-tooltip>
									<span v-if="getUserBoundIdentities(row.im_bindings).length === 0" class="sys-muted-text">
										{{ t('message.bubu.sysRoleUser.userPage.unsynced') }}
									</span>
									<el-button link type="primary" size="small" @click.stop="openImOverride(row)">
										{{ t('message.bubu.sysRoleUser.userPage.configureBtn') }}
									</el-button>
								</div>
							</template>
						</el-table-column>
						<el-table-column :label="t('message.bubu.sysRoleUser.common.actions')" width="212" fixed="right">
							<template #default="{ row }">
								<div class="sys-row-actions">
									<el-button link type="primary" size="small" @click.stop="openEditUser(row)">
										{{ t('message.bubu.systemCrud.edit') }}
									</el-button>
									<el-dropdown trigger="click" @command="(cmd: string) => {
										if (cmd === 'customPwd') openCustomPasswordDialog(row);
										else if (cmd === 'defaultPwd') handleResetDefaultPassword(row);
									}">
										<el-button link type="primary" size="small" @click.stop>
											{{ t('message.bubu.systemCrud.user.resetPassword') }}
										</el-button>
										<template #dropdown>
											<el-dropdown-menu>
												<el-dropdown-item command="customPwd">
													{{ t('message.bubu.systemAdmin.user.setCustomPwdBtn') }}
												</el-dropdown-item>
												<el-dropdown-item command="defaultPwd">
													{{ t('message.bubu.systemAdmin.user.resetDefaultBtn') }}
												</el-dropdown-item>
											</el-dropdown-menu>
										</template>
									</el-dropdown>
									<el-button link type="danger" size="small" @click.stop="handleDeleteUser(row)">
										{{ t('message.bubu.systemCrud.delete') }}
									</el-button>
								</div>
							</template>
						</el-table-column>
					</el-table>
				</div>

				<PaginationBar
					v-model:page="page"
					v-model:page-size="pageSize"
					:total="total"
					@change="fetchUsers"
				/>
			</section>
		</div>

		<!-- Shared Create / Edit User Dialog -->
		<UserFormDialog
			v-model="userDialogVisible"
			:editing-user="editingUser"
			:dept-tree="deptTree"
			:role-options="roleOptions"
			:default-dept-id="selectedDeptId"
			@saved="fetchUsers"
		/>

		<UserResetPasswordDialog ref="resetPwdDialogRef" />
		<UserImportDialog ref="importDialogRef" @imported="fetchUsers" />
		<UserImBindingsDialog
			ref="imBindingsDialogRef"
			:identity-providers="identityProviders"
			@saved="fetchUsers"
		/>
	</div>
</template>

<style scoped lang="scss">
.sys-page-shell {
	height: calc(100vh - 96px);
	padding: var(--ah-space-4, 16px);
	box-sizing: border-box;
	overflow: hidden;
}

.sys-split-layout {
	height: 100%;
	display: grid;
	grid-template-columns: 248px minmax(0, 1fr);
	gap: var(--ah-space-4, 16px);

	@media (max-width: 960px) {
		grid-template-columns: 1fr;
		overflow-y: auto;
	}
}

.sys-tree-panel,
.sys-main-panel {
	background: var(--ah-surface, var(--el-bg-color));
	border: 1px solid var(--ah-border, var(--el-border-color-lighter));
	border-radius: var(--ah-radius-panel, 12px);
	padding: var(--ah-space-4, 16px);
	display: flex;
	flex-direction: column;
	min-height: 0;
	overflow: hidden;
}

.sys-panel-header {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	margin-bottom: var(--ah-space-3, 12px);
}

.sys-panel-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.sys-help-icon {
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
	cursor: help;
}

.sys-tree-search {
	margin-bottom: var(--ah-space-2, 8px);
}

.sys-all-dept-btn {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	width: 100%;
	padding: var(--ah-space-2, 8px) var(--ah-space-3, 12px);
	margin-bottom: var(--ah-space-2, 8px);
	border: 1px solid transparent;
	border-radius: var(--ah-radius-sm, 6px);
	background: transparent;
	color: var(--ah-ink, var(--el-text-color-regular));
	font-size: 13px;
	cursor: pointer;
	text-align: left;

	&:hover {
		background: var(--ah-surface-hover, var(--el-fill-color-light));
	}

	&.is-active {
		background: var(--ah-accent-soft, var(--el-color-primary-light-9));
		color: var(--el-color-primary);
		font-weight: 600;
	}
}

.sys-tree-scroll {
	flex: 1;
	min-height: 0;
	overflow-y: auto;
}

.sys-tree-node {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: var(--ah-space-2, 8px);
	width: 100%;
	padding-right: var(--ah-space-2, 8px);
	font-size: 13px;
	color: var(--ah-ink, var(--el-text-color-regular));
	&.is-disabled .sys-tree-node-text {
		color: var(--ah-ink-muted, var(--el-text-color-placeholder));
		opacity: 0.72;
	}
}

.sys-tree-node-text {
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}

.sys-page-header {
	display: flex;
	align-items: flex-start;
	justify-content: space-between;
	gap: var(--ah-space-4, 16px);
	flex-wrap: wrap;
	margin-bottom: var(--ah-space-3, 12px);
}

.sys-page-title {
	margin: 0;
	font-size: 17px;
	font-weight: 700;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.sys-page-subtitle {
	margin: var(--ah-space-1, 4px) 0 0;
	font-size: 12.5px;
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
}

.sys-header-actions {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
}

.sys-filter-bar {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
	padding-bottom: var(--ah-space-3, 12px);
	margin-bottom: var(--ah-space-3, 12px);
	border-bottom: 1px solid var(--ah-border-subtle, var(--el-border-color-lighter));
}

.sys-hint-pill {
	margin-left: auto;
	font-size: 12px;
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
}

.sys-table-wrap {
	flex: 1;
	min-height: 0;
	overflow: hidden;
}

.sys-strong-text {
	font-weight: 600;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.sys-muted-text {
	font-size: 12px;
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
}

.sys-tag-list {
	display: flex;
	align-items: center;
	gap: var(--ah-space-1, 4px);
	flex-wrap: wrap;
}

.sys-im-cell {
	display: flex;
	align-items: center;
	gap: var(--ah-space-1, 4px);
	flex-wrap: nowrap;
}

.sys-row-actions {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
}
</style>
