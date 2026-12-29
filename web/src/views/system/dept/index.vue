<script setup lang="ts" name="dept">
import { computed, onDeactivated, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox, type ElTree, type FormInstance, type FormRules } from 'element-plus';
import XEUtils from 'xe-utils';
import * as deptApi from './api';
import * as userApi from '../user/api';
import UserFormDialog, { type DeptTreeOption, type RoleOption } from '../user/UserFormDialog.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { getGenderLabel, getUserTypeLabel } from '/@/utils/systemEnums';

interface DeptRecord {
	id: number;
	name: string;
	key?: string;
	owner?: string;
	description?: string;
	status: boolean;
	sort?: number;
	parent?: number | null;
	children?: DeptRecord[];
}

const { t } = useI18n();

// Department tree state
const treeRef = ref<InstanceType<typeof ElTree>>();
const treeSearch = ref('');
const flatDepts = ref<DeptRecord[]>([]);
const deptTree = ref<DeptRecord[]>([]);
const selectedDeptId = ref<number | null>(null);
const selectedDept = computed(() => flatDepts.value.find((d) => d.id === selectedDeptId.value) || null);

// Department summary & members state
const includeChildren = ref(false);
const deptSummary = reactive({
	dept_user: 0,
	owner: '',
	description: '',
});
const membersLoading = ref(false);
const members = ref<Array<Record<string, any>>>([]);
const membersTotal = ref(0);
const membersPage = ref(1);
const membersPageSize = ref(20);
const memberSearch = ref('');

// Department Form Drawer
const deptDrawerVisible = ref(false);
const deptSaving = ref(false);
const deptFormRef = ref<FormInstance>();
const deptForm = reactive({
	id: null as number | null,
	parent: null as number | null,
	name: '',
	key: '',
	owner: '',
	status: true,
	sort: 1,
	description: '',
});

const deptRules = computed<FormRules>(() => ({
	name: [{ required: true, message: t('message.bubu.sysDeptMenu.dept.nameRequired'), trigger: 'blur' }],
	key: [{ required: true, message: t('message.bubu.sysDeptMenu.dept.keyRequired'), trigger: 'blur' }],
}));

// Shared User Edit dialog for double-clicking member rows
const roleOptions = ref<RoleOption[]>([]);
const userDialogVisible = ref(false);
const editingUser = ref<Record<string, any> | null>(null);

watch(treeSearch, (val) => {
	treeRef.value?.filter(val);
});

function filterTreeNode(value: string, data: Record<string, any>) {
	if (!value) return true;
	return String(data.name || '').toLowerCase().includes(value.toLowerCase());
}

/**
 * Exclude the editing department and its descendants from parent selector options.
 */
const selectableParentTree = computed<DeptRecord[]>(() => {
	if (!deptForm.id) return deptTree.value;
	const blocked = new Set<number>([deptForm.id]);
	let changed = true;
	while (changed) {
		changed = false;
		for (const item of flatDepts.value) {
			if (item.parent && blocked.has(item.parent) && !blocked.has(item.id)) {
				blocked.add(item.id);
				changed = true;
			}
		}
	}
	const filteredFlat = flatDepts.value.filter((d) => !blocked.has(d.id)).map((d) => ({ ...d }));
	return XEUtils.toArrayTree(filteredFlat, { parentKey: 'parent', children: 'children' }) as DeptRecord[];
});

async function fetchDeptTree(keepSelection = true) {
	const res: any = await deptApi.getAllDeptList();
	const list: DeptRecord[] = (Array.isArray(res?.data) ? res.data : []).map((d: any) => ({
		id: Number(d.id),
		name: String(d.name || ''),
		key: d.key || '',
		owner: d.owner || '',
		description: d.description || '',
		status: d.status !== false,
		sort: Number(d.sort ?? 1),
		parent: d.parent ? Number(d.parent) : null,
	}));
	flatDepts.value = list;
	deptTree.value = XEUtils.toArrayTree(
		list.map((d) => ({ ...d })),
		{ parentKey: 'parent', children: 'children' }
	) as DeptRecord[];

	if (keepSelection && selectedDeptId.value && list.some((d) => d.id === selectedDeptId.value)) {
		fetchDeptSummaryAndMembers();
	} else if (list.length > 0) {
		selectedDeptId.value = list[0].id;
		fetchDeptSummaryAndMembers();
	} else {
		selectedDeptId.value = null;
		members.value = [];
		membersTotal.value = 0;
	}
}

async function fetchDeptSummaryAndMembers() {
	if (!selectedDeptId.value) return;
	const showAllFlag = includeChildren.value ? 1 : 0;
	try {
		const infoRes: any = await deptApi.getDeptInfoById(selectedDeptId.value, showAllFlag);
		const d = infoRes?.data || {};
		deptSummary.dept_user = Number(d.dept_user ?? 0);
		deptSummary.owner = String(d.owner || '');
		deptSummary.description = String(d.description || '');
	} catch {
		deptSummary.dept_user = 0;
	}
	await fetchMembers();
}

async function fetchMembers() {
	if (!selectedDeptId.value) return;
	membersLoading.value = true;
	try {
		const params: Record<string, any> = {
			dept: selectedDeptId.value,
			show_all: includeChildren.value ? 1 : 0,
			page: membersPage.value,
			limit: membersPageSize.value,
		};
		if (memberSearch.value.trim()) params.search = memberSearch.value.trim();
		const res: any = await deptApi.getDeptUserList(params);
		members.value = Array.isArray(res?.data) ? res.data : [];
		membersTotal.value = Number(res?.total ?? members.value.length);
	} finally {
		membersLoading.value = false;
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

function handleSelectDept(node: DeptRecord) {
	selectedDeptId.value = node.id;
	membersPage.value = 1;
	fetchDeptSummaryAndMembers();
}

function openCreateDept(parentId: number | null = null) {
	deptForm.id = null;
	deptForm.parent = parentId;
	deptForm.name = '';
	deptForm.key = '';
	deptForm.owner = '';
	deptForm.status = true;
	deptForm.sort = 1;
	deptForm.description = '';
	deptDrawerVisible.value = true;
}

function openEditDept(dept: DeptRecord | null) {
	if (!dept) {
		ElMessage.warning(t('message.bubu.sysDeptMenu.dept.selectDeptFirst'));
		return;
	}
	deptForm.id = dept.id;
	deptForm.parent = dept.parent ?? null;
	deptForm.name = dept.name || '';
	deptForm.key = dept.key || '';
	deptForm.owner = dept.owner || '';
	deptForm.status = dept.status !== false;
	deptForm.sort = Number(dept.sort ?? 1);
	deptForm.description = dept.description || '';
	deptDrawerVisible.value = true;
}

async function saveDept() {
	if (!deptFormRef.value) return;
	const valid = await deptFormRef.value.validate().catch(() => false);
	if (!valid) return;
	deptSaving.value = true;
	try {
		const payload: Record<string, any> = {
			parent: deptForm.parent || null,
			name: deptForm.name.trim(),
			key: deptForm.key.trim(),
			owner: deptForm.owner.trim(),
			status: deptForm.status,
			sort: deptForm.sort,
			description: deptForm.description.trim(),
		};
		if (deptForm.id) {
			payload.id = deptForm.id;
			await deptApi.UpdateObj(payload);
			ElMessage.success(t('message.bubu.domain.feedback.updateSuccess'));
		} else {
			await deptApi.AddObj(payload);
			ElMessage.success(t('message.bubu.domain.feedback.createSuccess'));
		}
		deptDrawerVisible.value = false;
		await fetchDeptTree(true);
	} finally {
		deptSaving.value = false;
	}
}

async function toggleDeptStatus(dept: DeptRecord, nextStatus: boolean) {
	try {
		await deptApi.PatchObj(dept.id, { status: nextStatus });
		ElMessage.success(t('message.bubu.domain.feedback.updateSuccess'));
		await fetchDeptTree(true);
	} catch {
		dept.status = !nextStatus;
	}
}

async function handleMoveDept(direction: 'up' | 'down') {
	if (!selectedDept.value) {
		ElMessage.warning(t('message.bubu.sysDeptMenu.dept.selectDeptFirst'));
		return;
	}
	if (direction === 'up') {
		await deptApi.deptMoveUp(selectedDept.value.id);
	} else {
		await deptApi.deptMoveDown(selectedDept.value.id);
	}
	await fetchDeptTree(true);
}

async function handleDeleteDept(dept: DeptRecord | null) {
	if (!dept) {
		ElMessage.warning(t('message.bubu.sysDeptMenu.dept.selectDeptFirst'));
		return;
	}
	try {
		await ElMessageBox.confirm(t('message.bubu.sysDeptMenu.dept.deleteConfirm'), t('message.bubu.common.tip'), {
			type: 'warning',
		});
		await deptApi.DelObj(dept.id);
		ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
		selectedDeptId.value = null;
		await fetchDeptTree(false);
	} catch {
		// cancelled
	}
}

function openEditMember(row: Record<string, any>) {
	editingUser.value = { ...row };
	userDialogVisible.value = true;
}

onMounted(() => {
	fetchDeptTree(false);
	fetchRoles();
});

onDeactivated(() => {
	deptDrawerVisible.value = false;
});
</script>

<template>
	<div class="sys-page-shell">
		<div class="sys-split-layout">
			<!-- Left Department Tree Panel -->
			<aside class="sys-tree-panel">
				<div class="sys-panel-header-row">
					<span class="sys-panel-title">{{ t('message.bubu.sysDeptMenu.dept.treeTitle') }}</span>
					<el-button size="small" type="primary" @click="openCreateDept(null)">
						{{ t('message.bubu.systemAdmin.dept.createRootBtn') }}
					</el-button>
				</div>
				<el-input
					v-model="treeSearch"
					:placeholder="t('message.bubu.sysDeptMenu.dept.searchPlaceholder')"
					clearable
					class="sys-tree-search"
				/>
				<div class="sys-tree-scroll">
					<el-tree
						ref="treeRef"
						:data="deptTree"
						:props="{ label: 'name', children: 'children' }"
						node-key="id"
						highlight-current
						default-expand-all
						:current-node-key="selectedDeptId ?? undefined"
						:expand-on-click-node="false"
						:filter-node-method="filterTreeNode"
						@node-click="(node: any) => handleSelectDept(node)"
					>
						<template #default="{ data }">
							<div
								class="sys-dept-node"
								:class="{ 'is-disabled': !data.status }"
								:title="t('message.bubu.sysDeptMenu.dept.dblclickEditTip')"
								@dblclick.stop="openEditDept(data)"
							>
								<span class="sys-dept-node-name">{{ data.name }}</span>
								<el-tag v-if="!data.status" size="small" type="info" effect="plain">
									{{ t('message.bubu.domain.actions.disabled') }}
								</el-tag>
							</div>
						</template>
					</el-tree>
				</div>
				<div class="sys-tree-toolbar">
					<el-button size="small" :disabled="!selectedDept" @click="handleMoveDept('up')">
						{{ t('message.bubu.sysDeptMenu.common.moveUp') }}
					</el-button>
					<el-button size="small" :disabled="!selectedDept" @click="handleMoveDept('down')">
						{{ t('message.bubu.sysDeptMenu.common.moveDown') }}
					</el-button>
				</div>
			</aside>

			<!-- Right Simplified Overview & Member Table -->
			<section class="sys-main-panel">
				<header class="sys-page-header">
					<div>
						<h2 class="sys-page-title">{{ t('message.bubu.systemAdmin.dept.pageTitle') }}</h2>
						<p class="sys-page-subtitle">{{ t('message.bubu.systemAdmin.dept.pageSubtitle') }}</p>
					</div>
				</header>

				<div v-if="selectedDept" class="dept-summary-card">
					<div class="dept-summary-top">
						<div class="dept-summary-title-row">
							<span class="dept-name">{{ selectedDept.name }}</span>
							<el-tag v-if="selectedDept.key" size="small" effect="plain" type="info" class="mono">
								{{ selectedDept.key }}
							</el-tag>
							<el-tag size="small" :type="selectedDept.status ? 'success' : 'info'" effect="plain">
								{{ selectedDept.status ? t('message.bubu.domain.actions.enabled') : t('message.bubu.domain.actions.disabled') }}
							</el-tag>
						</div>
						<div class="dept-summary-actions">
							<span class="dept-status-toggle">
								<span class="dept-meta-label">{{ t('message.bubu.systemAdmin.dept.statusLabel') }}</span>
								<el-switch
									:model-value="selectedDept.status"
									size="small"
									@change="(val: any) => toggleDeptStatus(selectedDept!, Boolean(val))"
								/>
							</span>
							<el-button size="small" @click="openEditDept(selectedDept)">
								{{ t('message.bubu.systemCrud.edit') }}
							</el-button>
							<el-button size="small" type="primary" @click="openCreateDept(selectedDept.id)">
								{{ t('message.bubu.systemAdmin.dept.createChildBtn') }}
							</el-button>
							<el-button size="small" type="danger" link @click="handleDeleteDept(selectedDept)">
								{{ t('message.bubu.systemCrud.delete') }}
							</el-button>
						</div>
					</div>
					<div class="dept-summary-meta">
						<span class="dept-meta-chip">
							<span class="dept-meta-label">{{ t('message.bubu.sysDeptMenu.dept.infoOwner') }}</span>
							<strong>{{ deptSummary.owner || selectedDept.owner || t('message.bubu.systemAdmin.dept.noOwner') }}</strong>
						</span>
						<span class="dept-meta-chip">
							<span class="dept-meta-label">{{ t('message.bubu.sysDeptMenu.dept.infoMemberCount') }}</span>
							<strong>{{ t('message.bubu.sysDeptMenu.dept.memberCount', { count: deptSummary.dept_user }) }}</strong>
						</span>
						<span class="dept-meta-chip">
							<span class="dept-meta-label">{{ t('message.bubu.sysDeptMenu.dept.infoDescription') }}</span>
							<span>{{ deptSummary.description || selectedDept.description || t('message.bubu.sysDeptMenu.common.none') }}</span>
						</span>
					</div>
				</div>
				<el-empty v-else :description="t('message.bubu.systemAdmin.dept.selectDeptHint')" :image-size="64" />

				<template v-if="selectedDept">
					<div class="sys-filter-bar">
						<span class="sys-section-title">{{ t('message.bubu.systemAdmin.dept.membersTitle') }}</span>
						<TableSearchInput
							v-model="memberSearch"
							:placeholder="t('message.bubu.systemAdmin.dept.searchMemberPlaceholder')"
							width="240px"
							@search="() => { membersPage = 1; fetchMembers(); }"
						/>
						<el-checkbox
							v-model="includeChildren"
							@change="() => { membersPage = 1; fetchDeptSummaryAndMembers(); }"
						>
							{{ t('message.bubu.systemAdmin.dept.includeSubDepts') }}
						</el-checkbox>
						<span class="sys-hint-pill">{{ t('message.bubu.systemAdmin.common.dblclickRowHint') }}</span>
					</div>

					<div class="sys-table-wrap">
						<el-table
							v-loading="membersLoading"
							:data="members"
							row-key="id"
							height="100%"
							@row-dblclick="openEditMember"
						>
							<el-table-column prop="username" :label="t('message.bubu.systemCrud.user.username')" min-width="128" />
							<el-table-column prop="name" :label="t('message.bubu.systemCrud.user.name')" min-width="112" />
							<el-table-column prop="mobile" :label="t('message.bubu.systemCrud.user.mobile')" min-width="124">
								<template #default="{ row }">{{ row.mobile || '—' }}</template>
							</el-table-column>
							<el-table-column prop="email" :label="t('message.bubu.systemCrud.user.email')" min-width="160" show-overflow-tooltip>
								<template #default="{ row }">{{ row.email || '—' }}</template>
							</el-table-column>
							<el-table-column :label="t('message.bubu.systemCrud.user.gender')" width="84" align="center">
								<template #default="{ row }">{{ getGenderLabel(row.gender) }}</template>
							</el-table-column>
							<el-table-column :label="t('message.bubu.systemCrud.user.userType')" width="112" align="center">
								<template #default="{ row }">
									<el-tag size="small" effect="plain" type="info">{{ getUserTypeLabel(row.user_type) }}</el-tag>
								</template>
							</el-table-column>
							<el-table-column :label="t('message.bubu.systemCrud.user.active')" width="92" align="center">
								<template #default="{ row }">
									<el-tag size="small" :type="row.is_active ? 'success' : 'info'" effect="plain">
										{{ row.is_active ? t('message.bubu.domain.actions.enabled') : t('message.bubu.domain.actions.disabled') }}
									</el-tag>
								</template>
							</el-table-column>
							<el-table-column :label="t('message.bubu.sysRoleUser.common.actions')" width="96" fixed="right">
								<template #default="{ row }">
									<el-button link type="primary" size="small" @click.stop="openEditMember(row)">
										{{ t('message.bubu.systemCrud.edit') }}
									</el-button>
								</template>
							</el-table-column>
						</el-table>
					</div>

					<PaginationBar
						v-model:page="membersPage"
						v-model:page-size="membersPageSize"
						:total="membersTotal"
						@change="fetchMembers"
					/>
				</template>
			</section>
		</div>

		<!-- Department Create/Edit Drawer -->
		<el-drawer
			v-model="deptDrawerVisible"
			:title="deptForm.id ? t('message.bubu.systemAdmin.dept.editTitle') : t('message.bubu.systemAdmin.dept.createTitle')"
			size="460px"
			append-to-body
		>
			<el-form ref="deptFormRef" :model="deptForm" :rules="deptRules" label-position="top">
				<el-form-item :label="t('message.bubu.sysDeptMenu.dept.parentLabel')" prop="parent">
					<el-tree-select
						v-model="deptForm.parent"
						:data="selectableParentTree"
						:props="{ label: 'name', value: 'id', children: 'children' }"
						check-strictly
						clearable
						filterable
						:placeholder="t('message.bubu.sysDeptMenu.dept.parentPlaceholder')"
						style="width: 100%"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.sysDeptMenu.dept.nameLabel')" prop="name">
					<el-input v-model="deptForm.name" :placeholder="t('message.bubu.sysDeptMenu.dept.namePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.sysDeptMenu.dept.keyLabel')" prop="key">
					<el-input v-model="deptForm.key" :placeholder="t('message.bubu.sysDeptMenu.dept.keyPlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.sysDeptMenu.dept.ownerLabel')" prop="owner">
					<el-input v-model="deptForm.owner" :placeholder="t('message.bubu.sysDeptMenu.dept.ownerPlaceholder')" />
				</el-form-item>
				<div class="dept-inline-row">
					<el-form-item :label="t('message.bubu.systemAdmin.dept.statusLabel')">
						<el-switch v-model="deptForm.status" />
					</el-form-item>
					<el-form-item :label="t('message.bubu.systemAdmin.dept.sortLabel')">
						<el-input-number v-model="deptForm.sort" :min="0" :max="9999" />
					</el-form-item>
				</div>
				<el-form-item :label="t('message.bubu.systemCrud.remark')">
					<el-input
						v-model="deptForm.description"
						type="textarea"
						:rows="3"
						maxlength="200"
						show-word-limit
						:placeholder="t('message.bubu.systemCrud.remarkPlaceholder')"
					/>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="deptDrawerVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="deptSaving" @click="saveDept">
					{{ t('message.bubu.domain.actions.save') }}
				</el-button>
			</template>
		</el-drawer>

		<!-- Shared User Edit Dialog (reused from User Management) -->
		<UserFormDialog
			v-model="userDialogVisible"
			:editing-user="editingUser"
			:dept-tree="(deptTree as unknown as DeptTreeOption[])"
			:role-options="roleOptions"
			:default-dept-id="selectedDeptId"
			@saved="fetchDeptSummaryAndMembers"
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
	grid-template-columns: 300px minmax(0, 1fr);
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

.sys-panel-header-row {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: var(--ah-space-2, 8px);
	margin-bottom: var(--ah-space-3, 12px);
}

.sys-panel-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.sys-tree-search {
	margin-bottom: var(--ah-space-2, 8px);
}

.sys-tree-scroll {
	flex: 1;
	min-height: 0;
	overflow-y: auto;
}

.sys-dept-node {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: var(--ah-space-2, 8px);
	width: 100%;
	padding-right: var(--ah-space-2, 8px);
	font-size: 13px;
	&.is-disabled .sys-dept-node-name {
		color: var(--ah-ink-muted, var(--el-text-color-placeholder));
		opacity: 0.72;
	}
}

.sys-dept-node-name {
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}

.sys-tree-toolbar {
	display: grid;
	grid-template-columns: 1fr 1fr;
	gap: var(--ah-space-2, 8px);
	padding-top: var(--ah-space-3, 12px);
	margin-top: var(--ah-space-2, 8px);
	border-top: 1px solid var(--ah-border-subtle, var(--el-border-color-lighter));
}

.sys-page-header {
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

.dept-summary-card {
	background: var(--ah-surface-subtle, var(--el-fill-color-lighter));
	border: 1px solid var(--ah-border, var(--el-border-color-lighter));
	border-radius: var(--ah-radius-card, 8px);
	padding: var(--ah-space-3, 12px) var(--ah-space-4, 16px);
	margin-bottom: var(--ah-space-3, 12px);
}

.dept-summary-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: var(--ah-space-3, 12px);
	flex-wrap: wrap;
	margin-bottom: var(--ah-space-2, 8px);
}

.dept-summary-actions {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
}

.dept-status-toggle {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	padding-right: var(--ah-space-2, 8px);
	margin-right: var(--ah-space-1, 4px);
	border-right: 1px solid var(--ah-border-subtle, var(--el-border-color-lighter));
	font-size: 12.5px;
}

.dept-summary-title-row {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
}

.dept-name {
	font-size: 15px;
	font-weight: 700;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.dept-summary-meta {
	display: flex;
	align-items: center;
	gap: var(--ah-space-5, 20px);
	flex-wrap: wrap;
	font-size: 13px;
	color: var(--ah-ink, var(--el-text-color-regular));
}

.dept-meta-chip {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-1, 4px);
}

.dept-meta-label {
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
}

.sys-filter-bar {
	display: flex;
	align-items: center;
	gap: var(--ah-space-3, 12px);
	flex-wrap: wrap;
	margin-bottom: var(--ah-space-3, 12px);
}

.sys-section-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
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

.dept-inline-row {
	display: grid;
	grid-template-columns: 1fr 1fr;
	gap: var(--ah-space-4, 16px);
}

.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
