<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { EventWorkflowItem } from '/@/api/bubusentry/workflows';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';

defineProps<{
	workflows: EventWorkflowItem[];
	loading: boolean;
	total: number;
	page: number;
	pageSize: number;
	search: string;
	canConfigure: boolean;
	triggerLabelMap: Record<string, string>;
}>();

const emit = defineEmits<{
	(e: 'update:page', value: number): void;
	(e: 'update:pageSize', value: number): void;
	(e: 'update:search', value: string): void;
	(e: 'search'): void;
	(e: 'page-change'): void;
	(e: 'toggle-active', row: EventWorkflowItem, val: boolean): void;
	(e: 'dry-run', row: EventWorkflowItem): void;
	(e: 'edit', row: EventWorkflowItem): void;
	(e: 'delete', row: EventWorkflowItem): void;
}>();

const { t } = useI18n();
</script>

<template>
	<div class="toolbar">
		<TableSearchInput
			:model-value="search"
			:placeholder="t('message.bubu.workflows.searchRulePlaceholder')"
			width="260px"
			@update:model-value="(val: string) => emit('update:search', val)"
			@search="emit('search')"
		/>
		<el-button @click="emit('search')">
			{{ t('message.bubu.domain.actions.search') }}
		</el-button>
	</div>

	<el-table
		:data="workflows"
		v-loading="loading"
		border
		stripe
		style="width: 100%"
		:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
		@row-dblclick="(row: EventWorkflowItem) => canConfigure && emit('edit', row)"
	>
		<el-table-column prop="priority" :label="t('message.bubu.workflows.colPriority')" width="76" align="center" />
		<el-table-column prop="name" :label="t('message.bubu.workflows.colName')" min-width="200">
			<template #default="{ row }">
				<div class="wf-name-text">{{ row.name }}</div>
				<div v-if="row.description" class="wf-desc-text">{{ row.description }}</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.workflows.colTrigger')" width="130">
			<template #default="{ row }">
				<el-tag size="small" effect="plain">{{ triggerLabelMap[row.trigger_event] || row.trigger_event }}</el-tag>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.workflows.colMatchers')" min-width="180">
			<template #default="{ row }">
				<el-tag v-if="row.match_all" size="small" type="warning" effect="light">
					{{ t('message.bubu.workflows.matchAllTag') }}
				</el-tag>
				<div v-else class="chip-wrap">
					<el-tag v-for="(m, idx) in row.matchers || []" :key="idx" size="small" type="info" effect="plain">
						{{ m.key }} {{ m.op }} {{ Array.isArray(m.value) ? m.value.join(',') : m.value }}
					</el-tag>
				</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.workflows.colOrderedChain')" min-width="240">
			<template #default="{ row }">
				<div class="chip-wrap">
					<el-tag
						v-for="(p, idx) in row.execution_plan || []"
						:key="p.id || idx"
						size="small"
						:type="p.phase === 'inline' ? 'success' : 'primary'"
						effect="light"
					>
						#{{ p.index }} {{ p.name }}
					</el-tag>
					<span v-if="!(row.execution_plan || []).length" class="muted">
						{{ t('message.bubu.workflows.stepCountText', { count: row.step_count }) }}
					</span>
				</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.workflows.colActive')" width="78" align="center">
			<template #default="{ row }">
				<el-switch
					:model-value="row.is_active"
					:disabled="!canConfigure"
					@click.stop
					@change="(v: any) => emit('toggle-active', row, Boolean(v))"
				/>
			</template>
		</el-table-column>
		<el-table-column prop="updated_at" :label="t('message.bubu.workflows.colUpdatedAt')" width="168" />
		<el-table-column :label="t('message.bubu.workflows.colActions')" width="200" fixed="right">
			<template #default="{ row }">
				<el-button link type="success" @click.stop="emit('dry-run', row)">
					{{ t('message.bubu.workflows.dryRunBtn') }}
				</el-button>
				<el-button v-if="canConfigure" link type="primary" @click.stop="emit('edit', row)">
					{{ t('message.bubu.domain.actions.edit') }}
				</el-button>
				<el-button v-if="canConfigure" link type="danger" @click.stop="emit('delete', row)">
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

<style scoped lang="scss">
.toolbar {
	display: flex;
	gap: 8px;
	align-items: center;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.wf-name-text {
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.wf-desc-text {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.chip-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.muted {
	color: var(--ah-ink-muted, #64748b);
	font-size: 12px;
}
</style>
