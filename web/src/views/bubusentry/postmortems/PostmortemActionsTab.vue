<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type {
	ActionItemStatus,
	ActionItemSummary,
	PostmortemActionItem,
} from '/@/api/bubusentry/insights';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

defineProps<{
	actionItems: PostmortemActionItem[];
	loading: boolean;
	total: number;
	page: number;
	pageSize: number;
	summary: ActionItemSummary;
	scope: 'all' | 'mine' | 'overdue';
	statusFilter: string;
	priorityFilter: string;
	search: string;
	canHandle: boolean;
	hasPostmortems: boolean;
	reminderChannelId: number | null;
	sevColor: Record<string, string>;
	actionStatusMeta: Record<ActionItemStatus, { label: string; type: 'info' | 'warning' | 'success' | 'danger' }>;
}>();

const emit = defineEmits<{
	(e: 'update:page', value: number): void;
	(e: 'update:pageSize', value: number): void;
	(e: 'update:scope', value: 'all' | 'mine' | 'overdue'): void;
	(e: 'update:statusFilter', value: string): void;
	(e: 'update:priorityFilter', value: string): void;
	(e: 'update:search', value: string): void;
	(e: 'search'): void;
	(e: 'refresh'): void;
	(e: 'page-change'): void;
	(e: 'create-action'): void;
	(e: 'edit-action', row: PostmortemActionItem): void;
	(e: 'open-pm-drawer', postmortemId: number): void;
	(e: 'jump-reminder-logs', payload: { channelId: number | null; actionItemId: number; actionTitle: string }): void;
	(e: 'remind-now', row: PostmortemActionItem): void;
	(e: 'toggle-done', row: PostmortemActionItem): void;
	(e: 'delete-action', row: PostmortemActionItem): void;
}>();

const { t } = useI18n();

function selectScope(nextScope: 'all' | 'mine' | 'overdue') {
	emit('update:scope', nextScope);
	emit('search');
}
</script>

<template>
	<div class="kpi-strip">
		<div class="kpi-pill" :class="{ active: scope === 'all' }" @click="selectScope('all')">
			<span>{{ t('message.bubu.postmortems.kpiAll') }}</span>
			<b>{{ summary.total }}</b>
		</div>
		<div class="kpi-pill" :class="{ active: scope === 'mine' }" @click="selectScope('mine')">
			<span>{{ t('message.bubu.postmortems.kpiMineOpen') }}</span>
			<b>{{ summary.mine_open }}</b>
		</div>
		<div class="kpi-pill danger" :class="{ active: scope === 'overdue' }" @click="selectScope('overdue')">
			<span>{{ t('message.bubu.postmortems.kpiOverdue') }}</span>
			<b>{{ summary.overdue }}</b>
		</div>
		<div class="kpi-pill success">
			<span>{{ t('message.bubu.postmortems.kpiDone') }}</span>
			<b>{{ summary.done }}</b>
		</div>
		<div style="margin-left: auto">
			<el-button
				v-if="canHandle"
				type="primary"
				size="small"
				:disabled="!hasPostmortems"
				@click="emit('create-action')"
			>
				{{ t('message.bubu.postmortems.addActionBtn') }}
			</el-button>
		</div>
	</div>

	<div class="filter-bar">
		<el-select
			:model-value="statusFilter"
			clearable
			:placeholder="t('message.bubu.postmortems.filterActionStatusPlaceholder')"
			style="width: 135px"
			@update:model-value="(val: string) => emit('update:statusFilter', val || '')"
			@change="emit('search')"
		>
			<el-option :label="t('message.bubu.postmortems.actionStatusOpen')" value="open" />
			<el-option :label="t('message.bubu.postmortems.actionStatusInProgress')" value="in_progress" />
			<el-option :label="t('message.bubu.postmortems.actionStatusDone')" value="done" />
			<el-option :label="t('message.bubu.postmortems.actionStatusWontFix')" value="wont_fix" />
		</el-select>
		<el-select
			:model-value="priorityFilter"
			clearable
			:placeholder="t('message.bubu.postmortems.filterPriorityPlaceholder')"
			style="width: 115px"
			@update:model-value="(val: string) => emit('update:priorityFilter', val || '')"
			@change="emit('search')"
		>
			<el-option v-for="p in ['P0', 'P1', 'P2', 'P3']" :key="p" :label="p" :value="p" />
		</el-select>
		<TableSearchInput
			:model-value="search"
			:placeholder="t('message.bubu.postmortems.actionSearchPlaceholder')"
			width="260px"
			@update:model-value="(val: string) => emit('update:search', val)"
			@search="emit('search')"
		/>
		<el-button @click="emit('refresh')">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
		<span class="hint-tip">{{ t('message.bubu.postmortems.actionDblclickHint') }}</span>
	</div>

	<el-table
		v-loading="loading"
		:data="actionItems"
		stripe
		style="width: 100%"
		:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
		@row-dblclick="(row: PostmortemActionItem) => emit('edit-action', row)"
	>
		<el-table-column :label="t('message.bubu.postmortems.colPriority')" width="82">
			<template #default="{ row }">
				<span class="sev-badge" :style="{ backgroundColor: sevColor[row.priority] || '#64748B' }">
					{{ row.priority }}
				</span>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colActionTitle')" min-width="250">
			<template #default="{ row }">
				<div class="ai-title" :class="{ done: row.status === 'done' }">{{ row.title }}</div>
				<div v-if="row.description" class="ai-desc">{{ row.description }}</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colRelatedIncident')" width="135">
			<template #default="{ row }">
				<el-button link type="primary" class="mono" @click.stop="emit('open-pm-drawer', row.postmortem)">
					{{ row.incident_no }}
				</el-button>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colCategory')" width="138">
			<template #default="{ row }">
				<el-tag v-if="row.category" size="small" effect="plain">{{ row.category }}</el-tag>
				<span v-else class="muted">—</span>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colStatus')" width="134">
			<template #default="{ row }">
				<el-tag size="small" :type="actionStatusMeta[row.status as ActionItemStatus]?.type || 'info'">
					{{ actionStatusMeta[row.status as ActionItemStatus]?.label || row.status_label || row.status }}
				</el-tag>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colAssignee')" min-width="195">
			<template #default="{ row }">
				<div>
					<el-tag v-if="row.assignee_team_name" size="small" type="primary" effect="plain" style="margin-right: 4px">
						{{ t('message.bubu.postmortems.teamBadge', { name: row.assignee_team_name }) }}
					</el-tag>
					<el-tag v-else-if="row.assignee_dept_name" size="small" type="warning" effect="plain" style="margin-right: 4px">
						{{ t('message.bubu.postmortems.deptBadge', { name: row.assignee_dept_name }) }}
					</el-tag>
					<span v-else>
						{{ t('message.bubu.postmortems.l1Prefix') }}<b>{{ row.assignee_display || row.assignee_name || t('message.bubu.postmortems.pendingAssign') }}</b>
					</span>
				</div>
				<div v-if="(row.effective_escalation_chain_users || []).length > 0" class="muted" style="font-size: 11px">
					{{
						t('message.bubu.postmortems.escalationPrefix', {
							chain: row.effective_escalation_chain_users.map((u: any, i: number) => `L${i + 2} ${u.name}`).join(' → '),
						})
					}}
				</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colDueAndRemind')" width="175">
			<template #default="{ row }">
				<div>
					<span class="mono" :class="{ 'overdue-txt': row.is_overdue }">{{ row.due_date || '—' }}</span>
					<el-tag v-if="row.is_overdue" size="small" type="danger" effect="dark" style="margin-left: 4px">
						{{ t('message.bubu.postmortems.overdueTag') }}
					</el-tag>
				</div>
				<div v-if="row.remind_count > 0" style="font-size: 11px; margin-top: 2px">
					<el-link
						type="primary"
						:underline="false"
						style="font-size: 11px"
						:title="t('message.bubu.postmortems.viewRemindLogsTip')"
						@click.stop="emit('jump-reminder-logs', { channelId: reminderChannelId, actionItemId: row.id, actionTitle: row.title })"
					>
						{{ t('message.bubu.postmortems.remindedSummary', { count: row.remind_count, level: row.current_escalation_level || 1 }) }}
					</el-link>
				</div>
			</template>
		</el-table-column>
		<el-table-column v-if="canHandle" :label="t('message.bubu.postmortems.colActions')" width="235" fixed="right">
			<template #default="{ row }">
				<el-button
					v-if="row.status !== 'done' && row.status !== 'wont_fix'"
					link
					type="warning"
					@click.stop="emit('remind-now', row)"
				>
					{{ t('message.bubu.postmortems.remindBtn') }}
				</el-button>
				<el-button link type="success" @click.stop="emit('toggle-done', row)">
					{{ row.status === 'done' ? t('message.bubu.postmortems.reopenBtn') : t('message.bubu.postmortems.completeBtn') }}
				</el-button>
				<el-button link type="primary" @click.stop="emit('edit-action', row)">
					{{ t('message.bubu.domain.actions.edit') }}
				</el-button>
				<el-button link type="danger" @click.stop="emit('delete-action', row)">
					{{ t('message.bubu.domain.actions.delete') }}
				</el-button>
			</template>
		</el-table-column>
	</el-table>

	<PaginationBar
		:page="page"
		:page-size="pageSize"
		:total="total"
		@update:page="(val: number) => emit('update:page', val)"
		@update:page-size="(val: number) => emit('update:pageSize', val)"
		@change="emit('page-change')"
	/>
</template>

<style scoped>
.filter-bar {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.hint-tip {
	margin-left: auto;
	font-size: 12px;
	color: #94a3b8;
}
.sev-badge {
	display: inline-block;
	padding: 1px 6px;
	border-radius: 4px;
	color: #ffffff;
	font-size: 11px;
	font-weight: 700;
}
.kpi-strip {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.kpi-pill {
	display: flex;
	align-items: center;
	gap: 8px;
	padding: 6px 12px;
	border-radius: 8px;
	border: 1px solid var(--ah-border, #e2e8f0);
	background: var(--ah-surface-subtle, #f8fafc);
	font-size: 13px;
	color: var(--ah-ink, #334155);
	cursor: pointer;
	transition: all 0.15s;
}
.kpi-pill.active {
	border-color: #2563eb;
	background: var(--ah-tint-info-bg, #eff6ff);
	color: var(--ah-tint-info-fg, #1d4ed8);
}
.kpi-pill.danger b {
	color: #dc2626;
}
.kpi-pill.success {
	cursor: default;
}
.kpi-pill.success b {
	color: #059669;
}
.ai-title {
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.ai-title.done {
	text-decoration: line-through;
	color: #94a3b8;
}
.ai-desc {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 2px;
}
.overdue-txt {
	color: #dc2626;
	font-weight: 600;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.muted {
	color: #94a3b8;
}
</style>
