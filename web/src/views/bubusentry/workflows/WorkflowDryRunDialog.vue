<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	workflowsApi,
	type WorkflowExecutionLogItem,
	type WorkflowStepItem,
	type WorkflowTriggerCode,
} from '/@/api/bubusentry/workflows';
import type { MatcherItem } from '/@/api/bubusentry/alert';
import KeyValueEditor from '/@/components/bubusentry/KeyValueEditor.vue';
import { severityLabel } from '/@/utils/bubuDomainI18n';

interface DraftPayload {
	name: string;
	trigger_event: WorkflowTriggerCode;
	match_all: boolean;
	matchers: MatcherItem[];
	steps_json: WorkflowStepItem[];
}

defineProps<{
	execStatusTagType: (st: string) => 'success' | 'warning' | 'danger' | 'info';
	execStatusLabel: (st: string) => string;
	stepStatusTagType: (st: string) => 'success' | 'warning' | 'danger' | 'info';
	stepStatusLabel: (st: string) => string;
	phaseLabel: (phase: string) => string;
}>();

const emit = defineEmits<{
	(e: 'completed'): void;
}>();

const { t } = useI18n();
const SEVERITY_OPTIONS = ['P0', 'P1', 'P2', 'P3', 'P4'];

const visible = ref(false);
const workflowId = ref<number | null>(null);
const draftPayload = ref<DraftPayload | null>(null);
const running = ref(false);
const result = ref<WorkflowExecutionLogItem | null>(null);
const form = reactive({
	severity: 'P0',
	title: '',
	host: '',
	labels: {} as Record<string, string>,
});

function openForWorkflow(id: number) {
	workflowId.value = id;
	draftPayload.value = null;
	result.value = null;
	visible.value = true;
}

function openForDraft(draft: DraftPayload) {
	workflowId.value = null;
	draftPayload.value = draft;
	result.value = null;
	visible.value = true;
}

function close() {
	visible.value = false;
}

async function runDryRun() {
	running.value = true;
	try {
		const sample = {
			severity: form.severity,
			title: form.title,
			host: form.host,
			labels: form.labels,
		};
		if (workflowId.value !== null) {
			result.value = await workflowsApi.dryRun(workflowId.value, { sample });
		} else if (draftPayload.value) {
			result.value = await workflowsApi.dryRunDraft({
				...draftPayload.value,
				sample,
			});
		}
		ElMessage.success(t('message.bubu.workflows.dryRunCompleteToast'));
		emit('completed');
	} finally {
		running.value = false;
	}
}

defineExpose({ openForWorkflow, openForDraft, close });
</script>

<template>
	<el-dialog v-model="visible" :title="t('message.bubu.workflows.dryRunDialogTitle')" width="680px">
		<el-form label-width="112px" size="small">
			<el-form-item :label="t('message.bubu.workflows.dryRunSeverity')">
				<el-select v-model="form.severity" style="width: 150px">
					<el-option v-for="s in SEVERITY_OPTIONS" :key="s" :label="severityLabel(s)" :value="s" />
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.workflows.dryRunTitle')">
				<el-input v-model="form.title" :placeholder="t('message.bubu.workflows.dryRunTitlePlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.workflows.dryRunHost')">
				<el-input v-model="form.host" :placeholder="t('message.bubu.workflows.dryRunHostPlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.workflows.dryRunLabels')">
				<KeyValueEditor v-model="form.labels" />
			</el-form-item>
		</el-form>
		<div style="margin-bottom: 12px; text-align: right">
			<el-button type="primary" :loading="running" @click="runDryRun">
				{{ t('message.bubu.workflows.runDryRunBtn') }}
			</el-button>
		</div>
		<div v-if="result" class="dryrun-box">
			<div style="display: flex; gap: 8px; align-items: center; margin-bottom: 8px; flex-wrap: wrap">
				<el-tag :type="result.matched ? 'success' : 'info'">
					{{ result.matched ? t('message.bubu.workflows.dryRunMatched') : t('message.bubu.workflows.dryRunUnmatched') }}
				</el-tag>
				<el-tag :type="execStatusTagType(result.status)">
					{{ t('message.bubu.workflows.dryRunStatusPrefix', { status: execStatusLabel(result.status) }) }}
				</el-tag>
				<span class="muted">{{ t('message.bubu.workflows.dryRunTotalDuration', { ms: result.duration_ms }) }}</span>
			</div>
			<div v-for="(st, idx) in result.step_results_json || []" :key="idx" class="step-row">
				<el-tag size="small" :type="stepStatusTagType(st.status)">{{ stepStatusLabel(st.status) }}</el-tag>
				<el-tag
					v-if="result.execution_plan?.[idx]"
					size="small"
					:type="result.execution_plan[idx].phase === 'inline' ? 'success' : 'primary'"
					effect="plain"
				>
					{{ phaseLabel(result.execution_plan[idx].phase) }}
				</el-tag>
				<b>#{{ idx + 1 }} {{ st.name }}</b>
				<span>{{ st.summary || st.error }}</span>
			</div>
		</div>
	</el-dialog>
</template>

<style scoped lang="scss">
.dryrun-box {
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 12px;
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
.muted {
	color: var(--ah-ink-muted, #64748b);
	font-size: 12px;
}
</style>
