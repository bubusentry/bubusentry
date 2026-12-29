<script setup lang="ts" name="role">
import { computed, onDeactivated, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import * as roleApi from './api';
import RoleFormDialog from './RoleFormDialog.vue';
import RoleMembersDrawer from './RoleMembersDrawer.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { getActiveStatusOptions } from '/@/utils/systemEnums';

const { t } = useI18n();

// Role table state
const loading = ref(false);
const rows = ref<Array<Record<string, any>>>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const searchKeyword = ref('');
const statusFilter = ref<'' | boolean>('');
const statusOptions = computed(() => getActiveStatusOptions());
let rolesFetchGen = 0;

// Extracted child refs
const roleFormDialogRef = ref<InstanceType<typeof RoleFormDialog> | null>(null);
const membersDrawerRef = ref<InstanceType<typeof RoleMembersDrawer> | null>(null);

async function fetchRoles() {
	rolesFetchGen += 1;
	const myGen = rolesFetchGen;
	loading.value = true;
	try {
		const params: Record<string, any> = {
			page: page.value,
			limit: pageSize.value,
		};
		if (searchKeyword.value.trim()) params.search = searchKeyword.value.trim();
		if (statusFilter.value !== '') params.status = statusFilter.value;
		const res: any = await roleApi.GetList(params);
		if (myGen !== rolesFetchGen) return;
		rows.value = Array.isArray(res?.data) ? res.data : [];
		total.value = Number(res?.total ?? rows.value.length);
	} finally {
		if (myGen === rolesFetchGen) loading.value = false;
	}
}

function openCreateRole() {
	roleFormDialogRef.value?.openCreate();
}

function openEditRole(row: Record<string, any>) {
	roleFormDialogRef.value?.openEdit(row);
}

function openMembersDrawer(row: Record<string, any>) {
	membersDrawerRef.value?.open(row);
}

async function toggleRoleStatus(row: Record<string, any>, nextVal: boolean) {
	try {
		await roleApi.PatchObj(row.id, { status: nextVal });
		ElMessage.success(t('message.bubu.domain.feedback.updateSuccess'));
	} catch {
		row.status = !nextVal;
	}
}

async function handleDeleteRole(row: Record<string, any>) {
	try {
		await ElMessageBox.confirm(
			t('message.bubu.systemAdmin.role.deleteConfirm', { name: row.name }),
			t('message.bubu.common.tip'),
			{ type: 'warning' }
		);
		await roleApi.DelObj(row.id);
		ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
		fetchRoles();
	} catch {
		// cancelled
	}
}

function handleResetFilters() {
	searchKeyword.value = '';
	statusFilter.value = '';
	page.value = 1;
	fetchRoles();
}

onMounted(() => {
	fetchRoles();
});

onDeactivated(() => {
	roleFormDialogRef.value?.close();
	membersDrawerRef.value?.close();
});
</script>

<template>
	<div class="sys-page-shell">
		<section class="sys-main-panel">
			<header class="sys-page-header">
				<div>
					<h2 class="sys-page-title">{{ t('message.bubu.systemAdmin.role.pageTitle') }}</h2>
					<p class="sys-page-subtitle">{{ t('message.bubu.systemAdmin.role.pageSubtitle') }}</p>
				</div>
				<div class="sys-header-actions">
					<el-button type="primary" @click="openCreateRole">
						{{ t('message.bubu.systemAdmin.role.createTitle') }}
					</el-button>
				</div>
			</header>

			<div class="sys-filter-bar">
				<TableSearchInput
					v-model="searchKeyword"
					:placeholder="t('message.bubu.systemAdmin.role.searchRolePlaceholder')"
					width="260px"
					@search="() => { page = 1; fetchRoles(); }"
				/>
				<el-select
					v-model="statusFilter"
					:placeholder="t('message.bubu.systemCrud.status')"
					clearable
					style="width: 132px"
					@change="() => { page = 1; fetchRoles(); }"
				>
					<el-option v-for="opt in statusOptions" :key="String(opt.value)" :label="opt.label" :value="opt.value" />
				</el-select>
				<el-button plain @click="handleResetFilters">{{ t('message.bubu.common.reset') }}</el-button>
				<el-button plain @click="fetchRoles">{{ t('message.bubu.common.refresh') }}</el-button>
				<span class="sys-hint-pill">{{ t('message.bubu.systemAdmin.common.dblclickRowHint') }}</span>
			</div>

			<div class="sys-table-wrap">
				<el-table
					v-loading="loading"
					:data="rows"
					row-key="id"
					height="100%"
					@row-dblclick="openEditRole"
				>
					<el-table-column prop="name" :label="t('message.bubu.systemCrud.role.name')" min-width="160">
						<template #default="{ row }">
							<span class="sys-strong-text">{{ row.name }}</span>
						</template>
					</el-table-column>
					<el-table-column prop="key" :label="t('message.bubu.systemCrud.role.key')" min-width="150">
						<template #default="{ row }">
							<el-tag size="small" effect="plain" type="info" class="mono">{{ row.key }}</el-tag>
						</template>
					</el-table-column>
					<el-table-column prop="sort" :label="t('message.bubu.systemCrud.role.sort')" width="96" align="center" />
					<el-table-column :label="t('message.bubu.systemCrud.status')" width="104" align="center">
						<template #default="{ row }">
							<el-switch
								v-model="row.status"
								size="small"
								@click.stop
								@change="(val: any) => toggleRoleStatus(row, Boolean(val))"
							/>
						</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.systemAdmin.role.memberCountLabel')" width="120" align="center">
						<template #default="{ row }">
							<el-button link type="primary" size="small" @click.stop="openMembersDrawer(row)">
								{{ t('message.bubu.systemAdmin.common.membersCount', { count: Array.isArray(row.users) ? row.users.length : 0 }) }}
							</el-button>
						</template>
					</el-table-column>
					<el-table-column prop="description" :label="t('message.bubu.systemCrud.remark')" min-width="200" show-overflow-tooltip>
						<template #default="{ row }">{{ row.description || '—' }}</template>
					</el-table-column>
					<el-table-column prop="update_datetime" :label="t('message.bubu.systemCrud.updatedAt')" width="172" />
					<el-table-column :label="t('message.bubu.sysRoleUser.common.actions')" width="196" fixed="right">
						<template #default="{ row }">
							<div class="sys-row-actions">
								<el-button link type="primary" size="small" @click.stop="openMembersDrawer(row)">
									{{ t('message.bubu.systemAdmin.role.membersBtn') }}
								</el-button>
								<el-button link type="primary" size="small" @click.stop="openEditRole(row)">
									{{ t('message.bubu.systemCrud.edit') }}
								</el-button>
								<el-button link type="danger" size="small" @click.stop="handleDeleteRole(row)">
									{{ t('message.bubu.systemCrud.delete') }}
								</el-button>
							</div>
						</template>
					</el-table-column>
				</el-table>
			</div>

			<PaginationBar v-model:page="page" v-model:page-size="pageSize" :total="total" @change="fetchRoles" />
		</section>

		<RoleFormDialog ref="roleFormDialogRef" @saved="fetchRoles" />
		<RoleMembersDrawer ref="membersDrawerRef" @changed="fetchRoles" />
	</div>
</template>

<style scoped lang="scss">
.sys-page-shell {
	height: calc(100vh - 96px);
	padding: var(--ah-space-4, 16px);
	box-sizing: border-box;
	overflow: hidden;
}

.sys-main-panel {
	height: 100%;
	background: var(--ah-surface, var(--el-bg-color));
	border: 1px solid var(--ah-border, var(--el-border-color-lighter));
	border-radius: var(--ah-radius-panel, 12px);
	padding: var(--ah-space-4, 16px);
	display: flex;
	flex-direction: column;
	min-height: 0;
	overflow: hidden;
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
	gap: var(--ah-space-2, 8px);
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

.sys-row-actions {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
}

.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
