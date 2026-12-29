<script setup lang="ts">
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	workspaceApi,
	type OrgDeptItem,
	type OrgRoleItem,
	type OrgSubjectMemberItem,
	type OrgUserItem,
	type WorkspaceRbacGrantItem,
} from '/@/api/bubusentry/workspace';

const props = defineProps<{
	selectedId: number | null;
	getScopeGen: () => number;
	orgDepts: OrgDeptItem[];
	orgRoles: OrgRoleItem[];
	orgUsers: OrgUserItem[];
	rbacGrants: WorkspaceRbacGrantItem[];
	roleLabelMap: Record<string, string>;
	canManageSelectedWorkspace: boolean;
}>();

const emit = defineEmits<{
	(e: 'go-teams'): void;
	(e: 'open-create-grant'): void;
	(e: 'refresh-org-directory'): void;
}>();

const { t } = useI18n();

const rbacScopeMode = ref<'linked' | 'all'>('linked');

const deptGrantMap = computed(() => {
	const map = new Map<number, WorkspaceRbacGrantItem[]>();
	for (const g of props.rbacGrants || []) {
		if (g.subject_type === 'dept') {
			const arr = map.get(g.subject_id) || [];
			arr.push(g);
			map.set(g.subject_id, arr);
		}
	}
	return map;
});

const roleGrantMap = computed(() => {
	const map = new Map<number, WorkspaceRbacGrantItem[]>();
	for (const g of props.rbacGrants || []) {
		if (g.subject_type === 'role') {
			const arr = map.get(g.subject_id) || [];
			arr.push(g);
			map.set(g.subject_id, arr);
		}
	}
	return map;
});

const linkedOrgDepts = computed(() =>
	props.orgDepts.filter((d) => (d.linked_teams?.length || 0) > 0 || deptGrantMap.value.has(d.id))
);
const linkedOrgRoles = computed(() =>
	props.orgRoles.filter((r) => (r.linked_teams?.length || 0) > 0 || roleGrantMap.value.has(r.id))
);
const displayedOrgDepts = computed(() =>
	rbacScopeMode.value === 'linked' ? linkedOrgDepts.value : props.orgDepts
);
const displayedOrgRoles = computed(() =>
	rbacScopeMode.value === 'linked' ? linkedOrgRoles.value : props.orgRoles
);

const orgDrawerVisible = ref(false);
const orgDrawerLoading = ref(false);
const orgDrawerType = ref<'dept' | 'role'>('dept');
const orgDrawerSubjectId = ref<number | null>(null);
const orgDrawerSubjectName = ref('');
const orgDrawerCanManage = ref(false);
const orgDrawerMembers = ref<OrgSubjectMemberItem[]>([]);
const orgDrawerAddUserIds = ref<number[]>([]);
const orgDrawerSaving = ref(false);
const orgDrawerWorkspaceId = ref<number | null>(null);
const orgDrawerScopeGen = ref<number>(-1);
let orgDrawerFetchSeq = 0;

function isDrawerScopeUnchanged(targetWsId: number | null, scopeGen: number): boolean {
	return props.selectedId === targetWsId && props.getScopeGen() === scopeGen;
}

function resetWorkspaceState() {
	orgDrawerFetchSeq += 1;
	orgDrawerVisible.value = false;
	orgDrawerLoading.value = false;
	orgDrawerSaving.value = false;
	orgDrawerSubjectId.value = null;
	orgDrawerSubjectName.value = '';
	orgDrawerCanManage.value = false;
	orgDrawerMembers.value = [];
	orgDrawerAddUserIds.value = [];
	orgDrawerWorkspaceId.value = null;
	orgDrawerScopeGen.value = -1;
}

const orgDrawerCandidateUsers = computed(() => {
	const directIds = new Set(orgDrawerMembers.value.filter((m) => m.is_direct).map((m) => m.id));
	return props.orgUsers.filter((u) => !directIds.has(u.id));
});

async function openOrgSubjectDrawer(subjectType: 'dept' | 'role', row: OrgDeptItem | OrgRoleItem) {
	orgDrawerType.value = subjectType;
	orgDrawerSubjectId.value = row.id;
	orgDrawerSubjectName.value = subjectType === 'dept' ? (row as OrgDeptItem).full_name || row.name : row.name;
	orgDrawerAddUserIds.value = [];
	orgDrawerCanManage.value = false;
	orgDrawerMembers.value = [];
	orgDrawerWorkspaceId.value = props.selectedId;
	orgDrawerScopeGen.value = props.getScopeGen();
	orgDrawerVisible.value = true;
	await fetchOrgSubjectMembers();
}

async function fetchOrgSubjectMembers() {
	const subjectId = orgDrawerSubjectId.value;
	if (!subjectId) return;
	const targetWsId = orgDrawerWorkspaceId.value;
	const scopeGen = orgDrawerScopeGen.value;
	const seq = ++orgDrawerFetchSeq;
	orgDrawerLoading.value = true;
	try {
		const res = await workspaceApi.listOrgSubjectMembers(
			orgDrawerType.value,
			subjectId,
			targetWsId
		);
		if (seq !== orgDrawerFetchSeq || !isDrawerScopeUnchanged(targetWsId, scopeGen)) return;
		orgDrawerSubjectName.value = res.subject_name || orgDrawerSubjectName.value;
		orgDrawerCanManage.value = Boolean(res.can_manage);
		orgDrawerMembers.value = res.members || [];
	} finally {
		if (seq === orgDrawerFetchSeq) orgDrawerLoading.value = false;
	}
}

async function handleAddOrgSubjectMembers() {
	const subjectId = orgDrawerSubjectId.value;
	const targetWsId = orgDrawerWorkspaceId.value;
	const scopeGen = orgDrawerScopeGen.value;
	if (!subjectId || !orgDrawerAddUserIds.value.length || !isDrawerScopeUnchanged(targetWsId, scopeGen)) return;
	orgDrawerSaving.value = true;
	try {
		const res = await workspaceApi.addOrgSubjectMembers(
			orgDrawerType.value,
			subjectId,
			orgDrawerAddUserIds.value
		);
		if (!isDrawerScopeUnchanged(targetWsId, scopeGen)) return;
		orgDrawerMembers.value = res.members || [];
		orgDrawerAddUserIds.value = [];
		ElMessage.success(t('message.bubu.workspaces.orgMembersAdded', { count: res.updated_count }));
		emit('refresh-org-directory');
	} finally {
		if (isDrawerScopeUnchanged(targetWsId, scopeGen)) orgDrawerSaving.value = false;
	}
}

async function handleRemoveOrgSubjectMember(member: OrgSubjectMemberItem) {
	const subjectId = orgDrawerSubjectId.value;
	const targetWsId = orgDrawerWorkspaceId.value;
	const scopeGen = orgDrawerScopeGen.value;
	if (!subjectId || !isDrawerScopeUnchanged(targetWsId, scopeGen)) return;
	const subjectLabel =
		orgDrawerType.value === 'dept'
			? t('message.bubu.workspaces.orgSubjectDept')
			: t('message.bubu.workspaces.orgSubjectRole');
	const confirmTitle =
		orgDrawerType.value === 'dept'
			? t('message.bubu.workspaces.orgRemoveDeptTitle')
			: t('message.bubu.workspaces.orgRemoveRoleTitle');
	await ElMessageBox.confirm(
		t('message.bubu.workspaces.orgRemoveConfirm', {
			name: member.name,
			username: member.username,
			subjectType: subjectLabel,
			subjectName: orgDrawerSubjectName.value,
		}),
		confirmTitle,
		{ type: 'warning' }
	);
	if (!isDrawerScopeUnchanged(targetWsId, scopeGen) || orgDrawerSubjectId.value !== subjectId) return;
	orgDrawerSaving.value = true;
	try {
		const res = await workspaceApi.removeOrgSubjectMember(
			orgDrawerType.value,
			subjectId,
			member.id
		);
		if (!isDrawerScopeUnchanged(targetWsId, scopeGen) || orgDrawerSubjectId.value !== subjectId) return;
		orgDrawerMembers.value = res.members || [];
		ElMessage.success(t('message.bubu.workspaces.orgMemberRemoved'));
		emit('refresh-org-directory');
	} finally {
		if (isDrawerScopeUnchanged(targetWsId, scopeGen)) orgDrawerSaving.value = false;
	}
}

defineExpose({ resetWorkspaceState });
</script>

<template>
	<div>
		<div style="display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 12px">
			<el-radio-group v-model="rbacScopeMode" size="small">
				<el-radio-button value="linked">
					{{
						t('message.bubu.workspaces.scopeLinked', {
							depts: linkedOrgDepts.length,
							roles: linkedOrgRoles.length,
						})
					}}
				</el-radio-button>
				<el-radio-button value="all">
					{{
						t('message.bubu.workspaces.scopeAll', {
							depts: orgDepts.length,
							roles: orgRoles.length,
						})
					}}
				</el-radio-button>
			</el-radio-group>
			<div v-if="canManageSelectedWorkspace" style="display: flex; gap: 8px; flex-wrap: wrap">
				<el-button size="small" plain @click="emit('go-teams')">
					{{ t('message.bubu.workspaces.goBindTeamsBtn') }}
				</el-button>
				<el-button size="small" type="primary" plain @click="emit('open-create-grant')">
					+ {{ t('message.bubu.workspaces.addWsGrantBtn') }}
				</el-button>
			</div>
		</div>
		<p class="page-desc" style="margin-bottom: 12px">
			{{ t('message.bubu.workspaces.rbacIntro') }}
		</p>
		<div style="margin-bottom: 16px">
			<div class="section-sub-title" style="margin-bottom: 8px">
				{{
					rbacScopeMode === 'linked'
						? t('message.bubu.workspaces.linkedDeptsHeading', { count: displayedOrgDepts.length })
						: t('message.bubu.workspaces.allDeptsHeading', { count: displayedOrgDepts.length })
				}}
			</div>
			<el-table
				:data="displayedOrgDepts"
				size="small"
				border
				:row-class-name="() => 'dblclick-row'"
				@row-dblclick="(row: OrgDeptItem) => openOrgSubjectDrawer('dept', row)"
			>
				<template #empty>
					<div class="empty-org-hint">
						{{ t('message.bubu.workspaces.emptyDeptsText') }}
						<el-button link type="primary" @click="rbacScopeMode = 'all'">
							{{ t('message.bubu.workspaces.viewAllDeptsBtn') }}
						</el-button>
						<el-button v-if="canManageSelectedWorkspace" link type="primary" @click="emit('open-create-grant')">
							+ {{ t('message.bubu.workspaces.configDeptGrantBtn') }}
						</el-button>
					</div>
				</template>
				<el-table-column prop="full_name" :label="t('message.bubu.workspaces.colDeptPath')" min-width="190" />
				<el-table-column :label="t('message.bubu.workspaces.colDeptUsers')" width="155" align="center">
					<template #default="{ row }">
						<el-button link type="primary" @click.stop="openOrgSubjectDrawer('dept', row)">
							{{ t('message.bubu.workspaces.personCount', { count: row.user_count }) }}
						</el-button>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colAutoGrant')" min-width="160">
					<template #default="{ row }">
						<el-tag
							v-for="g in deptGrantMap.get(row.id) || []"
							:key="`${g.subject_id}-${g.role_code}`"
							size="small"
							type="primary"
							effect="light"
							style="margin-right: 4px"
						>
							{{
								g.include_children !== false
									? t('message.bubu.workspaces.roleWithChildren', {
											role: roleLabelMap[g.role_code] || g.role_code,
										})
									: roleLabelMap[g.role_code] || g.role_code
							}}
						</el-tag>
						<span v-if="!(deptGrantMap.get(row.id)?.length)" class="muted-placeholder">
							{{ t('message.bubu.workspaces.noAutoGrant') }}
						</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colLinkedTeams')" min-width="190">
					<template #default="{ row }">
						<el-tag
							v-for="team in row.linked_teams || []"
							:key="team.id"
							size="small"
							type="success"
							style="margin-right: 4px"
						>
							{{ team.name }}
						</el-tag>
						<span v-if="!(row.linked_teams?.length)" class="muted-placeholder">
							{{ t('message.bubu.workspaces.noLinkedTeam') }}
						</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colActions')" width="120" align="center">
					<template #default="{ row }">
						<el-button link type="primary" @click.stop="openOrgSubjectDrawer('dept', row)">
							{{ t('message.bubu.workspaces.viewMembersBtn') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>
		</div>
		<div>
			<div class="section-sub-title" style="margin-bottom: 8px">
				{{
					rbacScopeMode === 'linked'
						? t('message.bubu.workspaces.linkedRolesHeading', { count: displayedOrgRoles.length })
						: t('message.bubu.workspaces.allRolesHeading', { count: displayedOrgRoles.length })
				}}
			</div>
			<el-table
				:data="displayedOrgRoles"
				size="small"
				border
				:row-class-name="() => 'dblclick-row'"
				@row-dblclick="(row: OrgRoleItem) => openOrgSubjectDrawer('role', row)"
			>
				<template #empty>
					<div class="empty-org-hint">
						{{ t('message.bubu.workspaces.emptyRolesText') }}
						<el-button link type="primary" @click="rbacScopeMode = 'all'">
							{{ t('message.bubu.workspaces.viewAllRolesBtn') }}
						</el-button>
						<el-button v-if="canManageSelectedWorkspace" link type="primary" @click="emit('open-create-grant')">
							+ {{ t('message.bubu.workspaces.configRoleGrantBtn') }}
						</el-button>
					</div>
				</template>
				<el-table-column prop="name" :label="t('message.bubu.workspaces.colRoleName')" min-width="150" />
				<el-table-column prop="key" :label="t('message.bubu.workspaces.colRoleKey')" width="140" />
				<el-table-column :label="t('message.bubu.workspaces.colRoleUsers')" width="110" align="center">
					<template #default="{ row }">
						<el-button link type="primary" @click.stop="openOrgSubjectDrawer('role', row)">
							{{ t('message.bubu.workspaces.personCount', { count: row.user_count }) }}
						</el-button>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colAutoGrant')" min-width="140">
					<template #default="{ row }">
						<el-tag
							v-for="g in roleGrantMap.get(row.id) || []"
							:key="`${g.subject_id}-${g.role_code}`"
							size="small"
							type="primary"
							effect="light"
							style="margin-right: 4px"
						>
							{{ roleLabelMap[g.role_code] || g.role_code }}
						</el-tag>
						<span v-if="!(roleGrantMap.get(row.id)?.length)" class="muted-placeholder">
							{{ t('message.bubu.workspaces.noAutoGrant') }}
						</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colLinkedTeams')" min-width="190">
					<template #default="{ row }">
						<el-tag
							v-for="team in row.linked_teams || []"
							:key="team.id"
							size="small"
							type="warning"
							style="margin-right: 4px"
						>
							{{ team.name }}
						</el-tag>
						<span v-if="!(row.linked_teams?.length)" class="muted-placeholder">
							{{ t('message.bubu.workspaces.noLinkedTeam') }}
						</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colActions')" width="120" align="center">
					<template #default="{ row }">
						<el-button link type="primary" @click.stop="openOrgSubjectDrawer('role', row)">
							{{ t('message.bubu.workspaces.viewMembersBtn') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>
		</div>

		<el-drawer
			v-model="orgDrawerVisible"
			:title="
				orgDrawerType === 'dept'
					? t('message.bubu.workspaces.orgDrawerDeptTitle', { name: orgDrawerSubjectName })
					: t('message.bubu.workspaces.orgDrawerRoleTitle', { name: orgDrawerSubjectName })
			"
			size="640px"
			destroy-on-close
		>
			<el-alert
				v-if="!orgDrawerCanManage"
				type="info"
				:closable="false"
				show-icon
				style="margin-bottom: 12px"
				:title="t('message.bubu.workspaces.orgDrawerReadOnlyAlert')"
			/>
			<div v-else style="display: flex; gap: 8px; margin-bottom: 14px">
				<el-select
					v-model="orgDrawerAddUserIds"
					multiple
					filterable
					collapse-tags
					collapse-tags-tooltip
					:placeholder="
						orgDrawerType === 'dept'
							? t('message.bubu.workspaces.orgDrawerAddDeptPlaceholder')
							: t('message.bubu.workspaces.orgDrawerAddRolePlaceholder')
					"
					style="flex: 1"
				>
					<el-option
						v-for="u in orgDrawerCandidateUsers"
						:key="u.id"
						:label="`${u.name} (${u.username})${u.dept_name ? ' · ' + u.dept_name : ''}`"
						:value="u.id"
					/>
				</el-select>
				<el-button
					type="primary"
					:loading="orgDrawerSaving"
					:disabled="!orgDrawerAddUserIds.length"
					@click="handleAddOrgSubjectMembers"
				>
					+ {{ t('message.bubu.workspaces.addMembersBtn') }}
				</el-button>
			</div>

			<div class="org-member-count">
				{{
					orgDrawerType === 'dept'
						? t('message.bubu.workspaces.orgDrawerMemberCountWithSub', { count: orgDrawerMembers.length })
						: t('message.bubu.workspaces.orgDrawerMemberCount', { count: orgDrawerMembers.length })
				}}
			</div>

			<el-table v-loading="orgDrawerLoading" :data="orgDrawerMembers" border size="small">
				<el-table-column :label="t('message.bubu.workspaces.colMember')" min-width="150">
					<template #default="{ row }">
						<div style="font-weight: 600">{{ row.name }}</div>
						<div class="muted-sub">{{ row.username }}</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colDepartment')" min-width="150">
					<template #default="{ row }">
						<span v-if="row.dept_name">{{ row.dept_name }}</span>
						<span v-else class="muted-placeholder">{{ t('message.bubu.workspaces.unassignedDept') }}</span>
						<el-tag
							v-if="orgDrawerType === 'dept' && !row.is_direct"
							size="small"
							type="info"
							effect="plain"
							style="margin-left: 4px"
						>
							{{ t('message.bubu.workspaces.subDeptTag') }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.workspaces.colRoles')" min-width="140">
					<template #default="{ row }">
						<el-tag
							v-for="rn in row.role_names || []"
							:key="rn"
							size="small"
							effect="plain"
							style="margin: 2px"
						>
							{{ rn }}
						</el-tag>
						<span v-if="!(row.role_names?.length)" class="muted-placeholder">-</span>
					</template>
				</el-table-column>
				<el-table-column v-if="orgDrawerCanManage" :label="t('message.bubu.workspaces.colActions')" width="84" align="center">
					<template #default="{ row }">
						<el-button
							link
							type="danger"
							:loading="orgDrawerSaving"
							@click="handleRemoveOrgSubjectMember(row)"
						>
							{{ t('message.bubu.domain.actions.remove') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>
		</el-drawer>
	</div>
</template>

<style scoped lang="scss">
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #6b7280);
}
.section-sub-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.muted-placeholder {
	font-size: 12px;
	color: var(--ah-ink-muted, #9ca3af);
}
.muted-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.empty-org-hint {
	padding: 18px 0;
	color: var(--ah-ink-muted, #64748b);
	font-size: 13px;
}
.org-member-count {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-bottom: 8px;
}
</style>
