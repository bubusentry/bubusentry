<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { IntegrationItem } from '/@/api/bubusentry/integration';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

defineProps<{
	searchText: string;
	hostFilter: string;
	selectedIntegrationIds: number[];
	integrationOptions: IntegrationItem[];
	selectedSeverities: string[];
	selectedStatuses: string[];
	statusOptions: { label: string; value: string }[];
	selectedHandlingStatuses: string[];
	handlingOptions: { label: string; value: string }[];
	timeField: 'last_fired_at' | 'first_fired_at';
	timeRange: [Date, Date] | null;
	timeShortcuts: { text: string; value: () => Date[] }[];
	hasActiveFilters: boolean;
	focusedAlertId: number | null;
	focusedIncidentId: number | null;
	focusedIncidentNo: string;
	selectedLabels: string[];
	silencedRuleId: number | null;
	silencedRuleName: string;
	formatFilterLabel: (lb: string) => string;
}>();

const emit = defineEmits<{
	(e: 'update:searchText', val: string): void;
	(e: 'update:hostFilter', val: string): void;
	(e: 'update:selectedIntegrationIds', val: number[]): void;
	(e: 'update:selectedSeverities', val: string[]): void;
	(e: 'update:selectedStatuses', val: string[]): void;
	(e: 'update:selectedHandlingStatuses', val: string[]): void;
	(e: 'update:timeField', val: 'last_fired_at' | 'first_fired_at'): void;
	(e: 'update:timeRange', val: [Date, Date] | null): void;
	(e: 'apply'): void;
	(e: 'reset'): void;
	(e: 'clear-focused'): void;
	(e: 'switch-incident-alerts'): void;
	(e: 'clear-silenced-rule'): void;
	(e: 'toggle-label', lb: string): void;
}>();

const { t } = useI18n();
const searchInputRef = ref<InstanceType<typeof TableSearchInput> | null>(null);

function focusSearch() {
	searchInputRef.value?.focus?.();
}

defineExpose({ focusSearch });
</script>

<template>
	<section class="filter-bar">
		<TableSearchInput
			ref="searchInputRef"
			:model-value="searchText"
			size="small"
			:placeholder="t('message.bubu.alerts.filters.searchPlaceholder')"
			width="260px"
			@update:model-value="(v) => emit('update:searchText', v)"
			@search="emit('apply')"
		/>
		<el-input
			:model-value="hostFilter"
			size="small"
			:placeholder="t('message.bubu.alerts.filters.hostPlaceholder')"
			clearable
			style="width: 140px"
			@update:model-value="(v) => emit('update:hostFilter', v)"
			@keyup.enter="emit('apply')"
			@clear="emit('apply')"
		/>
		<el-select
			:model-value="selectedIntegrationIds"
			multiple
			collapse-tags
			collapse-tags-tooltip
			filterable
			clearable
			size="small"
			:placeholder="t('message.bubu.alerts.filters.sourcePlaceholder')"
			style="width: 195px"
			@update:model-value="(v) => emit('update:selectedIntegrationIds', v)"
			@change="emit('apply')"
		>
			<el-option
				v-for="src in integrationOptions"
				:key="src.id"
				:label="src.name"
				:value="src.id"
			>
				<div class="source-opt">
					<span class="source-opt-name">{{ src.name }}</span>
					<span class="source-opt-type">{{ src.adapter_display_name || src.adapter_type }}</span>
				</div>
			</el-option>
		</el-select>
		<el-select
			:model-value="selectedSeverities"
			multiple
			collapse-tags
			clearable
			size="small"
			:placeholder="t('message.bubu.alerts.filters.severityPlaceholder')"
			style="width: 130px"
			@update:model-value="(v) => emit('update:selectedSeverities', v)"
			@change="emit('apply')"
		>
			<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="s" :value="s" />
		</el-select>
		<el-select
			:model-value="selectedStatuses"
			multiple
			collapse-tags
			clearable
			size="small"
			:placeholder="t('message.bubu.alerts.filters.statusPlaceholder')"
			style="width: 130px"
			@update:model-value="(v) => emit('update:selectedStatuses', v)"
			@change="emit('apply')"
		>
			<el-option v-for="opt in statusOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
		</el-select>
		<el-select
			:model-value="selectedHandlingStatuses"
			multiple
			collapse-tags
			clearable
			size="small"
			:placeholder="t('message.bubu.alerts.filters.handlingPlaceholder')"
			style="width: 145px"
			@update:model-value="(v) => emit('update:selectedHandlingStatuses', v)"
			@change="emit('apply')"
		>
			<el-option v-for="opt in handlingOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
		</el-select>
		<div class="time-filter-group">
			<el-select
				:model-value="timeField"
				size="small"
				style="width: 96px"
				@update:model-value="(v) => emit('update:timeField', v)"
				@change="() => { if (timeRange && timeRange.length === 2) emit('apply'); }"
			>
				<el-option :label="t('message.bubu.alerts.filters.lastFired')" value="last_fired_at" />
				<el-option :label="t('message.bubu.alerts.filters.firstFired')" value="first_fired_at" />
			</el-select>
			<el-date-picker
				:model-value="timeRange"
				type="datetimerange"
				size="small"
				unlink-panels
				range-separator="~"
				:start-placeholder="t('message.bubu.alerts.filters.startTime')"
				:end-placeholder="t('message.bubu.alerts.filters.endTime')"
				:shortcuts="timeShortcuts"
				style="width: 320px"
				@update:model-value="(v) => emit('update:timeRange', v)"
				@change="emit('apply')"
			/>
		</div>
		<el-button size="small" type="primary" @click="emit('apply')">
			{{ t('message.bubu.domain.actions.search') }}
		</el-button>
		<el-button v-if="hasActiveFilters" size="small" plain @click="emit('reset')">
			{{ t('message.bubu.domain.actions.reset') }}
		</el-button>

		<div class="active-chips" v-if="focusedAlertId || focusedIncidentId || selectedLabels.length > 0 || silencedRuleId">
			<el-tag
				v-if="focusedAlertId"
				size="small"
				type="primary"
				effect="dark"
				closable
				@close="emit('clear-focused')"
			>
				{{ t('message.bubu.alerts.filters.focusedAlertChip', { id: focusedAlertId }) }}
			</el-tag>
			<el-button
				v-if="focusedAlertId && focusedIncidentId"
				link
				type="primary"
				size="small"
				@click="emit('switch-incident-alerts')"
			>
				{{ t('message.bubu.alerts.filters.viewSameIncidentAlerts', { target: focusedIncidentNo || `#${focusedIncidentId}` }) }}
			</el-button>
			<el-tag
				v-else-if="focusedIncidentId"
				size="small"
				type="primary"
				effect="light"
				closable
				@close="emit('clear-focused')"
			>
				{{ t('message.bubu.alerts.filters.focusedIncidentChip', { target: focusedIncidentNo || `#${focusedIncidentId}` }) }}
			</el-tag>
			<el-tag
				v-if="silencedRuleId"
				size="small"
				type="info"
				closable
				@close="emit('clear-silenced-rule')"
			>
				{{ t('message.bubu.alerts.filters.silencedRuleChip', { target: silencedRuleName || `#${silencedRuleId}` }) }}
			</el-tag>
			<el-tag
				v-for="lb in selectedLabels"
				:key="lb"
				size="small"
				closable
				@close="emit('toggle-label', lb)"
			>
				{{ formatFilterLabel(lb) }}
			</el-tag>
		</div>
	</section>
</template>

<style scoped lang="scss">
.filter-bar {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.time-filter-group {
	display: inline-flex;
	align-items: center;
	gap: 4px;
}
.source-opt {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	width: 100%;
}
.source-opt-name {
	font-weight: 500;
	color: var(--ah-ink-strong, #0f172a);
	overflow: hidden;
	text-overflow: ellipsis;
}
.source-opt-type {
	font-size: 11px;
	color: var(--ah-ink-muted, #64748b);
	background: var(--ah-surface-subtle, #f1f5f9);
	padding: 1px 6px;
	border-radius: 4px;
	flex-shrink: 0;
}
.active-chips {
	display: flex;
	gap: 6px;
	flex-wrap: wrap;
}
</style>
