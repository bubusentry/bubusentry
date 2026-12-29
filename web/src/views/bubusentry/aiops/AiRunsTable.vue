<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { AiDiagnosisRunItem, AiProviderItem } from '/@/api/bubusentry/aiops';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { formatDateTime } from '/@/utils/bubusentryFormat';

export interface AiRunsFilterState {
	target_type: string;
	trigger_mode: string;
	provider: number | '';
	search: string;
}

defineProps<{
	loading: boolean;
	runs: AiDiagnosisRunItem[];
	providers: AiProviderItem[];
	filters: AiRunsFilterState;
	total: number;
	page: number;
	pageSize: number;
	canHandle: boolean;
	runStatusLabel: (row: AiDiagnosisRunItem) => string;
}>();

const emit = defineEmits<{
	(e: 'update:page', val: number): void;
	(e: 'update:pageSize', val: number): void;
	(e: 'search', resetPage: boolean): void;
	(e: 'reset'): void;
	(e: 'open-detail', row: AiDiagnosisRunItem): void;
	(e: 'adopt', row: AiDiagnosisRunItem): void;
	(e: 'delete', row: AiDiagnosisRunItem): void;
	(e: 'jump-alert', alertId: number): void;
	(e: 'jump-incident', incidentId: number): void;
}>();

const { t } = useI18n();
const formatTime = (val?: string | null) => formatDateTime(val);

function summarizeMarkdown(md?: string): string {
	if (!md) return '—';
	const plain = md
		.replace(/```[\s\S]*?```/g, ` ${t('message.bubu.aiops.runs.codeBlockPlaceholder')} `)
		.replace(/[#>*`_~\-]+/g, ' ')
		.replace(/\s+/g, ' ')
		.trim();
	return plain.length > 115 ? `${plain.slice(0, 115)}…` : plain;
}
</script>

<template>
	<div class="runs-filter-bar">
		<el-select
			v-model="filters.target_type"
			clearable
			:placeholder="t('message.bubu.aiops.runs.filterTargetPlaceholder')"
			size="small"
			style="width: 140px"
			@change="emit('search', true)"
		>
			<el-option :label="t('message.bubu.aiops.runs.targetLiveAlert')" value="alert" />
			<el-option :label="t('message.bubu.aiops.runs.targetIncidentFull')" value="incident" />
		</el-select>
		<el-select
			v-model="filters.trigger_mode"
			clearable
			:placeholder="t('message.bubu.aiops.runs.filterTriggerPlaceholder')"
			size="small"
			style="width: 155px"
			@change="emit('search', true)"
		>
			<el-option :label="t('message.bubu.aiops.common.triggerManual')" value="manual" />
			<el-option :label="t('message.bubu.aiops.runs.triggerAutoPolicyFull')" value="auto_policy" />
			<el-option :label="t('message.bubu.aiops.runs.triggerAutomationFull')" value="automation" />
		</el-select>
		<el-select
			v-model="filters.provider"
			clearable
			:placeholder="t('message.bubu.aiops.runs.filterProviderPlaceholder')"
			size="small"
			style="width: 195px"
			@change="emit('search', true)"
		>
			<el-option v-for="p in providers" :key="p.id" :label="p.name" :value="p.id" />
		</el-select>
		<TableSearchInput
			v-model="filters.search"
			size="small"
			:placeholder="t('message.bubu.aiops.runs.searchPlaceholder')"
			width="280px"
			@search="emit('search', true)"
		/>
		<el-button size="small" type="primary" @click="emit('search', true)">{{ t('message.bubu.domain.actions.search') }}</el-button>
		<el-button size="small" @click="emit('reset')">{{ t('message.bubu.domain.actions.reset') }}</el-button>
		<span class="muted small-txt" style="margin-left: auto">
			{{ t('message.bubu.aiops.runs.dblclickTip') }}
		</span>
	</div>

	<el-table
		v-loading="loading"
		:data="runs"
		border
		stripe
		row-class-name="dblclick-row"
		@row-dblclick="(row: AiDiagnosisRunItem) => emit('open-detail', row)"
	>
		<el-table-column :label="t('message.bubu.aiops.runs.colIdScope')" width="130">
			<template #default="{ row }">
				<div style="display: flex; align-items: center; gap: 5px; flex-wrap: wrap">
					<span class="mono"><b>#{{ row.id }}</b></span>
					<el-tag size="small" :type="row.target_type === 'incident' ? 'primary' : 'info'" effect="plain">
						{{ row.target_type === 'incident' ? t('message.bubu.aiops.common.targetIncident') : t('message.bubu.aiops.common.targetAlert') }}
					</el-tag>
				</div>
				<div v-if="row.trigger_mode === 'auto_policy'" class="muted small-txt" style="margin-top: 2px">
					{{ t('message.bubu.aiops.common.triggerAutoPolicy') }}
				</div>
				<div v-else-if="row.trigger_mode === 'automation'" class="muted small-txt" style="margin-top: 2px">
					{{ t('message.bubu.aiops.common.triggerAutomation') }}
				</div>
				<div v-else class="muted small-txt" style="margin-top: 2px">
					{{ t('message.bubu.aiops.common.triggerManual') }}
				</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.aiops.runs.colTarget')" min-width="230">
			<template #default="{ row }">
				<div v-if="row.incident" style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
					<el-button link type="primary" size="small" style="padding: 0" @click.stop="emit('jump-incident', row.incident)">
						{{ row.incident_no || t('message.bubu.aiops.runs.incidentFallbackNo', { id: row.incident }) }} ↗
					</el-button>
					<span class="target-title">{{ row.incident_title }}</span>
				</div>
				<div v-if="row.alert" style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 2px">
					<el-button link type="info" size="small" style="padding: 0" @click.stop="emit('jump-alert', row.alert)">
						{{ t('message.bubu.aiops.runs.alertLink', { id: row.alert }) }}
					</el-button>
					<span class="muted small-txt target-title">{{ row.alert_title }}</span>
				</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.aiops.runs.colModelProvider')" min-width="170">
			<template #default="{ row }">
				<div style="display: flex; align-items: center; gap: 5px; flex-wrap: wrap">
					<b>{{ row.provider_name || '—' }}</b>
					<el-tag v-if="row.used_fallback" size="small" type="warning" effect="light">
						{{ t('message.bubu.aiops.runs.fallbackShort') }}
					</el-tag>
					<el-tag v-if="row.redacted_count > 0" size="small" type="success" effect="plain">
						{{ t('message.bubu.aiops.runs.redactedShort', { count: row.redacted_count }) }}
					</el-tag>
				</div>
				<div class="mono muted small-txt">{{ row.model_name || row.plugin_type }}</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.aiops.runs.colSummary')" min-width="270">
			<template #default="{ row }">
				<div v-if="row.status === 'failed'" style="color: #dc2626; font-size: 12px">
					{{ row.error_msg || t('message.bubu.aiops.runs.failedFallback') }}
				</div>
				<div v-else-if="row.status === 'skipped'" style="color: #64748b; font-size: 12px">
					{{ t('message.bubu.aiops.runs.skippedSummary', { reason: row.skip_reason || t('message.bubu.aiops.runs.defaultSkipReason') }) }}
				</div>
				<div v-else class="summary-preview">{{ summarizeMarkdown(row.output_markdown) }}</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.aiops.runs.colStatusAdoption')" width="150">
			<template #default="{ row }">
				<div style="display: flex; align-items: center; gap: 4px; flex-wrap: wrap">
					<el-tag
						size="small"
						:type="row.status === 'succeeded' ? 'success' : row.status === 'failed' ? 'danger' : row.status === 'skipped' ? 'info' : 'warning'"
					>
						{{ runStatusLabel(row) }}
					</el-tag>
					<el-tag v-if="row.adopted_at" size="small" type="success" effect="dark">
						{{ t('message.bubu.aiops.runs.adoptedBadge') }}
					</el-tag>
					<el-tag v-if="row.feedback === 'up'" size="small" type="success" effect="plain">👍</el-tag>
					<el-tag v-else-if="row.feedback === 'down'" size="small" type="danger" effect="plain">👎</el-tag>
				</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.aiops.runs.colLatencyTime')" width="165">
			<template #default="{ row }">
				<div class="mono small-txt">{{ formatTime(row.created_at) }}</div>
				<div class="muted small-txt">
					{{ row.created_by_name }}
					<span v-if="row.latency_ms !== null" class="mono"> · {{ row.latency_ms }}ms</span>
				</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.aiops.runs.colActions')" width="195" fixed="right">
			<template #default="{ row }">
				<el-button link type="primary" @click.stop="emit('open-detail', row)">
					{{ t('message.bubu.aiops.runs.viewReportBtn') }}
				</el-button>
				<el-button v-if="canHandle && row.status === 'succeeded'" link type="success" @click.stop="emit('adopt', row)">
					{{ row.adopted_at ? t('message.bubu.aiops.runs.reAdoptShort') : t('message.bubu.aiops.runs.adoptShort') }}
				</el-button>
				<el-button v-if="canHandle" link type="danger" @click.stop="emit('delete', row)">
					{{ t('message.bubu.domain.actions.delete') }}
				</el-button>
			</template>
		</el-table-column>
	</el-table>

	<PaginationBar
		:page="page"
		:page-size="pageSize"
		:total="total"
		@update:page="(val) => emit('update:page', val)"
		@update:page-size="(val) => emit('update:pageSize', val)"
		@change="emit('search', false)"
	/>
</template>

<style scoped>
.runs-filter-bar {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.target-title {
	color: var(--ah-ink, #334155);
	font-size: 12.5px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
	max-width: 240px;
}
.summary-preview {
	font-size: 12px;
	color: var(--ah-ink-secondary, #475569);
	line-height: 1.5;
	display: -webkit-box;
	-webkit-line-clamp: 2;
	-webkit-box-orient: vertical;
	overflow: hidden;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.muted {
	color: var(--ah-ink-muted, #64748b);
}
.small-txt {
	font-size: 12px;
}
</style>
