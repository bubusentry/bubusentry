<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
	notificationApi,
	oncallApi,
	type EscalationPolicyItem,
	type MyShiftBlock,
	type NotificationChannelItem,
	type OnCallScheduleItem,
} from '/@/api/bubusentry/oncall';
import {
	workspaceApi,
	type OrgDeptItem,
	type OrgRoleItem,
	type OrgUserItem,
	type TeamItem,
	type WorkspaceMemberItem,
} from '/@/api/bubusentry/workspace';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import OnCallSchedulesTab from './OnCallSchedulesTab.vue';
import OnCallPoliciesTab from './OnCallPoliciesTab.vue';
import MyOnCallTab from './MyOnCallTab.vue';
import ServiceCalendarTab from './ServiceCalendarTab.vue';
import ConfigHealthBanner from '/@/components/bubusentry/ConfigHealthBanner.vue';

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const activeTab = useRouteTab<'schedules' | 'my' | 'calendars' | 'policies'>('schedules', [
	'schedules',
	'my',
	'calendars',
	'policies',
]);

const schedulesTabRef = ref<InstanceType<typeof OnCallSchedulesTab> | null>(null);
const policiesTabRef = ref<InstanceType<typeof OnCallPoliciesTab> | null>(null);
const serviceCalendarTabRef = ref<InstanceType<typeof ServiceCalendarTab> | null>(null);
const myOnCallTabRef = ref<InstanceType<typeof MyOnCallTab> | null>(null);
const healthBannerRef = ref<InstanceType<typeof ConfigHealthBanner> | null>(null);

function handleSelectHealthTab(tab: string) {
	if (tab === 'schedules' || tab === 'my' || tab === 'calendars' || tab === 'policies') {
		activeTab.value = tab;
	}
}

async function handleMutationRefresh() {
	await fetchAll();
	healthBannerRef.value?.refresh?.();
}

const loading = ref(false);
const detailScopeGen = ref(0);
let workspaceScopeGen = 0;
let fetchGen = 0;
let policiesFetchGen = 0;
const schedules = ref<OnCallScheduleItem[]>([]);
const selectedSchedule = ref<OnCallScheduleItem | null>(null);
const policies = ref<EscalationPolicyItem[]>([]);
const policiesTotal = ref(0);
const policiesPage = ref(1);
const policiesPageSize = ref(20);
const policiesSearch = ref('');
const channels = ref<NotificationChannelItem[]>([]);
const teams = ref<TeamItem[]>([]);
const members = ref<WorkspaceMemberItem[]>([]);
const orgDepts = ref<OrgDeptItem[]>([]);
const orgRoles = ref<OrgRoleItem[]>([]);
const orgUsers = ref<OrgUserItem[]>([]);
const orgTeamsMap = ref<Record<number, number[]>>({});

function invalidateWorkspaceState() {
	workspaceScopeGen += 1;
	fetchGen += 1;
	policiesFetchGen += 1;
	detailScopeGen.value += 1;
	loading.value = false;
	schedules.value = [];
	selectedSchedule.value = null;
	policies.value = [];
	policiesTotal.value = 0;
	channels.value = [];
	teams.value = [];
	members.value = [];
	orgDepts.value = [];
	orgRoles.value = [];
	orgUsers.value = [];
	orgTeamsMap.value = {};
	schedulesTabRef.value?.clearDetail?.();
	policiesTabRef.value?.resetWorkspaceState?.();
	serviceCalendarTabRef.value?.resetWorkspaceState?.();
	myOnCallTabRef.value?.resetWorkspaceState?.();
}

async function fetchPolicies(resetPage = false) {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	const gen = ++policiesFetchGen;
	if (resetPage) policiesPage.value = 1;
	const params: Record<string, any> = { page: policiesPage.value, page_size: policiesPageSize.value };
	if (policiesSearch.value.trim()) params.search = policiesSearch.value.trim();
	const pRes = await oncallApi.listPolicies(params);
	if (gen !== policiesFetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
	policies.value = pRes.results || [];
	policiesTotal.value = pRes.count || 0;
}

async function fetchAll() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) {
		invalidateWorkspaceState();
		return;
	}
	const gen = ++fetchGen;
	loading.value = true;
	try {
		const [sRes, pRes, cRes, tRes, mRes, orgRes] = await Promise.all([
			oncallApi.listSchedules({ page_size: 100 }),
			oncallApi.listPolicies({ page: policiesPage.value, page_size: policiesPageSize.value }),
			notificationApi.listChannels({ page_size: 100 }),
			workspaceApi.listTeams(wsId, { page_size: 100 }),
			workspaceApi.listMembers(wsId, { page_size: 100 }),
			workspaceApi.orgDirectory(wsId),
		]);
		if (gen !== fetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
		schedules.value = sRes.results || [];
		policies.value = pRes.results || [];
		policiesTotal.value = pRes.count || 0;
		channels.value = cRes.results || [];
		teams.value = tRes.results || [];
		members.value = mRes.results || [];
		orgDepts.value = orgRes.depts || [];
		orgRoles.value = orgRes.roles || [];
		orgUsers.value = orgRes.users || [];
		orgTeamsMap.value = Object.fromEntries(
			(orgRes.teams || []).map((t) => [t.id, t.effective_user_ids || []])
		);

		const preserved = selectedSchedule.value
			? schedules.value.find((s) => s.id === selectedSchedule.value?.id) || null
			: null;
		selectedSchedule.value = preserved || schedules.value[0] || null;
		detailScopeGen.value += 1;
		if (!selectedSchedule.value) {
			schedulesTabRef.value?.clearDetail?.();
		}
	} finally {
		if (gen === fetchGen) loading.value = false;
	}
}

function handleOpenScheduleFromMy(scheduleId: number) {
	const hit = schedules.value.find((s) => s.id === scheduleId);
	if (hit) {
		selectedSchedule.value = hit;
		activeTab.value = 'schedules';
	}
}

function handleRequestOverrideFromMy(shift: MyShiftBlock) {
	const hit = schedules.value.find((s) => s.id === shift.schedule_id);
	if (hit) {
		selectedSchedule.value = hit;
		activeTab.value = 'schedules';
		schedulesTabRef.value?.openOverrideForShift(shift);
	}
}

watch(
	() => workspaceStore.activeWorkspaceId,
	() => {
		invalidateWorkspaceState();
		fetchAll();
	}
);

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await fetchAll();
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.oncall.pageTitle') }}</h2>
				<p class="page-desc">{{ t('message.bubu.oncall.pageDesc') }}</p>
			</div>
			<div v-if="canConfigure">
				<el-button v-if="activeTab === 'schedules'" type="primary" @click="schedulesTabRef?.openCreateSchedule()">
					{{ t('message.bubu.oncall.btnNewSchedule') }}
				</el-button>
				<el-button v-else-if="activeTab === 'policies'" type="primary" @click="policiesTabRef?.openCreatePolicy()">
					{{ t('message.bubu.oncall.btnNewPolicy') }}
				</el-button>
				<el-button v-else-if="activeTab === 'calendars'" type="primary" @click="serviceCalendarTabRef?.openCreateCalendar()">
					{{ t('message.bubu.oncall.btnNewCalendar') }}
				</el-button>
			</div>
		</header>

		<ConfigHealthBanner
			ref="healthBannerRef"
			domain="oncall"
			:can-configure="canConfigure"
			:active-tab="activeTab"
			@select-tab="handleSelectHealthTab"
		/>

		<el-tabs v-model="activeTab" class="main-tabs" v-loading="loading">
			<el-tab-pane :label="t('message.bubu.oncall.tabSchedules')" name="schedules">
				<OnCallSchedulesTab
					ref="schedulesTabRef"
					v-model:selected-schedule="selectedSchedule"
					:scope-gen="detailScopeGen"
					:schedules="schedules"
					:channels="channels"
					:teams="teams"
					:members="members"
					:org-depts="orgDepts"
					:org-roles="orgRoles"
					:org-users="orgUsers"
					:org-teams-map="orgTeamsMap"
					:can-handle="canHandle"
					:can-configure="canConfigure"
					@refresh-all="handleMutationRefresh"
				/>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.oncall.tabPolicies')" name="policies">
				<OnCallPoliciesTab
					ref="policiesTabRef"
					v-model:page="policiesPage"
					v-model:page-size="policiesPageSize"
					v-model:search="policiesSearch"
					:policies="policies"
					:total="policiesTotal"
					:schedules="schedules"
					:channels="channels"
					:teams="teams"
					:org-depts="orgDepts"
					:org-roles="orgRoles"
					:org-users="orgUsers"
					:can-configure="canConfigure"
					:get-workspace-scope-gen="() => workspaceScopeGen"
					@fetch="fetchPolicies"
					@refresh-all="handleMutationRefresh"
				/>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.oncall.tabMy')" name="my">
				<el-card shadow="never" class="table-card">
					<MyOnCallTab
						ref="myOnCallTabRef"
						:get-workspace-scope-gen="() => workspaceScopeGen"
						@open-schedule="handleOpenScheduleFromMy"
						@request-override="handleRequestOverrideFromMy"
					/>
				</el-card>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.oncall.tabCalendars')" name="calendars">
				<el-card shadow="never" class="table-card">
					<ServiceCalendarTab
						ref="serviceCalendarTabRef"
						:get-workspace-scope-gen="() => workspaceScopeGen"
					/>
				</el-card>
			</el-tab-pane>
		</el-tabs>
	</div>
</template>

<style scoped lang="scss">
.bubusentry-page {
	padding: 20px 22px;
	min-height: calc(100vh - 96px);
}
.page-head {
	display: flex;
	align-items: flex-start;
	justify-content: space-between;
	gap: 12px;
	margin-bottom: 14px;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 600;
}
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
}
</style>
