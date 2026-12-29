<script setup lang="ts">
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AiToolTraceStep } from '/@/api/bubusentry/aiops';

const props = defineProps<{
	runId: number | null;
	steps: AiToolTraceStep[];
}>();

const { t } = useI18n();
const expandedSteps = ref<Record<number, boolean>>({});

watch(
	() => props.runId,
	() => {
		expandedSteps.value = {};
	}
);

function toggleStep(step: number) {
	expandedSteps.value = {
		...expandedSteps.value,
		[step]: !expandedSteps.value[step],
	};
}
</script>

<template>
	<div v-if="steps.length > 0" class="drawer-trace-list">
		<div v-for="st in steps" :key="st.step" class="trace-step-card">
			<div class="trace-step-head" @click="toggleStep(st.step)">
				<span class="trace-step-num">{{ t('message.bubu.aiPanel.stepLabel', { step: st.step }) }}</span>
				<code class="mono">{{ st.tool_name }}</code>
				<el-tag
					size="small"
					:type="st.source === 'blocked' ? 'danger' : st.source === 'mcp_http' ? 'primary' : 'info'"
					effect="plain"
				>
					{{ st.source_name || st.source }}
				</el-tag>
				<el-tag size="small" :type="st.ok ? 'success' : 'danger'">
					{{ st.ok ? t('message.bubu.aiPanel.traceOk') : t('message.bubu.aiPanel.traceBlockedOrFailed') }}
				</el-tag>
				<span class="mono muted" style="margin-left: auto">{{ st.duration_ms }}ms</span>
				<el-button link type="primary" size="small">
					{{ expandedSteps[st.step] ? t('message.bubu.aiPanel.collapseStepJson') : t('message.bubu.aiPanel.expandStepJson') }}
				</el-button>
			</div>
			<div v-if="expandedSteps[st.step]" class="trace-step-body">
				<div class="trace-kv">
					<span class="muted">{{ t('message.bubu.aiPanel.traceArgsLabel') }}</span>
					<code class="mono">{{ JSON.stringify(st.arguments || {}) }}</code>
				</div>
				<div v-if="st.error" class="trace-err">{{ st.error }}</div>
				<pre v-else-if="st.result_preview" class="trace-pre">{{ st.result_preview }}</pre>
			</div>
		</div>
	</div>
</template>

<style scoped>
.drawer-trace-list {
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-3, 12px);
}
.trace-step-card {
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: var(--ah-radius-card, 12px);
	background: var(--ah-surface-subtle, #f8fafc);
	padding: var(--ah-space-3, 12px);
}
.trace-step-head {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
	cursor: pointer;
}
.trace-step-num {
	font-size: 11px;
	font-weight: 700;
	color: var(--ah-tint-indigo-fg, #3730a3);
	background: var(--ah-tint-indigo-bg, #eef2ff);
	border: 1px solid var(--ah-tint-indigo-border, #c7d2fe);
	padding: 1px 6px;
	border-radius: 4px;
}
.trace-kv {
	font-size: 12px;
	margin: 6px 0 4px;
	word-break: break-all;
}
.trace-err {
	font-size: 12px;
	color: #dc2626;
}
.trace-pre {
	margin: 0;
	max-height: 140px;
	overflow: auto;
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border-subtle, #f1f5f9);
	border-radius: 4px;
	padding: 6px 8px;
	font-size: 11.5px;
	white-space: pre-wrap;
	word-break: break-word;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.muted {
	color: var(--ah-ink-muted, #64748b);
}
</style>
