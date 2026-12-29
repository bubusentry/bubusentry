<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { AiDiagnosisRunItem } from '/@/api/bubusentry/aiops';
import { formatDateTime } from '/@/utils/bubusentryFormat';

defineProps<{
	runs: AiDiagnosisRunItem[];
	activeRunId: number | null;
}>();

const emit = defineEmits<{
	(e: 'select', runId: number): void;
}>();

const { t } = useI18n();
const formatTime = (val?: string | null) => formatDateTime(val);

function runOriginShort(r: AiDiagnosisRunItem): string {
	return r.target_type === 'incident'
		? t('message.bubu.aiPanel.originIncident')
		: t('message.bubu.aiPanel.originAlert');
}
</script>

<template>
	<div v-if="runs.length > 0" class="runs-strip">
		<span class="muted small-txt">{{ t('message.bubu.aiPanel.sharedHistory', { count: runs.length }) }}</span>
		<button
			v-for="r in runs"
			:key="r.id"
			type="button"
			class="run-pill"
			:class="{
				active: activeRunId === r.id,
				failed: r.status === 'failed',
				adopted: Boolean(r.adopted_at),
			}"
			@click="emit('select', r.id)"
		>
			<span class="origin-chip" :class="r.target_type === 'incident' ? 'is-inc' : 'is-alert'">
				{{ runOriginShort(r) }}
			</span>
			<span class="mono">#{{ r.id }}</span>
			<span>{{ r.provider_name || r.model_name }}</span>
			<span v-if="r.adopted_at" class="adopted-dot" :title="t('message.bubu.aiPanel.adoptedTitle')">✓</span>
			<span class="mono muted">{{ formatTime(r.created_at).slice(5, 16) }}</span>
		</button>
	</div>
</template>

<style scoped>
.runs-strip {
	margin-top: 10px;
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.run-pill {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 4px 9px;
	border-radius: 6px;
	border: 1px solid var(--ah-border, #e2e8f0);
	background: var(--ah-surface, #ffffff);
	font-size: 12px;
	color: var(--ah-ink, #334155);
	cursor: pointer;
	transition: all 0.15s;
}
.run-pill.active {
	border-color: #2563eb;
	background: var(--ah-tint-info-bg, #eff6ff);
	color: var(--ah-tint-info-fg, #1d4ed8);
	font-weight: 600;
}
.run-pill.failed {
	border-color: var(--ah-tint-danger-border, #fecaca);
	color: var(--ah-tint-danger-fg, #b91c1c);
}
.run-pill.adopted {
	border-color: #86efac;
}
.run-pill.active.adopted {
	border-color: #2563eb;
}
.origin-chip {
	padding: 0 5px;
	border-radius: 4px;
	font-size: 10.5px;
	font-weight: 600;
	line-height: 1.5;
}
.origin-chip.is-inc {
	background: var(--ah-tint-purple-pill, #ede9fe);
	color: var(--ah-tint-purple-fg, #6d28d9);
}
.origin-chip.is-alert {
	background: #e0f2fe;
	color: var(--ah-tint-info-fg, #0369a1);
}
.adopted-dot {
	color: #16a34a;
	font-weight: 700;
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
