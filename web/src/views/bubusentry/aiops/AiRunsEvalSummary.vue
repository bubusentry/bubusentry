<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AiDiagnosisRunSummary, AiEvalStats } from '/@/api/bubusentry/aiops';

export type AiRunPreset = 'all' | 'adopted' | 'up' | 'down' | 'failed' | 'skipped';

defineProps<{
	summary: AiDiagnosisRunSummary;
	evalStats: AiEvalStats | null;
	runPreset: AiRunPreset;
}>();

const emit = defineEmits<{
	(e: 'select-preset', preset: AiRunPreset): void;
}>();

const { t } = useI18n();
const showEvalBreakdown = ref(false);
</script>

<template>
	<div class="kpi-strip">
		<button type="button" class="kpi-pill" :class="{ active: runPreset === 'all' }" @click="emit('select-preset', 'all')">
			<span class="kpi-label">{{ t('message.bubu.aiops.runs.kpiAll') }}</span>
			<span class="kpi-val mono">{{ summary.total }}</span>
		</button>
		<button type="button" class="kpi-pill is-adopted" :class="{ active: runPreset === 'adopted' }" @click="emit('select-preset', 'adopted')">
			<span class="kpi-label">{{ t('message.bubu.aiops.runs.kpiAdopted') }}</span>
			<span class="kpi-val mono">{{ summary.adopted }}</span>
		</button>
		<button type="button" class="kpi-pill is-up" :class="{ active: runPreset === 'up' }" @click="emit('select-preset', 'up')">
			<span class="kpi-label">{{ t('message.bubu.aiops.runs.kpiHelpful') }}</span>
			<span class="kpi-val mono">{{ summary.feedback_up }}</span>
		</button>
		<button type="button" class="kpi-pill is-down" :class="{ active: runPreset === 'down' }" @click="emit('select-preset', 'down')">
			<span class="kpi-label">{{ t('message.bubu.aiops.runs.kpiInaccurate') }}</span>
			<span class="kpi-val mono">{{ summary.feedback_down }}</span>
		</button>
		<button type="button" class="kpi-pill is-fail" :class="{ active: runPreset === 'failed' }" @click="emit('select-preset', 'failed')">
			<span class="kpi-label">{{ t('message.bubu.aiops.runs.kpiFailed') }}</span>
			<span class="kpi-val mono">{{ summary.failed }}</span>
		</button>
		<button type="button" class="kpi-pill" :class="{ active: runPreset === 'skipped' }" @click="emit('select-preset', 'skipped')">
			<span class="kpi-label">{{ t('message.bubu.aiops.runs.kpiSkipped') }}</span>
			<span class="kpi-val mono">{{ summary.skipped ?? 0 }}</span>
		</button>
		<div v-if="summary.auto_daily_quota !== null && summary.auto_daily_quota !== undefined" class="kpi-pill" style="cursor: default">
			<span class="kpi-label">{{ t('message.bubu.aiops.runs.kpiDailyAutoQuota') }}</span>
			<span class="kpi-val mono">{{ summary.today_auto_used ?? 0 }} / {{ summary.auto_daily_quota }}</span>
		</div>
	</div>

	<div v-if="evalStats" class="eval-bar">
		<div class="eval-metrics">
			<span class="eval-chip">{{ t('message.bubu.aiops.runs.evalAdoption') }} <b>{{ evalStats.adoption_rate }}%</b></span>
			<span class="eval-chip">{{ t('message.bubu.aiops.runs.evalHelpful') }} <b>{{ evalStats.positive_rate }}%</b></span>
			<span v-if="evalStats.total_refs" class="eval-chip">
				{{ t('message.bubu.aiops.runs.evalCitationAccuracy') }} <b>{{ evalStats.evidence_ref_accuracy_rate ?? 0 }}%</b>{{ t('message.bubu.aiops.runs.evalCitationRatio', { verified: evalStats.verified_refs, total: evalStats.total_refs }) }}
			</span>
			<span class="eval-chip">{{ t('message.bubu.aiops.runs.evalAvgLatency') }} <b>{{ evalStats.avg_latency_ms }} ms</b></span>
			<span class="eval-chip">{{ t('message.bubu.aiops.runs.evalAgentMultiStep') }} <b>{{ evalStats.agent_runs }}</b></span>
			<span class="eval-chip">{{ t('message.bubu.aiops.runs.evalTotalTokens') }} <b>{{ evalStats.total_tokens.toLocaleString() }}</b></span>
		</div>
		<el-button
			v-if="evalStats.by_provider.length > 0 || (evalStats.daily_trend && evalStats.daily_trend.length > 0)"
			link
			type="primary"
			size="small"
			@click="showEvalBreakdown = !showEvalBreakdown"
		>
			{{ showEvalBreakdown ? t('message.bubu.aiops.runs.collapseBreakdown') : t('message.bubu.aiops.runs.expandBreakdown') }}
		</el-button>
	</div>

	<div v-if="showEvalBreakdown && evalStats" style="display: flex; flex-direction: column; gap: 10px; margin-bottom: 12px">
		<el-table v-if="evalStats.by_provider.length" :data="evalStats.by_provider" size="small" border>
			<el-table-column prop="label" :label="t('message.bubu.aiops.runs.colProvider')" min-width="220" />
			<el-table-column prop="total" :label="t('message.bubu.aiops.runs.colRunCount')" width="90" align="center" />
			<el-table-column :label="t('message.bubu.aiops.runs.colAdoptionRate')" width="100" align="center">
				<template #default="{ row }">
					<el-tag size="small" type="success" effect="plain">{{ row.adoption_rate }}%</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.runs.colHelpfulRate')" width="100" align="center">
				<template #default="{ row }">
					<el-tag size="small" type="primary" effect="plain">{{ row.positive_rate }}%</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.runs.colCitationAccuracy')" width="125" align="center">
				<template #default="{ row }">
					<el-tag
						v-if="row.evidence_ref_accuracy_rate !== null && row.evidence_ref_accuracy_rate !== undefined"
						size="small"
						type="success"
						effect="plain"
					>
						{{ row.evidence_ref_accuracy_rate }}%
					</el-tag>
					<span v-else class="muted">—</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.runs.colAvgLatency')" width="110" align="right">
				<template #default="{ row }">{{ row.avg_latency_ms }} ms</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.runs.colTotalTokens')" width="120" align="right">
				<template #default="{ row }">{{ row.total_tokens.toLocaleString() }}</template>
			</el-table-column>
		</el-table>

		<el-table v-if="evalStats.daily_trend && evalStats.daily_trend.length" :data="evalStats.daily_trend" size="small" border>
			<el-table-column prop="date" :label="t('message.bubu.aiops.runs.colTrendDate')" width="170" />
			<el-table-column prop="total" :label="t('message.bubu.aiops.runs.colTrendTotal')" width="80" align="center" />
			<el-table-column prop="adopted" :label="t('message.bubu.aiops.runs.colTrendAdopted')" width="85" align="center" />
			<el-table-column label="👍 / 👎" width="95" align="center">
				<template #default="{ row }">{{ row.feedback_up }} / {{ row.feedback_down }}</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.runs.colAvgLatency')" width="110" align="right">
				<template #default="{ row }">{{ row.avg_latency_ms }} ms</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.runs.colTrendTokens')" width="120" align="right">
				<template #default="{ row }">{{ row.total_tokens.toLocaleString() }}</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.runs.colTrendCitations')" min-width="160" align="center">
				<template #default="{ row }">
					<span class="mono">{{ row.verified_refs }} / {{ row.invalid_refs }}</span>
				</template>
			</el-table-column>
		</el-table>
	</div>
</template>

<style scoped>
.kpi-strip {
	display: flex;
	gap: 10px;
	flex-wrap: wrap;
}
.kpi-pill {
	display: flex;
	align-items: center;
	gap: 10px;
	padding: 8px 14px;
	border-radius: 10px;
	border: 1px solid var(--ah-border, #e2e8f0);
	background: var(--ah-surface, #ffffff);
	cursor: pointer;
	transition: all 0.15s;
}
.kpi-pill:hover {
	border-color: var(--el-color-primary);
	background: var(--ah-surface-subtle, #f8fafc);
}
.kpi-pill.active {
	border-color: var(--el-color-primary);
	background: var(--ah-accent-soft, #eff6ff);
	box-shadow: 0 0 0 1px rgba(56, 189, 248, 0.2);
}
.kpi-pill.is-adopted.active {
	border-color: #16a34a;
	background: rgba(22, 163, 74, 0.12);
}
.kpi-pill.is-fail.active {
	border-color: #dc2626;
	background: rgba(220, 38, 38, 0.12);
}
.kpi-label {
	font-size: 12.5px;
	color: var(--ah-ink-secondary, #475569);
	font-weight: 600;
}
.kpi-val {
	font-size: 16px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.eval-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	flex-wrap: wrap;
	padding: 8px 12px;
	margin-bottom: 12px;
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
}
.eval-metrics {
	display: flex;
	align-items: center;
	gap: 14px;
	flex-wrap: wrap;
}
.eval-chip {
	font-size: 12.5px;
	color: var(--ah-ink-secondary, #475569);
}
.eval-chip b {
	color: var(--ah-ink-strong, #0f172a);
	font-weight: 600;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.muted {
	color: var(--ah-ink-muted, #64748b);
}
</style>
