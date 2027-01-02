<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	routingApi,
	type RoutingRuleItem,
	type RoutingTargetType,
	type TopologyCrossTeamPolicy,
	type TopologyGraphItem,
} from '/@/api/bubusentry/incident';
import type {
	EscalationPolicyItem,
	NotificationChannelItem,
	OnCallScheduleItem,
	ServiceCalendarItem,
} from '/@/api/bubusentry/oncall';
import type { MatcherItem } from '/@/api/bubusentry/alert';
import type { OrgDeptItem, OrgRoleItem, OrgUserItem, TeamItem } from '/@/api/bubusentry/workspace';
import MatcherEditor from '/@/components/bubusentry/MatcherEditor.vue';
import { severityLabel } from '/@/utils/bubuDomainI18n';

const props = defineProps<{
	canConfigure: boolean;
	policies: EscalationPolicyItem[];
	schedules: OnCallScheduleItem[];
	calendars: ServiceCalendarItem[];
	channels: NotificationChannelItem[];
	teams: TeamItem[];
	orgDepts: OrgDeptItem[];
	orgRoles: OrgRoleItem[];
	orgUsers: OrgUserItem[];
	topologyGraphs: TopologyGraphItem[];
}>();

const emit = defineEmits<{
	(e: 'saved'): void;
	(e: 'replay-draft', draft: Partial<RoutingRuleItem>): void;
}>();

const { t } = useI18n();

const dialogVisible = ref(false);
const editingId = ref<number | null>(null);
const prefillSource = ref('');
const commonGroupKeys = ['service', 'env', 'cluster', 'host', 'severity', 'integration_key'];

watch(
	dialogVisible,
	(val) => {
		if (!val) prefillSource.value = '';
	},
	{ flush: 'sync' }
);

const form = reactive({
	name: '',
	description: '',
	priority: 100,
	is_default: false,
	is_active: true,
	matchers: [{ key: 'severity', op: '=', value: 'P0' }] as MatcherItem[],
	group_by_keys: ['service', 'host'] as string[],
	group_wait_seconds: 30,
	group_interval_seconds: 300,
	topology_correlate_enabled: false,
	topology_max_hops: 2,
	topology_window_minutes: 15,
	topology_graph: null as number | null,
	topology_cross_team_policy: 'merge_keep_owner' as TopologyCrossTeamPolicy,
	auto_warroom_enabled: false,
	auto_warroom_severities: ['P0', 'P1'] as string[],
	auto_warroom_channel: null as number | null,
	target_type: 'escalation_policy' as RoutingTargetType,
	escalation_policy: null as number | null,
	target_schedule: null as number | null,
	target_team: null as number | null,
	target_dept_ids: [] as number[],
	target_role_ids: [] as number[],
	target_user_ids: [] as number[],
	notify_channel_ids: [] as number[],
	auto_resolve_on_alerts_resolved: false,
	notify_on_ack: false,
	notify_on_resolve: true,
	reopen_window_minutes: 15,
	service_calendar: null as number | null,
	calendar_match_mode: 'always' as 'always' | 'in_hours' | 'off_hours',
});

const routingConfigWarnings = computed(() => {
	const warns: string[] = [];
	if (form.target_type === 'escalation_policy' && !form.escalation_policy) {
		warns.push(t('message.bubu.routing.warnNoEscalationPolicy'));
	} else if (form.target_type === 'schedule' && !form.target_schedule) {
		warns.push(t('message.bubu.routing.warnNoSchedule'));
	} else if (form.target_type === 'team' && !form.target_team) {
		warns.push(t('message.bubu.routing.warnNoTeam'));
	} else if (form.target_type === 'dept' && form.target_dept_ids.length === 0) {
		warns.push(t('message.bubu.routing.warnNoDept'));
	} else if (form.target_type === 'role' && form.target_role_ids.length === 0) {
		warns.push(t('message.bubu.routing.warnNoRole'));
	} else if (form.target_type === 'users' && form.target_user_ids.length === 0) {
		warns.push(t('message.bubu.routing.warnNoUsers'));
	}

	let effectiveChCount = form.notify_channel_ids.length;
	if (form.target_type === 'schedule' && form.target_schedule) {
		const sc = props.schedules.find((s) => s.id === form.target_schedule);
		effectiveChCount += sc?.notify_channel_ids?.length || 0;
	} else if (form.target_type === 'escalation_policy' && form.escalation_policy) {
		const pol = props.policies.find((p) => p.id === form.escalation_policy);
		for (const st of pol?.steps || []) {
			effectiveChCount += st.notify_channel_ids?.length || 0;
			if (st.schedule) {
				const sc = props.schedules.find((s) => s.id === st.schedule);
				effectiveChCount += sc?.notify_channel_ids?.length || 0;
			}
		}
	}
	if (effectiveChCount === 0) {
		warns.push(t('message.bubu.routing.warnNoChannels'));
	}
	return warns;
});

function buildCurrentDraftPayload(): Partial<RoutingRuleItem> {
	return {
		...(editingId.value ? { id: editingId.value } : {}),
		name: form.name.trim() || t('message.bubu.routing.draftRuleDefaultName'),
		description: form.description.trim(),
		priority: form.priority,
		is_default: form.is_default,
		is_active: form.is_active,
		matchers: form.is_default ? [] : form.matchers,
		group_by_keys: form.group_by_keys,
		group_wait_seconds: form.group_wait_seconds,
		group_interval_seconds: form.group_interval_seconds,
		topology_correlate_enabled: form.topology_correlate_enabled,
		topology_max_hops: form.topology_max_hops,
		topology_window_minutes: form.topology_window_minutes,
		topology_graph: form.topology_correlate_enabled ? form.topology_graph : null,
		topology_cross_team_policy: form.topology_cross_team_policy,
		target_type: form.target_type,
		escalation_policy: form.target_type === 'escalation_policy' ? form.escalation_policy : null,
		target_schedule: form.target_type === 'schedule' ? form.target_schedule : null,
		target_team: form.target_type === 'team' ? form.target_team : null,
		target_dept_ids: form.target_type === 'dept' ? form.target_dept_ids : [],
		target_role_ids: form.target_type === 'role' ? form.target_role_ids : [],
		target_user_ids: form.target_type === 'users' ? form.target_user_ids : [],
		notify_channel_ids: form.notify_channel_ids,
		reopen_window_minutes: form.reopen_window_minutes,
		service_calendar: form.service_calendar,
		calendar_match_mode: form.service_calendar ? form.calendar_match_mode : 'always',
	};
}

function openCreate(prefill?: { name?: string; matchers?: MatcherItem[]; sourceLabel?: string }) {
	if (!props.canConfigure) return;
	editingId.value = null;
	form.name = prefill?.name ? String(prefill.name).trim() : '';
	form.description = '';
	form.priority = 100;
	form.is_default = false;
	form.is_active = true;
	form.matchers =
		prefill?.matchers && prefill.matchers.length > 0
			? prefill.matchers.map((m) => ({
					key: m.key,
					op: m.op,
					value: Array.isArray(m.value) ? m.value.join(',') : m.value,
				}))
			: [{ key: 'severity', op: 'in', value: 'P0,P1' }];
	prefillSource.value = prefill?.sourceLabel || '';
	form.group_by_keys = ['service', 'host'];
	form.group_wait_seconds = 30;
	form.group_interval_seconds = 300;
	form.topology_correlate_enabled = false;
	form.topology_max_hops = 2;
	form.topology_window_minutes = 15;
	form.topology_graph = null;
	form.topology_cross_team_policy = 'merge_keep_owner';
	form.auto_warroom_enabled = false;
	form.auto_warroom_severities = ['P0', 'P1'];
	form.auto_warroom_channel = null;
	form.target_type = 'escalation_policy';
	form.escalation_policy = props.policies[0]?.id ?? null;
	form.target_schedule = props.schedules[0]?.id ?? null;
	form.target_team = null;
	form.target_dept_ids = [];
	form.target_role_ids = [];
	form.target_user_ids = [];
	form.notify_channel_ids = props.channels.slice(0, 1).map((c) => c.id);
	form.auto_resolve_on_alerts_resolved = false;
	form.notify_on_ack = true;
	form.notify_on_resolve = true;
	form.reopen_window_minutes = 15;
	form.service_calendar = null;
	form.calendar_match_mode = 'always';
	dialogVisible.value = true;
}

function openEdit(row: RoutingRuleItem) {
	if (!props.canConfigure) return;
	prefillSource.value = '';
	editingId.value = row.id;
	form.name = row.name;
	form.description = row.description;
	form.priority = row.priority;
	form.is_default = row.is_default;
	form.is_active = row.is_active;
	form.matchers = (row.matchers || []).map((m) => ({ ...m }));
	form.group_by_keys = [...(row.group_by_keys || [])];
	form.group_wait_seconds = row.group_wait_seconds;
	form.group_interval_seconds = row.group_interval_seconds;
	form.topology_correlate_enabled = Boolean(row.topology_correlate_enabled);
	form.topology_max_hops = row.topology_max_hops ?? 2;
	form.topology_window_minutes = row.topology_window_minutes ?? 15;
	form.topology_graph = row.topology_graph ?? null;
	form.topology_cross_team_policy = (row.topology_cross_team_policy || 'merge_keep_owner') as TopologyCrossTeamPolicy;
	form.auto_warroom_enabled = Boolean(row.auto_warroom_enabled);
	form.auto_warroom_severities = row.auto_warroom_severities?.length ? [...row.auto_warroom_severities] : ['P0', 'P1'];
	form.auto_warroom_channel = row.auto_warroom_channel ?? null;
	form.target_type = row.target_type;
	form.escalation_policy = row.escalation_policy;
	form.target_schedule = row.target_schedule ?? null;
	form.target_team = row.target_team;
	form.target_dept_ids = [...(row.target_dept_ids || [])];
	form.target_role_ids = [...(row.target_role_ids || [])];
	form.target_user_ids = [...(row.target_user_ids || [])];
	form.notify_channel_ids = [...(row.notify_channel_ids || [])];
	form.auto_resolve_on_alerts_resolved = row.auto_resolve_on_alerts_resolved;
	form.notify_on_ack = Boolean(row.notify_on_ack);
	form.notify_on_resolve = Boolean(row.notify_on_resolve);
	form.reopen_window_minutes = row.reopen_window_minutes ?? 15;
	form.service_calendar = row.service_calendar ?? null;
	form.calendar_match_mode = row.calendar_match_mode || 'always';
	dialogVisible.value = true;
}

async function submitRule() {
	if (!form.name.trim()) {
		ElMessage.warning(t('message.bubu.routing.nameRequired'));
		return;
	}
	const payload: Partial<RoutingRuleItem> = {
		name: form.name.trim(),
		description: form.description.trim(),
		priority: form.priority,
		is_default: form.is_default,
		is_active: form.is_active,
		matchers: form.is_default ? [] : form.matchers,
		group_by_keys: form.group_by_keys,
		group_wait_seconds: form.group_wait_seconds,
		group_interval_seconds: form.group_interval_seconds,
		topology_correlate_enabled: form.topology_correlate_enabled,
		topology_max_hops: form.topology_max_hops,
		topology_window_minutes: form.topology_window_minutes,
		topology_graph: form.topology_correlate_enabled ? form.topology_graph : null,
		topology_cross_team_policy: form.topology_cross_team_policy,
		auto_warroom_enabled: form.auto_warroom_enabled,
		auto_warroom_severities: form.auto_warroom_enabled ? form.auto_warroom_severities : [],
		auto_warroom_channel: form.auto_warroom_enabled ? form.auto_warroom_channel : null,
		target_type: form.target_type,
		escalation_policy: form.target_type === 'escalation_policy' ? form.escalation_policy : null,
		target_schedule: form.target_type === 'schedule' ? form.target_schedule : null,
		target_team: form.target_type === 'team' ? form.target_team : null,
		target_dept_ids: form.target_type === 'dept' ? form.target_dept_ids : [],
		target_role_ids: form.target_type === 'role' ? form.target_role_ids : [],
		target_user_ids: form.target_type === 'users' ? form.target_user_ids : [],
		notify_channel_ids: form.notify_channel_ids,
		auto_resolve_on_alerts_resolved: form.auto_resolve_on_alerts_resolved,
		notify_on_ack: form.notify_on_ack,
		notify_on_resolve: form.notify_on_resolve,
		reopen_window_minutes: form.reopen_window_minutes,
		service_calendar: form.service_calendar,
		calendar_match_mode: form.service_calendar ? form.calendar_match_mode : 'always',
	};

	if (editingId.value) {
		await routingApi.update(editingId.value, payload);
		ElMessage.success(t('message.bubu.routing.ruleUpdated'));
	} else {
		await routingApi.create(payload);
		ElMessage.success(t('message.bubu.routing.ruleCreated'));
	}
	dialogVisible.value = false;
	emit('saved');
}

function close() {
	dialogVisible.value = false;
}

defineExpose({ openCreate, openEdit, close });
</script>

<template>
	<el-dialog
		v-model="dialogVisible"
		:title="editingId ? t('message.bubu.routing.editDialogTitle') : t('message.bubu.routing.createDialogTitle')"
		width="680px"
	>
		<el-alert
			v-if="prefillSource && !editingId"
			type="info"
			show-icon
			:closable="false"
			style="margin-bottom: 14px"
			:title="t('message.bubu.workbench.rulePrefill.bannerTitle', { source: prefillSource, count: form.matchers.length })"
			:description="t('message.bubu.workbench.rulePrefill.bannerDesc')"
		/>
		<el-form label-position="top">
			<el-row :gutter="12">
				<el-col :span="14">
					<el-form-item :label="t('message.bubu.routing.fieldName')">
						<el-input v-model="form.name" :placeholder="t('message.bubu.routing.fieldNamePlaceholder')" />
					</el-form-item>
				</el-col>
				<el-col :span="5">
					<el-form-item :label="t('message.bubu.routing.fieldPriority')">
						<el-input-number v-model="form.priority" :min="1" :max="9999" style="width: 100%" />
						<div class="field-help">{{ t('message.bubu.routing.fieldPriorityHelp') }}</div>
					</el-form-item>
				</el-col>
				<el-col :span="5">
					<el-form-item :label="t('message.bubu.routing.fieldIsDefault')">
						<el-switch v-model="form.is_default" :active-text="t('message.bubu.routing.defaultSwitchText')" />
					</el-form-item>
				</el-col>
			</el-row>

			<el-form-item v-if="!form.is_default" :label="t('message.bubu.routing.fieldMatchers')">
				<MatcherEditor v-model="form.matchers" />
			</el-form-item>

			<el-row :gutter="12">
				<el-col :span="14">
					<el-form-item :label="t('message.bubu.routing.fieldGroupBy')">
						<el-select
							v-model="form.group_by_keys"
							multiple
							filterable
							allow-create
							default-first-option
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldGroupByPlaceholder')"
						>
							<el-option v-for="k in commonGroupKeys" :key="k" :label="k" :value="k" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="5">
					<el-form-item :label="t('message.bubu.routing.fieldGroupWait')">
						<el-input-number v-model="form.group_wait_seconds" :min="0" :max="600" style="width: 100%" />
					</el-form-item>
				</el-col>
				<el-col :span="5">
					<el-form-item :label="t('message.bubu.routing.fieldGroupInterval')">
						<el-input-number v-model="form.group_interval_seconds" :min="0" :max="3600" style="width: 100%" />
					</el-form-item>
				</el-col>
			</el-row>

			<el-row :gutter="12">
				<el-col :span="7">
					<el-form-item :label="t('message.bubu.routing.fieldTopologyEnabled')">
						<el-switch v-model="form.topology_correlate_enabled" :active-text="t('message.bubu.routing.switchOn')" />
					</el-form-item>
				</el-col>
				<el-col :span="9">
					<el-form-item :label="t('message.bubu.routing.fieldTopologyGraph')">
						<el-select
							v-model="form.topology_graph"
							clearable
							filterable
							:disabled="!form.topology_correlate_enabled"
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldTopologyGraphPlaceholder')"
						>
							<el-option v-for="tg in topologyGraphs" :key="tg.id" :label="tg.name" :value="tg.id" />
						</el-select>
						<div class="field-help">{{ t('message.bubu.routing.fieldTopologyGraphHelp') }}</div>
					</el-form-item>
				</el-col>
				<el-col :span="4">
					<el-form-item :label="t('message.bubu.routing.fieldTopologyHops')">
						<el-input-number
							v-model="form.topology_max_hops"
							:min="1"
							:max="3"
							:disabled="!form.topology_correlate_enabled"
							style="width: 100%"
						/>
					</el-form-item>
				</el-col>
				<el-col :span="4">
					<el-form-item :label="t('message.bubu.routing.fieldTopologyWindow')">
						<el-input-number
							v-model="form.topology_window_minutes"
							:min="1"
							:max="1440"
							:disabled="!form.topology_correlate_enabled"
							style="width: 100%"
						/>
					</el-form-item>
				</el-col>
			</el-row>

			<el-form-item v-if="form.topology_correlate_enabled" :label="t('message.bubu.routing.fieldCrossTeamPolicy')">
				<el-select v-model="form.topology_cross_team_policy" style="width: 100%">
					<el-option :label="t('message.bubu.routing.crossTeamOptMergeKeepOwner')" value="merge_keep_owner" />
					<el-option :label="t('message.bubu.routing.crossTeamOptLinkOnly')" value="link_only" />
					<el-option :label="t('message.bubu.routing.crossTeamOptMergeNotifyBoth')" value="merge_notify_both" />
				</el-select>
			</el-form-item>

			<el-row :gutter="12">
				<el-col :span="14">
					<el-form-item :label="t('message.bubu.routing.fieldServiceCalendar')">
						<el-select
							v-model="form.service_calendar"
							clearable
							filterable
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldServiceCalendarPlaceholder')"
							@change="(val: number | null) => { if (val && form.calendar_match_mode === 'always') form.calendar_match_mode = 'in_hours'; if (!val) form.calendar_match_mode = 'always'; }"
						>
							<el-option v-for="cal in calendars" :key="cal.id" :label="cal.name" :value="cal.id" />
						</el-select>
						<div class="field-help">{{ t('message.bubu.routing.fieldServiceCalendarHelp') }}</div>
					</el-form-item>
				</el-col>
				<el-col :span="10">
					<el-form-item :label="t('message.bubu.routing.fieldCalendarMode')">
						<el-select v-model="form.calendar_match_mode" :disabled="!form.service_calendar" style="width: 100%">
							<el-option :label="t('message.bubu.routing.calendarOptAlways')" value="always" />
							<el-option :label="t('message.bubu.routing.calendarOptInHours')" value="in_hours" />
							<el-option :label="t('message.bubu.routing.calendarOptOffHours')" value="off_hours" />
						</el-select>
					</el-form-item>
				</el-col>
			</el-row>

			<el-row :gutter="12">
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.routing.fieldTargetType')">
						<el-select v-model="form.target_type" style="width: 100%">
							<el-option :label="t('message.bubu.routing.targetOptEscalationPolicy')" value="escalation_policy" />
							<el-option :label="t('message.bubu.routing.targetOptSchedule')" value="schedule" />
							<el-option :label="t('message.bubu.routing.targetOptTeam')" value="team" />
							<el-option :label="t('message.bubu.routing.targetOptDept')" value="dept" />
							<el-option :label="t('message.bubu.routing.targetOptRole')" value="role" />
							<el-option :label="t('message.bubu.routing.targetOptUsers')" value="users" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="16">
					<el-form-item v-if="form.target_type === 'escalation_policy'" :label="t('message.bubu.routing.fieldEscalationPolicy')">
						<el-select
							v-model="form.escalation_policy"
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldEscalationPolicyPlaceholder')"
						>
							<el-option v-for="p in policies" :key="p.id" :label="p.name" :value="p.id" />
						</el-select>
					</el-form-item>
					<el-form-item v-else-if="form.target_type === 'schedule'" :label="t('message.bubu.routing.fieldSchedule')">
						<el-select
							v-model="form.target_schedule"
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldSchedulePlaceholder')"
						>
							<el-option v-for="s in schedules" :key="s.id" :label="s.name" :value="s.id" />
						</el-select>
						<div class="field-help">{{ t('message.bubu.routing.fieldScheduleHelp') }}</div>
					</el-form-item>
					<el-form-item v-else-if="form.target_type === 'team'" :label="t('message.bubu.routing.fieldTeam')">
						<el-select
							v-model="form.target_team"
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldTeamPlaceholder')"
						>
							<el-option
								v-for="team in teams"
								:key="team.id"
								:label="
									t('message.bubu.routing.teamMemberOption', {
										name: team.name,
										count: team.effective_member_count ?? team.member_count,
									})
								"
								:value="team.id"
							/>
						</el-select>
					</el-form-item>
					<el-form-item v-else-if="form.target_type === 'dept'" :label="t('message.bubu.routing.fieldDept')">
						<el-select
							v-model="form.target_dept_ids"
							multiple
							filterable
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldDeptPlaceholder')"
						>
							<el-option
								v-for="d in orgDepts"
								:key="d.id"
								:label="t('message.bubu.routing.deptMemberOption', { name: d.full_name, count: d.user_count })"
								:value="d.id"
							/>
						</el-select>
						<div class="field-help">{{ t('message.bubu.routing.fieldDeptHelp') }}</div>
					</el-form-item>
					<el-form-item v-else-if="form.target_type === 'role'" :label="t('message.bubu.routing.fieldRole')">
						<el-select
							v-model="form.target_role_ids"
							multiple
							filterable
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldRolePlaceholder')"
						>
							<el-option
								v-for="r in orgRoles"
								:key="r.id"
								:label="
									t('message.bubu.routing.roleMemberOption', {
										name: r.name,
										key: r.key,
										count: r.user_count,
									})
								"
								:value="r.id"
							/>
						</el-select>
					</el-form-item>
					<el-form-item v-else :label="t('message.bubu.routing.fieldUsers')">
						<el-select
							v-model="form.target_user_ids"
							multiple
							filterable
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldUsersPlaceholder')"
						>
							<el-option
								v-for="u in orgUsers"
								:key="u.id"
								:label="`${u.name || u.username} (${u.username})${u.dept_name ? ' · ' + u.dept_name : ''}`"
								:value="u.id"
							/>
						</el-select>
					</el-form-item>
				</el-col>
			</el-row>

			<el-form-item :label="t('message.bubu.routing.fieldNotifyChannels')">
				<el-select
					v-model="form.notify_channel_ids"
					multiple
					style="width: 100%"
					:placeholder="t('message.bubu.routing.fieldNotifyChannelsPlaceholder')"
				>
					<el-option v-for="c in channels" :key="c.id" :label="`${c.name} (${c.channel_type})`" :value="c.id" />
				</el-select>
				<div class="field-help">{{ t('message.bubu.routing.fieldNotifyChannelsHelp') }}</div>
			</el-form-item>

			<el-alert v-if="routingConfigWarnings.length > 0" type="warning" :closable="false" show-icon style="margin-bottom: 14px">
				<template #title>
					<div v-for="(w, i) in routingConfigWarnings" :key="i" style="line-height: 1.5">{{ w }}</div>
				</template>
			</el-alert>

			<el-row :gutter="12">
				<el-col :span="7">
					<el-form-item :label="t('message.bubu.routing.fieldAutoWarroom')">
						<el-switch v-model="form.auto_warroom_enabled" :active-text="t('message.bubu.routing.switchOn')" />
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.routing.fieldWarroomSeverities')">
						<el-select
							v-model="form.auto_warroom_severities"
							multiple
							:disabled="!form.auto_warroom_enabled"
							:placeholder="t('message.bubu.routing.fieldWarroomSeveritiesPlaceholder')"
							style="width: 100%"
						>
							<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="severityLabel(s)" :value="s" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="9">
					<el-form-item :label="t('message.bubu.routing.fieldWarroomChannel')">
						<el-select
							v-model="form.auto_warroom_channel"
							clearable
							filterable
							:disabled="!form.auto_warroom_enabled"
							style="width: 100%"
							:placeholder="t('message.bubu.routing.fieldWarroomChannelPlaceholder')"
						>
							<el-option
								v-for="c in channels"
								:key="c.id"
								:disabled="!(c.plugin_capabilities || []).includes('warroom')"
								:label="`${c.name} (${c.channel_type})${!(c.plugin_capabilities || []).includes('warroom') ? ' [' + t('message.bubu.routing.warroomUnsupportedTag') + ']' : ''}`"
								:value="c.id"
							/>
						</el-select>
					</el-form-item>
				</el-col>
			</el-row>

			<el-row :gutter="12">
				<el-col :span="14">
					<el-form-item :label="t('message.bubu.routing.fieldLifecycleSync')">
						<div style="display: flex; flex-direction: column; gap: 4px">
							<el-checkbox v-model="form.auto_resolve_on_alerts_resolved">
								{{ t('message.bubu.routing.optAutoResolve') }}
							</el-checkbox>
							<el-checkbox v-model="form.notify_on_ack">
								{{ t('message.bubu.routing.optNotifyOnAck') }}
							</el-checkbox>
							<el-checkbox v-model="form.notify_on_resolve">
								{{ t('message.bubu.routing.optNotifyOnResolve') }}
							</el-checkbox>
						</div>
					</el-form-item>
				</el-col>
				<el-col :span="10">
					<el-form-item :label="t('message.bubu.routing.fieldReopenWindow')">
						<el-input-number v-model="form.reopen_window_minutes" :min="0" :max="1440" style="width: 100%" />
						<div class="field-help">{{ t('message.bubu.routing.fieldReopenWindowHelp') }}</div>
					</el-form-item>
				</el-col>
			</el-row>
		</el-form>
		<template #footer>
			<el-button @click="emit('replay-draft', buildCurrentDraftPayload())">{{ t('message.bubu.routing.replayImpactBtn') }}</el-button>
			<el-button @click="dialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" @click="submitRule">{{ t('message.bubu.routing.saveRuleBtn') }}</el-button>
		</template>
	</el-dialog>
</template>

<style scoped>
.field-help {
	font-size: 11.5px;
	color: var(--ah-ink-muted, #6b7280);
	line-height: 1.45;
	margin-top: 4px;
}
</style>
