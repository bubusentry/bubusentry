<script setup lang="ts">
import { computed, onDeactivated, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	actionItemApi,
	insightApi,
	postmortemApi,
	type ActionItemStatus,
	type ActionItemSummary,
	type PostmortemActionItem,
	type PostmortemItem,
	type PostmortemStatus,
} from '/@/api/bubusentry/insights';
import { workspaceApi, type OrgDeptItem, type OrgUserItem, type WorkspaceMemberItem } from '/@/api/bubusentry/workspace';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import { SEVERITY_COLORS } from '/@/constants/bubusentry';
import { formatDateTime } from '/@/utils/bubusentryFormat';
import PostmortemReportsTab from './PostmortemReportsTab.vue';
import PostmortemActionsTab from './PostmortemActionsTab.vue';
import PostmortemEditorDrawer from './PostmortemEditorDrawer.vue';
import PostmortemActionDialogs from './PostmortemActionDialogs.vue';
import PostmortemUtilityDialogs from './PostmortemUtilityDialogs.vue';
import type { OrgTeamBrief, SelectableUser } from './postmortemUtils';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const activeTab = useRouteTab<'reports' | 'actions'>('reports', ['reports', 'actions']);
const members = ref<WorkspaceMemberItem[]>([]);
const orgUsers = ref<OrgUserItem[]>([]);
const orgTeams = ref<OrgTeamBrief[]>([]);
const orgDepts = ref<OrgDeptItem[]>([]);
const aiConfigured = ref(false);
const reminderChannelId = ref<number | null>(null);

const editorDrawerRef = ref<InstanceType<typeof PostmortemEditorDrawer> | null>(null);
const actionDialogsRef = ref<InstanceType<typeof PostmortemActionDialogs> | null>(null);
const utilityDialogsRef = ref<InstanceType<typeof PostmortemUtilityDialogs> | null>(null);

const selectableUsers = computed<SelectableUser[]>(() => {
	if (orgUsers.value.length > 0) return orgUsers.value;
	return members.value.map((m) => ({
		id: m.user_info.id,
		username: m.user_info.username,
		name: m.user_info.name || m.user_info.username,
		email: m.user_info.email || '',
		mobile: m.user_info.mobile || '',
		dept_id: null,
		dept_name: '',
		role_ids: [],
		role_names: [],
	}));
});

function createEmptySummary(): ActionItemSummary {
	return { total: 0, open: 0, in_progress: 0, done: 0, overdue: 0, mine_open: 0 };
}

// Post-mortems list
const pmLoading = ref(false);
const postmortems = ref<PostmortemItem[]>([]);
const pmTotal = ref(0);
const pmPage = ref(1);
const pmPageSize = ref(20);
const pmFilters = reactive({
	status: '',
	severity: '',
	search: '',
});

// Action Items list
const aiLoading = ref(false);
const actionItems = ref<PostmortemActionItem[]>([]);
const aiTotal = ref(0);
const aiPage = ref(1);
const aiPageSize = ref(20);
const aiSummary = ref<ActionItemSummary>(createEmptySummary());
const aiFilters = reactive({
	scope: 'all' as 'all' | 'mine' | 'overdue',
	status: '',
	priority: '',
	search: '',
});

let workspaceScopeGen = 0;
let metaFetchGen = 0;
let pmFetchGen = 0;
let aiFetchGen = 0;

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === workspaceStore.activeWorkspaceId && reqScopeGen === workspaceScopeGen;
}

function invalidateWorkspaceState() {
	workspaceScopeGen += 1;
	metaFetchGen += 1;
	pmFetchGen += 1;
	aiFetchGen += 1;
	editorDrawerRef.value?.close?.();
	actionDialogsRef.value?.closeAll?.();
	utilityDialogsRef.value?.closeAll?.();
	pmLoading.value = false;
	aiLoading.value = false;
	members.value = [];
	orgUsers.value = [];
	orgTeams.value = [];
	orgDepts.value = [];
	aiConfigured.value = false;
	reminderChannelId.value = null;
	postmortems.value = [];
	pmTotal.value = 0;
	pmPage.value = 1;
	actionItems.value = [];
	aiTotal.value = 0;
	aiPage.value = 1;
	aiSummary.value = createEmptySummary();
}

const rootCauseCategories = computed(() => [
	t('message.bubu.postmortems.rcCatCodeRelease'),
	t('message.bubu.postmortems.rcCatConfigChange'),
	t('message.bubu.postmortems.rcCatDatabase'),
	t('message.bubu.postmortems.rcCatCapacity'),
	t('message.bubu.postmortems.rcCatThirdParty'),
	t('message.bubu.postmortems.rcCatNetwork'),
	t('message.bubu.postmortems.rcCatMonitoringGap'),
	t('message.bubu.postmortems.rcCatHumanError'),
	t('message.bubu.postmortems.rcCatOther'),
]);

const actionCategories = computed(() => [
	t('message.bubu.postmortems.actionCatCodeFix'),
	t('message.bubu.postmortems.actionCatReleaseGate'),
	t('message.bubu.postmortems.actionCatMonitoring'),
	t('message.bubu.postmortems.actionCatArchitecture'),
	t('message.bubu.postmortems.actionCatCapacity'),
	t('message.bubu.postmortems.actionCatRunbook'),
]);

const pmStatusMeta = computed<Record<PostmortemStatus, { label: string; type: 'info' | 'warning' | 'success' }>>(() => ({
	draft: { label: t('message.bubu.postmortems.pmStatusDraft'), type: 'info' },
	in_review: { label: t('message.bubu.postmortems.pmStatusInReview'), type: 'warning' },
	published: { label: t('message.bubu.postmortems.pmStatusPublished'), type: 'success' },
}));

const actionStatusMeta = computed<
	Record<ActionItemStatus, { label: string; type: 'info' | 'warning' | 'success' | 'danger' }>
>(() => ({
	open: { label: t('message.bubu.postmortems.actionStatusOpen'), type: 'info' },
	in_progress: { label: t('message.bubu.postmortems.actionStatusInProgress'), type: 'warning' },
	done: { label: t('message.bubu.postmortems.actionStatusDone'), type: 'success' },
	wont_fix: { label: t('message.bubu.postmortems.actionStatusWontFix'), type: 'danger' },
}));

const sevColor: Record<string, string> = SEVERITY_COLORS;
const formatTime = (val?: string | null) => formatDateTime(val);

async function fetchMeta() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScopeGen = workspaceScopeGen;
	metaFetchGen += 1;
	const myFetch = metaFetchGen;
	const [mRes, dirRes, cfgRes] = await Promise.all([
		workspaceApi.listMembers(reqWsId).catch(() => ({ results: [] })),
		workspaceApi.orgDirectory(reqWsId).catch(() => null),
		insightApi.getConfig().catch(() => null),
	]);
	if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== metaFetchGen) return;
	members.value = mRes.results || [];
	orgUsers.value = dirRes?.users || [];
	orgTeams.value = dirRes?.teams || [];
	orgDepts.value = dirRes?.depts || [];
	aiConfigured.value = Boolean(cfgRes?.ai_configured);
	if (cfgRes) {
		reminderChannelId.value = cfgRes.action_reminder_channel ?? null;
	}
}

async function fetchPostmortems(resetPage = false) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScopeGen = workspaceScopeGen;
	if (resetPage) pmPage.value = 1;
	pmFetchGen += 1;
	const myFetch = pmFetchGen;
	pmLoading.value = true;
	try {
		const params: Record<string, any> = { page: pmPage.value, page_size: pmPageSize.value };
		if (pmFilters.status) params.status = pmFilters.status;
		if (pmFilters.severity) params.severity = pmFilters.severity;
		if (pmFilters.search.trim()) params.search = pmFilters.search.trim();
		const res = await postmortemApi.list(params);
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== pmFetchGen) return;
		postmortems.value = res.results || [];
		pmTotal.value = res.count || 0;
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === pmFetchGen) {
			pmLoading.value = false;
		}
	}
}

async function fetchActions(resetPage = false) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScopeGen = workspaceScopeGen;
	if (resetPage) aiPage.value = 1;
	aiFetchGen += 1;
	const myFetch = aiFetchGen;
	aiLoading.value = true;
	try {
		const params: Record<string, any> = { page: aiPage.value, page_size: aiPageSize.value };
		if (aiFilters.scope === 'mine') params.assignee = 'me';
		if (aiFilters.scope === 'overdue') params.overdue = '1';
		if (aiFilters.status) params.status = aiFilters.status;
		if (aiFilters.priority) params.priority = aiFilters.priority;
		if (aiFilters.search.trim()) params.search = aiFilters.search.trim();
		const [listRes, sumRes] = await Promise.all([actionItemApi.list(params), actionItemApi.summary()]);
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== aiFetchGen) return;
		actionItems.value = listRes.results || [];
		aiTotal.value = listRes.count || 0;
		aiSummary.value = sumRes;
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === aiFetchGen) {
			aiLoading.value = false;
		}
	}
}

async function openPmDrawer(pmOrId: PostmortemItem | number) {
	await editorDrawerRef.value?.open(pmOrId);
}

async function handleActionMutated() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScopeGen = workspaceScopeGen;
	await editorDrawerRef.value?.reloadActions();
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await Promise.all([fetchPostmortems(), fetchActions()]);
}

async function handleGenerated(pmId: number) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScopeGen = workspaceScopeGen;
	await fetchPostmortems();
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await openPmDrawer(pmId);
}

function jumpToReminderLogs(
	channelId?: number | null,
	opts?: { search?: string; actionItemId?: number; actionTitle?: string }
) {
	const query: Record<string, string> = { tab: 'logs' };
	if (channelId) query.channel = String(channelId);
	if (opts?.search) query.search = opts.search;
	if (opts?.actionItemId) query.action_item_id = String(opts.actionItemId);
	if (opts?.actionTitle) query.action_title = opts.actionTitle.slice(0, 48);
	router.push({ path: '/bubusentry/notifications', query });
}

async function deletePm(row: PostmortemItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canHandle.value) return;
	const reqScopeGen = workspaceScopeGen;
	await ElMessageBox.confirm(
		t('message.bubu.postmortems.deletePmConfirm', { title: row.title }),
		t('message.bubu.domain.feedback.confirmDeleteTitle'),
		{ type: 'warning' }
	);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await postmortemApi.remove(row.id);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	ElMessage.success(t('message.bubu.postmortems.pmDeleted'));
	if (editorDrawerRef.value?.getEditingPmId() === row.id) {
		editorDrawerRef.value.close();
	}
	await Promise.all([fetchPostmortems(), fetchActions()]);
}

async function quickToggleActionDone(row: PostmortemActionItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canHandle.value) return;
	const reqScopeGen = workspaceScopeGen;
	const nextStatus: ActionItemStatus = row.status === 'done' ? 'open' : 'done';
	await actionItemApi.update(row.id, { status: nextStatus });
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	ElMessage.success(
		nextStatus === 'done'
			? t('message.bubu.postmortems.actionMarkedDone')
			: t('message.bubu.postmortems.actionReopened')
	);
	await handleActionMutated();
}

async function deleteAction(row: PostmortemActionItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canHandle.value) return;
	const reqScopeGen = workspaceScopeGen;
	await ElMessageBox.confirm(
		t('message.bubu.postmortems.deleteActionConfirm', { title: row.title }),
		t('message.bubu.domain.feedback.confirmDeleteTitle'),
		{ type: 'warning' }
	);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await actionItemApi.remove(row.id);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	ElMessage.success(t('message.bubu.postmortems.actionDeleted'));
	await handleActionMutated();
}

function jumpToIncident(incidentId: number) {
	router.push({ path: '/bubusentry/incidents', query: { incident_id: String(incidentId) } });
}

async function handleRouteQuery() {
	const tab = route.query.tab;
	if (tab === 'actions') activeTab.value = 'actions';
	const pmId = Number(route.query.postmortem_id);
	if (pmId > 0) {
		await openPmDrawer(pmId);
	}
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		invalidateWorkspaceState();
		if (wsId) {
			fetchMeta();
			fetchPostmortems(true);
			fetchActions(true);
		}
	}
);

onDeactivated(() => {
	editorDrawerRef.value?.close?.();
	actionDialogsRef.value?.closeAll?.();
	utilityDialogsRef.value?.closeAll?.();
});

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (reqWsId) {
		const reqScopeGen = workspaceScopeGen;
		await Promise.all([fetchMeta(), fetchPostmortems(), fetchActions()]);
		if (isScopeValid(reqWsId, reqScopeGen)) {
			await handleRouteQuery();
		}
	}
});
</script>

<template>
	<div class="pm-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.postmortems.pageTitle') }}</h2>
				<p class="page-sub">{{ t('message.bubu.postmortems.pageDesc') }}</p>
			</div>
			<div class="head-actions">
				<el-button v-if="canConfigure" plain @click="utilityDialogsRef?.openReminderPolicy()">
					{{ t('message.bubu.postmortems.reminderPolicyBtn') }}
				</el-button>
				<el-button v-if="canHandle" type="primary" @click="utilityDialogsRef?.openGenerate()">
					{{ t('message.bubu.postmortems.generateFromIncidentBtn') }}
				</el-button>
			</div>
		</header>

		<section class="panel">
			<el-tabs v-model="activeTab">
				<el-tab-pane :label="t('message.bubu.postmortems.tabReports', { count: pmTotal })" name="reports">
					<PostmortemReportsTab
						v-model:page="pmPage"
						v-model:page-size="pmPageSize"
						v-model:status-filter="pmFilters.status"
						v-model:severity-filter="pmFilters.severity"
						v-model:search="pmFilters.search"
						:postmortems="postmortems"
						:loading="pmLoading"
						:total="pmTotal"
						:can-handle="canHandle"
						:sev-color="sevColor"
						:pm-status-meta="pmStatusMeta"
						:format-time="formatTime"
						@search="fetchPostmortems(true)"
						@refresh="fetchPostmortems()"
						@page-change="fetchPostmortems()"
						@open-drawer="openPmDrawer"
						@jump-incident="jumpToIncident"
						@open-markdown="(id) => utilityDialogsRef?.openMarkdownPreview(id)"
						@delete-pm="deletePm"
					/>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.postmortems.tabActions', { count: aiSummary.open + aiSummary.in_progress })" name="actions">
					<PostmortemActionsTab
						v-model:page="aiPage"
						v-model:page-size="aiPageSize"
						v-model:scope="aiFilters.scope"
						v-model:status-filter="aiFilters.status"
						v-model:priority-filter="aiFilters.priority"
						v-model:search="aiFilters.search"
						:action-items="actionItems"
						:loading="aiLoading"
						:total="aiTotal"
						:summary="aiSummary"
						:can-handle="canHandle"
						:has-postmortems="postmortems.length > 0"
						:reminder-channel-id="reminderChannelId"
						:sev-color="sevColor"
						:action-status-meta="actionStatusMeta"
						@search="fetchActions(true)"
						@refresh="fetchActions()"
						@page-change="fetchActions()"
						@create-action="actionDialogsRef?.openCreateAction()"
						@edit-action="(row) => actionDialogsRef?.openEditAction(row)"
						@open-pm-drawer="openPmDrawer"
						@jump-reminder-logs="({ channelId, actionItemId, actionTitle }) => jumpToReminderLogs(channelId, { actionItemId, actionTitle })"
						@remind-now="(row) => actionDialogsRef?.openRemindNow(row)"
						@toggle-done="quickToggleActionDone"
						@delete-action="deleteAction"
					/>
				</el-tab-pane>
			</el-tabs>
		</section>

		<PostmortemEditorDrawer
			ref="editorDrawerRef"
			:can-handle="canHandle"
			:ai-configured="aiConfigured"
			:selectable-users="selectableUsers"
			:root-cause-categories="rootCauseCategories"
			:pm-status-meta="pmStatusMeta"
			:action-status-meta="actionStatusMeta"
			:sev-color="sevColor"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="() => workspaceScopeGen"
			@saved="fetchPostmortems()"
			@open-markdown="(id) => utilityDialogsRef?.openMarkdownPreview(id)"
			@open-suggest="(pm) => actionDialogsRef?.openSuggestActions(pm)"
			@create-action="(pmId) => actionDialogsRef?.openCreateAction(pmId)"
			@edit-action="(row) => actionDialogsRef?.openEditAction(row)"
			@toggle-action-done="quickToggleActionDone"
			@delete-action="deleteAction"
		/>

		<PostmortemActionDialogs
			ref="actionDialogsRef"
			:can-handle="canHandle"
			:postmortems="postmortems"
			:editing-pm-id="editorDrawerRef?.getEditingPmId() ?? null"
			:selectable-users="selectableUsers"
			:org-teams="orgTeams"
			:org-depts="orgDepts"
			:action-categories="actionCategories"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="() => workspaceScopeGen"
			@mutated="handleActionMutated"
		/>

		<PostmortemUtilityDialogs
			ref="utilityDialogsRef"
			:selectable-users="selectableUsers"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="() => workspaceScopeGen"
			@generated="handleGenerated"
			@policy-saved="(chId) => (reminderChannelId = chId)"
			@scanned="fetchActions()"
			@jump-reminder-logs="(chId) => jumpToReminderLogs(chId)"
		/>
	</div>
</template>

<style scoped>
.pm-page {
	padding: 16px 20px;
	display: flex;
	flex-direction: column;
	gap: 14px;
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	gap: 16px;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.page-sub {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #64748b);
}
.panel {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	padding: 12px 16px 16px;
}
</style>
