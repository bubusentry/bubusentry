<script setup lang="ts">
import { computed, nextTick, onActivated, onDeactivated, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	routingApi,
	topologyApi,
	type RoutingRuleItem,
	type TopologyGraphItem,
} from '/@/api/bubusentry/incident';
import {
	notificationApi,
	oncallApi,
	type EscalationPolicyItem,
	type NotificationChannelItem,
	type OnCallScheduleItem,
	type ServiceCalendarItem,
} from '/@/api/bubusentry/oncall';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import {
	workspaceApi,
	type OrgDeptItem,
	type OrgRoleItem,
	type OrgUserItem,
	type TeamItem,
} from '/@/api/bubusentry/workspace';
import { useWorkspaceStore } from '/@/stores/workspace';
import { consumeRuleDraftPrefill } from '/@/utils/ruleDraftPrefill';
import RoutingRuleDialog from './RoutingRuleDialog.vue';
import RoutingReplayDrawer from './RoutingReplayDrawer.vue';
import ConfigHealthBanner from '/@/components/bubusentry/ConfigHealthBanner.vue';
import PipelineSimulatorDrawer from '/@/components/bubusentry/PipelineSimulatorDrawer.vue';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const loading = ref(false);
const rules = ref<RoutingRuleItem[]>([]);
const rulesTotal = ref(0);
const rulesPage = ref(1);
const rulesPageSize = ref(20);
const searchQuery = ref('');

const policies = ref<EscalationPolicyItem[]>([]);
const schedules = ref<OnCallScheduleItem[]>([]);
const calendars = ref<ServiceCalendarItem[]>([]);
const channels = ref<NotificationChannelItem[]>([]);
const teams = ref<TeamItem[]>([]);
const orgDepts = ref<OrgDeptItem[]>([]);
const orgRoles = ref<OrgRoleItem[]>([]);
const orgUsers = ref<OrgUserItem[]>([]);
const topologyGraphs = ref<TopologyGraphItem[]>([]);

const ruleDialogRef = ref<InstanceType<typeof RoutingRuleDialog> | null>(null);
const replayDrawerRef = ref<InstanceType<typeof RoutingReplayDrawer> | null>(null);
const simulatorDrawerRef = ref<InstanceType<typeof PipelineSimulatorDrawer> | null>(null);
const healthBannerRef = ref<InstanceType<typeof ConfigHealthBanner> | null>(null);

const targetTypeLabel = computed<Record<string, string>>(() => ({
	escalation_policy: t('message.bubu.routing.targetTypeEscalationPolicy'),
	schedule: t('message.bubu.routing.targetTypeSchedule'),
	team: t('message.bubu.routing.targetTypeTeam'),
	dept: t('message.bubu.routing.targetTypeDept'),
	role: t('message.bubu.routing.targetTypeRole'),
	users: t('message.bubu.routing.targetTypeUsers'),
}));

const crossTeamPolicyShortLabel = computed<Record<string, string>>(() => ({
	merge_keep_owner: t('message.bubu.routing.crossTeamShortMergeKeepOwner'),
	link_only: t('message.bubu.routing.crossTeamShortLinkOnly'),
	merge_notify_both: t('message.bubu.routing.crossTeamShortMergeNotifyBoth'),
}));

const channelActiveMap = computed<Record<number, boolean>>(() =>
	Object.fromEntries(channels.value.map((c) => [c.id, Boolean(c.is_active)]))
);

function isNotifyChannelActive(ch: { id: number; is_active?: boolean }): boolean {
	if (typeof ch.is_active === 'boolean') return ch.is_active;
	if (ch.id in channelActiveMap.value) return channelActiveMap.value[ch.id];
	return true;
}

function formatRuleTargetSummary(row: RoutingRuleItem): string {
	if (row.target_type === 'escalation_policy') return row.escalation_policy_name || t('message.bubu.routing.unbound');
	if (row.target_type === 'schedule') return row.target_schedule_name || t('message.bubu.routing.unbound');
	if (row.target_type === 'team') return row.target_team_name || t('message.bubu.routing.unbound');
	if (row.target_type === 'dept') {
		return (
			(row.target_depts_info || []).map((d) => d.name).join(t('message.bubu.routing.listSeparator')) ||
			t('message.bubu.routing.deptCount', { count: row.target_dept_ids?.length || 0 })
		);
	}
	if (row.target_type === 'role') {
		return (
			(row.target_roles_info || []).map((r) => r.name).join(t('message.bubu.routing.listSeparator')) ||
			t('message.bubu.routing.roleCount', { count: row.target_role_ids?.length || 0 })
		);
	}
	return t('message.bubu.routing.userCount', { count: row.target_user_ids?.length || 0 });
}

async function fetchRules(resetPage = false) {
	if (resetPage) rulesPage.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: rulesPage.value, page_size: rulesPageSize.value };
		if (searchQuery.value.trim()) params.search = searchQuery.value.trim();
		const rRes = await routingApi.list(params);
		rules.value = rRes.results || [];
		rulesTotal.value = rRes.count || 0;
	} finally {
		loading.value = false;
	}
}

async function fetchAll(resetPage = false) {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	if (resetPage) rulesPage.value = 1;
	loading.value = true;
	try {
		const ruleParams: Record<string, any> = { page: rulesPage.value, page_size: rulesPageSize.value };
		if (searchQuery.value.trim()) ruleParams.search = searchQuery.value.trim();
		const [rRes, pRes, sRes, calRes, cRes, tRes, orgRes, tgRes] = await Promise.all([
			routingApi.list(ruleParams),
			oncallApi.listPolicies({ page_size: 100 }),
			oncallApi.listSchedules({ page_size: 100 }),
			oncallApi.listCalendars({ page_size: 100 }),
			notificationApi.listChannels({ page_size: 100 }),
			workspaceApi.listTeams(wsId),
			workspaceApi.orgDirectory(wsId),
			topologyApi.listGraphs({ page_size: 100 }).catch(() => ({ results: [] })),
		]);
		rules.value = rRes.results || [];
		rulesTotal.value = rRes.count || 0;
		policies.value = pRes.results || [];
		schedules.value = sRes.results || [];
		calendars.value = calRes.results || [];
		channels.value = cRes.results || [];
		teams.value = tRes.results || [];
		orgDepts.value = orgRes.depts || [];
		orgRoles.value = orgRes.roles || [];
		orgUsers.value = orgRes.users || [];
		topologyGraphs.value = tgRes.results || [];
	} finally {
		loading.value = false;
	}
}

async function handleRuleSaved() {
	await fetchAll();
	healthBannerRef.value?.refresh?.();
}

async function toggleActive(row: RoutingRuleItem) {
	await routingApi.update(row.id, { is_active: row.is_active });
	ElMessage.success(row.is_active ? t('message.bubu.routing.ruleEnabled') : t('message.bubu.routing.ruleDisabled'));
	healthBannerRef.value?.refresh?.();
}

async function removeRule(row: RoutingRuleItem) {
	await ElMessageBox.confirm(
		t('message.bubu.routing.deleteConfirm', { name: row.name }),
		t('message.bubu.routing.deleteTitle'),
		{ type: 'warning' }
	);
	await routingApi.remove(row.id);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchAll();
	healthBannerRef.value?.refresh?.();
}

async function applyPendingPrefill() {
	if (!route.query.prefill) return;
	const wsId = workspaceStore.activeWorkspaceId;
	const draft = consumeRuleDraftPrefill('routing', wsId);
	const nextQuery = { ...route.query };
	delete nextQuery.prefill;
	router.replace({ path: '/bubusentry/routing', query: nextQuery });
	if (!draft || !canConfigure.value) return;
	await nextTick();
	ruleDialogRef.value?.openCreate({
		name: draft.suggestedName,
		matchers: draft.matchers,
		sourceLabel: draft.sourceLabel,
	});
}

watch(
	() => workspaceStore.activeWorkspaceId,
	() => {
		ruleDialogRef.value?.close?.();
		fetchAll();
	}
);

watch(
	() => route.query.prefill,
	(val) => {
		if (val && route.path === '/bubusentry/routing' && workspaceStore.activeWorkspaceId) {
			applyPendingPrefill();
		}
	}
);

onDeactivated(() => {
	ruleDialogRef.value?.close?.();
});

onActivated(() => {
	if (route.query.prefill && workspaceStore.activeWorkspaceId) {
		applyPendingPrefill();
	}
});

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await fetchAll();
	await applyPendingPrefill();
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div class="page-head-main">
				<h2 class="page-title">{{ t('message.bubu.routing.pageTitle') }}</h2>
				<p class="page-desc">{{ t('message.bubu.routing.pageDesc') }}</p>
			</div>
			<div class="page-head-actions">
				<TableSearchInput
					v-model="searchQuery"
					:placeholder="t('message.bubu.routing.searchPlaceholder')"
					width="196px"
					@search="fetchRules(true)"
				/>
				<el-button @click="simulatorDrawerRef?.open('normalized_event')">
					{{ t('message.bubu.simulator.entryBtn') }}
				</el-button>
				<el-button @click="replayDrawerRef?.open(null)">{{ t('message.bubu.routing.historicalReplayBtn') }}</el-button>
				<el-button v-if="canConfigure" type="primary" @click="ruleDialogRef?.openCreate()">
					{{ t('message.bubu.routing.newRuleBtn') }}
				</el-button>
			</div>
		</header>

		<ConfigHealthBanner ref="healthBannerRef" domain="routing" :can-configure="canConfigure" />

		<el-alert
			v-if="!loading && rulesTotal === 0 && !searchQuery.trim()"
			type="info"
			show-icon
			:closable="false"
			style="margin-bottom: 12px"
			:title="t('message.bubu.routing.emptyAlertTitle')"
			:description="t('message.bubu.routing.emptyAlertDesc')"
		/>

		<el-card shadow="never" class="table-card" v-loading="loading">
			<el-table
				:data="rules"
				stripe
				:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
				@row-dblclick="(row: RoutingRuleItem) => canConfigure && ruleDialogRef?.openEdit(row)"
			>
				<el-table-column prop="priority" :label="t('message.bubu.routing.colPriority')" width="72" align="center" />
				<el-table-column :label="t('message.bubu.routing.colRuleName')" min-width="180">
					<template #default="{ row }">
						<div class="rule-name">
							<b>{{ row.name }}</b>
							<el-tag v-if="row.is_default" size="small" type="info" effect="plain">
								{{ t('message.bubu.routing.defaultTag') }}
							</el-tag>
						</div>
						<div v-if="row.description" class="rule-sub">{{ row.description }}</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.routing.colMatchers')" min-width="165">
					<template #default="{ row }">
						<span v-if="row.is_default" class="muted">{{ t('message.bubu.routing.defaultMatcherHint') }}</span>
						<div v-else class="tag-wrap">
							<el-tag v-for="(m, i) in row.matchers" :key="i" size="small" type="info">
								{{ m.key }} {{ m.op }} {{ m.value }}
							</el-tag>
						</div>
						<div v-if="row.service_calendar_name && row.calendar_match_mode !== 'always'" style="margin-top: 4px">
							<el-tag size="small" :type="row.calendar_match_mode === 'in_hours' ? 'success' : 'warning'" effect="plain">
								{{
									row.calendar_match_mode === 'in_hours'
										? t('message.bubu.routing.calendarInHours')
										: t('message.bubu.routing.calendarOffHours')
								}}: {{ row.service_calendar_name }}
							</el-tag>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.routing.colGroupBy')" min-width="135">
					<template #default="{ row }">
						<div class="tag-wrap">
							<el-tag v-for="k in row.group_by_keys" :key="k" size="small" effect="plain">{{ k }}</el-tag>
						</div>
						<div v-if="row.topology_correlate_enabled" class="tag-wrap" style="margin-top: 4px">
							<el-tag size="small" type="success" effect="light">
								{{
									t('message.bubu.routing.topologyTag', {
										graph: row.topology_graph_name || t('message.bubu.routing.topologyAllGraphs'),
										hops: row.topology_max_hops || 2,
									})
								}}
							</el-tag>
							<el-tag
								v-if="row.topology_cross_team_policy"
								size="small"
								:type="row.topology_cross_team_policy === 'link_only' ? 'warning' : 'info'"
								effect="plain"
							>
								{{ crossTeamPolicyShortLabel[row.topology_cross_team_policy] || row.topology_cross_team_policy_label }}
							</el-tag>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.routing.colTargetAndChannel')" min-width="210">
					<template #default="{ row }">
						<div>
							<el-tag size="small" type="primary" effect="light">
								{{ targetTypeLabel[row.target_type] || row.target_type }}
							</el-tag>
							<span class="target-name">{{ formatRuleTargetSummary(row) }}</span>
						</div>
						<div v-if="row.notify_channels_info?.length" class="tag-wrap" style="margin-top: 4px">
							<el-tag
								v-for="ch in row.notify_channels_info"
								:key="ch.id"
								size="small"
								:type="isNotifyChannelActive(ch) ? 'success' : 'danger'"
								effect="plain"
								:class="{ 'channel-tag-disabled': !isNotifyChannelActive(ch) }"
							>
								<span :class="{ 'channel-name-disabled': !isNotifyChannelActive(ch) }">
									{{ t('message.bubu.routing.channelTagPrefix', { name: ch.name }) }}
								</span>
								<span v-if="!isNotifyChannelActive(ch)" class="channel-disabled-badge">
									· {{ t('message.bubu.routing.channelDisabledSuffix') }}
								</span>
							</el-tag>
						</div>
						<div v-else-if="row.effective_channel_count === 0" style="margin-top: 4px">
							<el-tag size="small" type="warning" effect="plain">{{ t('message.bubu.routing.noChannelTag') }}</el-tag>
						</div>
						<div v-if="row.notify_on_ack || row.notify_on_resolve" class="tag-wrap" style="margin-top: 4px">
							<el-tag v-if="row.notify_on_ack" size="small" type="info" effect="plain">
								{{ t('message.bubu.routing.ackSyncTag') }}
							</el-tag>
							<el-tag v-if="row.notify_on_resolve" size="small" type="info" effect="plain">
								{{ t('message.bubu.routing.resolveSyncTag') }}
							</el-tag>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.routing.colAutoResolve')" width="96" align="center">
					<template #default="{ row }">
						<el-tag size="small" :type="row.auto_resolve_on_alerts_resolved ? 'success' : 'info'">
							{{
								row.auto_resolve_on_alerts_resolved
									? t('message.bubu.routing.autoResolveOn')
									: t('message.bubu.routing.autoResolveManual')
							}}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.routing.colEnabled')" width="84" align="center">
					<template #default="{ row }">
						<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleActive(row)" />
					</template>
				</el-table-column>
				<el-table-column v-if="canConfigure" :label="t('message.bubu.routing.colActions')" width="112" fixed="right">
					<template #default="{ row }">
						<el-button link type="primary" @click.stop="ruleDialogRef?.openEdit(row)">
							{{ t('message.bubu.domain.actions.edit') }}
						</el-button>
						<el-button link type="danger" @click.stop="removeRule(row)">
							{{ t('message.bubu.domain.actions.delete') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				v-model:page="rulesPage"
				v-model:page-size="rulesPageSize"
				:total="rulesTotal"
				@change="fetchRules()"
			/>
		</el-card>

		<RoutingRuleDialog
			ref="ruleDialogRef"
			:can-configure="canConfigure"
			:policies="policies"
			:schedules="schedules"
			:calendars="calendars"
			:channels="channels"
			:teams="teams"
			:org-depts="orgDepts"
			:org-roles="orgRoles"
			:org-users="orgUsers"
			:topology-graphs="topologyGraphs"
			@saved="handleRuleSaved"
			@replay-draft="(draft) => replayDrawerRef?.open(draft)"
		/>

		<RoutingReplayDrawer ref="replayDrawerRef" />
		<PipelineSimulatorDrawer ref="simulatorDrawerRef" />
	</div>
</template>

<style scoped>
.bubusentry-page {
	padding: 18px 20px;
	background: var(--ah-bg, #f6f7f9);
	min-height: calc(100vh - 96px);
}
.page-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 14px;
	margin-bottom: 14px;
	flex-wrap: wrap;
}
.page-head-main {
	min-width: 240px;
	flex: 1;
}
.page-head-actions {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: nowrap;
	flex-shrink: 0;
}
@media (max-width: 1180px) {
	.page-head-actions {
		flex-wrap: wrap;
	}
}
.channel-tag-disabled {
	border-style: dashed;
}
.channel-name-disabled {
	text-decoration: line-through;
}
.channel-disabled-badge {
	margin-left: 3px;
	font-weight: 600;
}
.page-title {
	margin: 0;
	font-size: 18px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #6b7280);
}
.table-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 10px;
}
.rule-name {
	display: flex;
	align-items: center;
	gap: 6px;
}
.rule-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 2px;
}
.tag-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.target-name {
	margin-left: 6px;
	font-size: 13px;
	color: var(--ah-ink-secondary, #374151);
}
.muted {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
</style>
