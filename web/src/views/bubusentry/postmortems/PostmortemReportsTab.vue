<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { PostmortemItem, PostmortemStatus } from '/@/api/bubusentry/insights';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

defineProps<{
	postmortems: PostmortemItem[];
	loading: boolean;
	total: number;
	page: number;
	pageSize: number;
	statusFilter: string;
	severityFilter: string;
	search: string;
	canHandle: boolean;
	sevColor: Record<string, string>;
	pmStatusMeta: Record<PostmortemStatus, { label: string; type: 'info' | 'warning' | 'success' }>;
	formatTime: (val?: string | null) => string;
}>();

const emit = defineEmits<{
	(e: 'update:page', value: number): void;
	(e: 'update:pageSize', value: number): void;
	(e: 'update:statusFilter', value: string): void;
	(e: 'update:severityFilter', value: string): void;
	(e: 'update:search', value: string): void;
	(e: 'search'): void;
	(e: 'refresh'): void;
	(e: 'page-change'): void;
	(e: 'open-drawer', row: PostmortemItem): void;
	(e: 'jump-incident', incidentId: number): void;
	(e: 'open-markdown', id: number): void;
	(e: 'delete-pm', row: PostmortemItem): void;
}>();

const { t } = useI18n();
</script>

<template>
	<div class="filter-bar">
		<el-select
			:model-value="statusFilter"
			clearable
			:placeholder="t('message.bubu.postmortems.filterPmStatusPlaceholder')"
			style="width: 140px"
			@update:model-value="(val: string) => emit('update:statusFilter', val || '')"
			@change="emit('search')"
		>
			<el-option :label="t('message.bubu.postmortems.pmStatusDraft')" value="draft" />
			<el-option :label="t('message.bubu.postmortems.pmStatusInReview')" value="in_review" />
			<el-option :label="t('message.bubu.postmortems.pmStatusPublished')" value="published" />
		</el-select>
		<el-select
			:model-value="severityFilter"
			clearable
			:placeholder="t('message.bubu.postmortems.filterSeverityPlaceholder')"
			style="width: 110px"
			@update:model-value="(val: string) => emit('update:severityFilter', val || '')"
			@change="emit('search')"
		>
			<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="s" :value="s" />
		</el-select>
		<TableSearchInput
			:model-value="search"
			:placeholder="t('message.bubu.postmortems.pmSearchPlaceholder')"
			width="260px"
			@update:model-value="(val: string) => emit('update:search', val)"
			@search="emit('search')"
		/>
		<el-button @click="emit('refresh')">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
		<span class="hint-tip">{{ t('message.bubu.postmortems.pmDblclickHint') }}</span>
	</div>

	<el-table
		v-loading="loading"
		:data="postmortems"
		stripe
		style="width: 100%"
		row-class-name="dblclick-row"
		@row-dblclick="(row: PostmortemItem) => emit('open-drawer', row)"
	>
		<el-table-column :label="t('message.bubu.postmortems.colSeverity')" width="78">
			<template #default="{ row }">
				<span class="sev-badge" :style="{ backgroundColor: sevColor[row.severity] || '#64748B' }">
					{{ row.severity }}
				</span>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colIncident')" width="145">
			<template #default="{ row }">
				<el-button link type="primary" class="mono" @click.stop="emit('jump-incident', row.incident)">
					{{ row.incident_no }}
				</el-button>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colPmTitle')" min-width="250" show-overflow-tooltip>
			<template #default="{ row }">
				<span class="pm-title" @click="emit('open-drawer', row)">{{ row.title }}</span>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colRootCauseCat')" width="145">
			<template #default="{ row }">
				<el-tag v-if="row.root_cause_category" size="small" effect="plain">
					{{ row.root_cause_category }}
				</el-tag>
				<span v-else class="muted">{{ t('message.bubu.postmortems.pendingFill') }}</span>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colStatus')" width="134">
			<template #default="{ row }">
				<el-tag size="small" :type="pmStatusMeta[row.status as PostmortemStatus]?.type || 'info'">
					{{ pmStatusMeta[row.status as PostmortemStatus]?.label || row.status_label || row.status }}
				</el-tag>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colActionProgress')" width="155">
			<template #default="{ row }">
				<span class="mono">
					{{ row.action_items_summary.done }} / {{ row.action_items_summary.total }}
				</span>
				<el-tag v-if="row.action_items_summary.overdue > 0" size="small" type="danger" effect="dark" style="margin-left: 6px">
					{{ t('message.bubu.postmortems.overdueCount', { count: row.action_items_summary.overdue }) }}
				</el-tag>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colOwner')" width="115">
			<template #default="{ row }">{{ row.owner_name || '—' }}</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colUpdatedAt')" width="172">
			<template #default="{ row }">
				<span class="mono">{{ formatTime(row.updated_at) }}</span>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.postmortems.colActions')" width="195" fixed="right">
			<template #default="{ row }">
				<el-button link type="primary" @click.stop="emit('open-drawer', row)">
					{{ t('message.bubu.domain.actions.edit') }}
				</el-button>
				<el-button link type="success" @click.stop="emit('open-markdown', row.id)">
					{{ t('message.bubu.postmortems.markdownBtn') }}
				</el-button>
				<el-button v-if="canHandle" link type="danger" @click.stop="emit('delete-pm', row)">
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
.pm-title {
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.pm-title:hover {
	color: #2563eb;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.muted {
	color: #94a3b8;
}
</style>
