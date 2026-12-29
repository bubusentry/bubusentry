<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { WorkflowExecutionLogItem } from '/@/api/bubusentry/workflows';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';

defineProps<{
	executions: WorkflowExecutionLogItem[];
	loading: boolean;
	total: number;
	page: number;
	pageSize: number;
	search: string;
	statusFilter: string;
	canConfigure: boolean;
	triggerLabelMap: Record<string, string>;
	execStatusTagType: (st: string) => 'success' | 'warning' | 'danger' | 'info';
	execStatusLabel: (st: string) => string;
}>();

const emit = defineEmits<{
	(e: 'update:page', value: number): void;
	(e: 'update:pageSize', value: number): void;
	(e: 'update:search', value: string): void;
	(e: 'update:statusFilter', value: string): void;
	(e: 'search'): void;
	(e: 'refresh'): void;
	(e: 'page-change'): void;
	(e: 'open-detail', row: WorkflowExecutionLogItem): void;
}>();

const { t } = useI18n();

const execStatusOptions = computed(() => [
	{ value: 'needs_review', label: t('message.bubu.workflows.execStatus.needs_review') },
	{ value: 'succeeded', label: t('message.bubu.workflows.execStatus.succeeded') },
	{ value: 'partial', label: t('message.bubu.workflows.execStatus.partial') },
	{ value: 'failed', label: t('message.bubu.workflows.execStatus.failed') },
	{ value: 'running', label: t('message.bubu.workflows.execStatus.running') },
	{ value: 'pending', label: t('message.bubu.workflows.execStatus.pending') },
	{ value: 'skipped', label: t('message.bubu.workflows.execStatus.skipped') },
]);
</script>

<template>
	<div class="toolbar">
		<TableSearchInput
			:model-value="search"
			:placeholder="t('message.bubu.workflows.searchExecPlaceholder')"
			width="260px"
			@update:model-value="(val: string) => emit('update:search', val)"
			@search="emit('search')"
		/>
		<el-select
			:model-value="statusFilter"
			clearable
			:placeholder="t('message.bubu.workflows.filterStatusPlaceholder')"
			style="width: 180px"
			@update:model-value="(val: string) => emit('update:statusFilter', val || '')"
			@change="emit('search')"
		>
			<el-option v-for="opt in execStatusOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
		</el-select>
		<el-button @click="emit('refresh')">{{ t('message.bubu.workflows.refreshLogsBtn') }}</el-button>
	</div>

	<el-table
		:data="executions"
		v-loading="loading"
		border
		stripe
		style="width: 100%; cursor: pointer"
		@row-click="(row: WorkflowExecutionLogItem) => emit('open-detail', row)"
	>
		<el-table-column prop="id" label="ID" width="76" />
		<el-table-column prop="workflow_name" :label="t('message.bubu.workflows.colAutomation')" min-width="180" />
		<el-table-column :label="t('message.bubu.workflows.colTrigger')" width="130">
			<template #default="{ row }">
				<el-tag size="small" effect="plain">{{ triggerLabelMap[row.trigger_event] || row.trigger_event }}</el-tag>
			</template>
		</el-table-column>
		<el-table-column prop="target_label" :label="t('message.bubu.workflows.colTargetEvent')" min-width="200" show-overflow-tooltip />
		<el-table-column :label="t('message.bubu.workflows.colMode')" width="100">
			<template #default="{ row }">
				<el-tag size="small" :type="row.is_dry_run ? 'warning' : 'info'">
					{{ row.is_dry_run ? t('message.bubu.workflows.modeDryRun') : t('message.bubu.workflows.modeProduction') }}
				</el-tag>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.workflows.colStatus')" width="136">
			<template #default="{ row }">
				<el-tag size="small" :type="execStatusTagType(row.status)">
					{{ execStatusLabel(row.status) }}
				</el-tag>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.workflows.colSteps')" width="126">
			<template #default="{ row }">
				{{ t('message.bubu.workflows.stepSummaryText', { total: row.step_count, failed: row.failed_step_count }) }}
			</template>
		</el-table-column>
		<el-table-column prop="duration_ms" :label="t('message.bubu.workflows.colDurationMs')" width="100" />
		<el-table-column prop="created_at" :label="t('message.bubu.workflows.colExecutedAt')" width="168" />
		<el-table-column :label="t('message.bubu.workflows.colActions')" width="140" fixed="right">
			<template #default="{ row }">
				<el-button
					v-if="row.status === 'needs_review'"
					link
					type="danger"
					@click.stop="emit('open-detail', row)"
				>
					{{ canConfigure ? t('message.bubu.workflows.actionManualReview') : t('message.bubu.workflows.actionViewReview') }}
				</el-button>
				<el-button v-else link type="primary" @click.stop="emit('open-detail', row)">
					{{ t('message.bubu.domain.actions.viewDetail') }}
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

<style scoped lang="scss">
.toolbar {
	display: flex;
	gap: 8px;
	align-items: center;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
</style>
