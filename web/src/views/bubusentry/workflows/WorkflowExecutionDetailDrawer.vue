<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { WorkflowExecutionLogItem } from '/@/api/bubusentry/workflows';

defineProps<{
	visible: boolean;
	activeExecution: WorkflowExecutionLogItem | null;
	reviewNote: string;
	reviewSubmitting: boolean;
	canConfigure: boolean;
	triggerLabelMap: Record<string, string>;
	execStatusTagType: (st: string) => 'success' | 'warning' | 'danger' | 'info';
	execStatusLabel: (st: string) => string;
	stepStatusTagType: (st: string) => 'success' | 'warning' | 'danger' | 'info';
	stepStatusLabel: (st: string) => string;
	getInFlightStepMeta: (exec: WorkflowExecutionLogItem | null) => { name: string; type: string; idempotency_key: string };
}>();

const emit = defineEmits<{
	(e: 'update:visible', val: boolean): void;
	(e: 'update:reviewNote', val: string): void;
	(e: 'submit-review', action: 'confirm_succeeded' | 'skip_step' | 'retry_step'): void;
}>();

const { t } = useI18n();
</script>

<template>
	<el-drawer
		:model-value="visible"
		:title="t('message.bubu.workflows.execDetailTitle')"
		size="620px"
		@update:model-value="(v) => emit('update:visible', v)"
	>
		<template v-if="activeExecution">
			<el-descriptions :column="2" border size="small" style="margin-bottom: 14px">
				<el-descriptions-item :label="t('message.bubu.workflows.colAutomation')">
					{{ activeExecution.workflow_name }}
				</el-descriptions-item>
				<el-descriptions-item :label="t('message.bubu.workflows.colStatus')">
					<el-tag size="small" :type="execStatusTagType(activeExecution.status)">
						{{ execStatusLabel(activeExecution.status) }}
					</el-tag>
				</el-descriptions-item>
				<el-descriptions-item :label="t('message.bubu.workflows.colTrigger')">
					{{ triggerLabelMap[activeExecution.trigger_event] || activeExecution.trigger_event }}
				</el-descriptions-item>
				<el-descriptions-item :label="t('message.bubu.workflows.colMode')">
					{{
						activeExecution.is_dry_run
							? t('message.bubu.workflows.modeDryRun')
							: t('message.bubu.workflows.modeProductionShort')
					}}
				</el-descriptions-item>
				<el-descriptions-item :label="t('message.bubu.workflows.colTargetEvent')" :span="2">
					{{ activeExecution.target_label }}
				</el-descriptions-item>
			</el-descriptions>

			<div v-if="activeExecution.status === 'needs_review'" class="review-alert-box">
				<div class="review-alert-title">
					{{ t('message.bubu.workflows.reviewBannerTitle') }}
				</div>
				<div v-if="activeExecution.in_flight_step_json" class="review-alert-meta">
					{{
						t('message.bubu.workflows.reviewStepMeta', {
							name: getInFlightStepMeta(activeExecution).name || '-',
							type: getInFlightStepMeta(activeExecution).type || '-',
							key: getInFlightStepMeta(activeExecution).idempotency_key || '-',
							version: activeExecution.review_version ?? 0,
						})
					}}
				</div>
				<template v-if="canConfigure">
					<el-input
						:model-value="reviewNote"
						size="small"
						:placeholder="t('message.bubu.workflows.reviewNotePlaceholder')"
						style="margin-bottom: 10px"
						@update:model-value="(v) => emit('update:reviewNote', v)"
					/>
					<div style="display: flex; gap: 8px; flex-wrap: wrap">
						<el-button
							size="small"
							type="success"
							:loading="reviewSubmitting"
							@click="emit('submit-review', 'confirm_succeeded')"
						>
							{{ t('message.bubu.workflows.reviewBtnConfirm') }}
						</el-button>
						<el-button
							size="small"
							type="warning"
							:loading="reviewSubmitting"
							@click="emit('submit-review', 'skip_step')"
						>
							{{ t('message.bubu.workflows.reviewBtnSkip') }}
						</el-button>
						<el-button
							size="small"
							type="danger"
							:loading="reviewSubmitting"
							@click="emit('submit-review', 'retry_step')"
						>
							{{ t('message.bubu.workflows.reviewBtnRetry') }}
						</el-button>
					</div>
				</template>
				<div v-else class="muted">
					{{ t('message.bubu.workflows.reviewReadOnlyHint') }}
				</div>
			</div>

			<div v-for="(st, idx) in activeExecution.step_results_json || []" :key="idx" class="step-row">
				<el-tag size="small" :type="stepStatusTagType(st.status)">{{ stepStatusLabel(st.status) }}</el-tag>
				<b>#{{ idx + 1 }} {{ st.name }} ({{ st.type }})</b>
				<span>{{ st.summary || st.error }}</span>
				<span class="step-duration">{{ st.duration_ms }}ms</span>
			</div>
		</template>
	</el-drawer>
</template>

<style scoped lang="scss">
.review-alert-box {
	margin-bottom: 14px;
	padding: 12px 14px;
	border: 1px solid var(--ah-tint-danger-border, #fecaca);
	border-radius: 8px;
	background: var(--ah-tint-danger-bg, #fef2f2);
	color: var(--ah-tint-danger-fg, #b91c1c);
}
.review-alert-title {
	font-weight: 600;
	color: var(--ah-tint-danger-fg, #b91c1c);
	margin-bottom: 6px;
}
.review-alert-meta {
	font-size: 12px;
	color: var(--ah-tint-danger-fg, #b91c1c);
	margin-bottom: 8px;
}
.step-row {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	padding: 8px 10px;
	border-bottom: 1px dashed var(--ah-border, #e2e8f0);
	font-size: 12.5px;
	&:last-child {
		border-bottom: none;
	}
}
.step-duration {
	margin-left: auto;
	color: var(--ah-ink-muted, #94a3b8);
	font-size: 11px;
}
.muted {
	color: var(--ah-ink-muted, #64748b);
	font-size: 12px;
}
</style>
