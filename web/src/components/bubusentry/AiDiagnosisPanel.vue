<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	aiopsApi,
	type AiDiagnosisRunItem,
	type AiEvidenceRef,
	type AiEvidenceReport,
	type AiFeedback,
	type AiProviderItem,
	type AiReadinessInfo,
	type AiScenario,
	type AiTargetType,
	type RunbookItem,
} from '/@/api/bubusentry/aiops';
import AiEvidenceReportCard from './AiEvidenceReportCard.vue';
import AiMatchedRunbooksCard from './AiMatchedRunbooksCard.vue';
import AiRunsHistoryStrip from './AiRunsHistoryStrip.vue';
import AiRunSuggestedTitleBar from './AiRunSuggestedTitleBar.vue';
import AiRunInlineEditor from './AiRunInlineEditor.vue';
import AiToolTraceList from './AiToolTraceList.vue';
import AiRunFeedbackBar from './AiRunFeedbackBar.vue';
import MarkdownView from './MarkdownView.vue';
import { formatDateTime } from '/@/utils/bubusentryFormat';

const { t } = useI18n();

const props = withDefaults(
	defineProps<{
		targetType: AiTargetType;
		targetId: number;
		scenario?: AiScenario;
		canHandle?: boolean;
		canConfigure?: boolean;
	}>(),
	{
		canHandle: true,
		canConfigure: false,
	}
);

const emit = defineEmits<{
	(e: 'adopted', run: AiDiagnosisRunItem): void;
	(e: 'diagnosed', run: AiDiagnosisRunItem): void;
	(e: 'title-applied', payload: { incident_id: number; incident_title: string }): void;
}>();

const router = useRouter();

const loading = ref(false);
const running = ref(false);
const adopting = ref(false);
const providers = ref<AiProviderItem[]>([]);
const readiness = ref<AiReadinessInfo | null>(null);
const selectedProviderId = ref<number | null>(null);
const runs = ref<AiDiagnosisRunItem[]>([]);
const activeRunId = ref<number | null>(null);
const runbooks = ref<RunbookItem[]>([]);
const showContextSnapshot = ref(false);
const showToolTrace = ref(false);
const viewMode = ref<'structured' | 'full' | 'raw'>('structured');
const editingRun = ref(false);

async function copyOutput(text: string) {
	try {
		await navigator.clipboard.writeText(text);
		ElMessage.success(t('message.bubu.aiPanel.copiedMarkdown'));
	} catch {
		ElMessage.warning(t('message.bubu.aiPanel.copyManualFallback'));
	}
}

const resolvedScenario = computed<AiScenario>(
	() => props.scenario || (props.targetType === 'alert' ? 'alert_triage' : 'incident_triage')
);

const activeRun = computed<AiDiagnosisRunItem | null>(
	() => runs.value.find((r) => r.id === activeRunId.value) ?? runs.value[0] ?? null
);

const showRawMarkdown = computed({
	get: () => viewMode.value === 'raw',
	set: (val: boolean) => {
		viewMode.value = val ? 'raw' : hasStructuredEvidence(activeRun.value?.evidence_report) ? 'structured' : 'full';
	},
});

const activeTraceStats = computed(() => {
	const steps = activeRun.value?.tool_trace_json || [];
	const ok = steps.filter((s) => s.ok).length;
	const ms = steps.reduce((acc, s) => acc + (Number(s.duration_ms) || 0), 0);
	return { count: steps.length, ok, ms };
});

watch(
	() => activeRun.value?.id,
	() => {
		viewMode.value = hasStructuredEvidence(activeRun.value?.evidence_report) ? 'structured' : 'full';
	}
);

const formatTime = (val?: string | null) => formatDateTime(val);

function isCrossLinkedRun(r: AiDiagnosisRunItem): boolean {
	if (r.target_type !== props.targetType) return true;
	if (props.targetType === 'alert' && r.alert && r.alert !== props.targetId) return true;
	if (props.targetType === 'incident' && r.incident && r.incident !== props.targetId) return true;
	return false;
}

function runOriginFull(r: AiDiagnosisRunItem): string {
	if (r.target_type === 'incident') {
		return r.incident_no
			? t('message.bubu.aiPanel.originIncidentWithNo', { no: r.incident_no })
			: t('message.bubu.aiPanel.originIncidentOnly');
	}
	return r.alert
		? t('message.bubu.aiPanel.originAlertWithId', { id: r.alert })
		: t('message.bubu.aiPanel.originAlertOnly');
}

function runStatusLabel(r: AiDiagnosisRunItem): string {
	const key = `message.bubu.aiPanel.status.${r.status}`;
	const translated = t(key);
	return translated !== key ? translated : r.status_label || r.status;
}

function triggerSourceLabel(r: AiDiagnosisRunItem): string {
	if (r.trigger_mode === 'auto_policy') return t('message.bubu.aiPanel.triggerAutoPolicy');
	if (r.trigger_mode === 'automation') {
		return r.trigger_rule_name
			? t('message.bubu.aiPanel.triggerAutomationWithRule', { rule: r.trigger_rule_name })
			: t('message.bubu.aiPanel.triggerAutomation');
	}
	return t('message.bubu.aiPanel.triggerManual');
}

function jumpToRunsLibrary(onlyAdopted = false) {
	router.push({
		path: '/bubusentry/aiops/runs',
		query: onlyAdopted ? { adopted: '1' } : undefined,
	});
}

function jumpToOriginTarget(r: AiDiagnosisRunItem) {
	if (r.target_type === 'incident' && r.incident) {
		router.push({ path: '/bubusentry/incidents', query: { incident_id: String(r.incident) } });
	} else if (r.target_type === 'alert' && r.alert) {
		router.push({ path: '/bubusentry/alerts', query: { alert_id: String(r.alert) } });
	}
}

function hasStructuredEvidence(report: AiEvidenceReport | null | undefined) {
	if (!report) return false;
	return Boolean(
		(report.facts && report.facts.length > 0) ||
		(report.inferences && report.inferences.length > 0) ||
		(report.unverified_gaps && report.unverified_gaps.length > 0)
	);
}

function resolveEvidenceCitationRoute(refItem: AiEvidenceRef | null | undefined) {
	if (!refItem || !refItem.verified || !refItem.route_path) return null;
	return {
		path: refItem.route_path,
		query: refItem.route_query || {},
	};
}

function replaceRunInList(updated: AiDiagnosisRunItem) {
	const idx = runs.value.findIndex((r) => r.id === updated.id);
	if (idx >= 0) runs.value[idx] = updated;
}

function handleSelectRun(runId: number) {
	activeRunId.value = runId;
	showContextSnapshot.value = false;
	editingRun.value = false;
}

async function fetchProviders() {
	try {
		const [res, readyRes] = await Promise.all([
			aiopsApi.listProviders({ page: 1, page_size: 50, is_active: true }),
			aiopsApi.readiness().catch(() => null),
		]);
		providers.value = res.results || [];
		readiness.value = readyRes;
	} catch {
		providers.value = [];
	}
}

async function loadTargetData() {
	if (!props.targetId) return;
	loading.value = true;
	showContextSnapshot.value = false;
	try {
		const runParams: Record<string, any> = {
			include_linked: '1',
			page_size: 30,
		};
		if (props.targetType === 'alert') runParams.alert = props.targetId;
		else runParams.incident = props.targetId;

		const [runsRes, rbRes] = await Promise.all([
			aiopsApi.listRuns(runParams),
			aiopsApi.runbooksForTarget(props.targetType, props.targetId).catch(() => ({ results: [] })),
		]);
		runs.value = runsRes.results || [];
		runbooks.value = rbRes.results || [];
		if (runs.value.length > 0) {
			if (!activeRunId.value || !runs.value.some((r) => r.id === activeRunId.value)) {
				activeRunId.value = runs.value[0].id;
			}
		} else {
			activeRunId.value = null;
		}
	} finally {
		loading.value = false;
	}
}

async function handleRunDiagnosis() {
	running.value = true;
	try {
		const created = await aiopsApi.triggerRun({
			target_type: props.targetType,
			target_id: props.targetId,
			scenario: resolvedScenario.value,
			provider_id: selectedProviderId.value,
		});
		runs.value = [created, ...runs.value.filter((r) => r.id !== created.id)];
		activeRunId.value = created.id;
		if (created.status === 'succeeded') {
			ElMessage.success(
				t('message.bubu.aiPanel.diagnosisDone', {
					provider: created.provider_name,
					latency: created.latency_ms,
					fallback: created.used_fallback ? t('message.bubu.aiPanel.fallbackSuffix') : '',
				})
			);
			emit('diagnosed', created);
		} else if (created.status === 'failed') {
			ElMessage.error(t('message.bubu.aiPanel.diagnosisFailed', { error: created.error_msg }));
		}
	} catch (err: any) {
		ElMessage.warning(err?.response?.data?.detail || t('message.bubu.aiPanel.diagnosisRequestFailed'));
	} finally {
		running.value = false;
	}
}

async function handleAdopt(run: AiDiagnosisRunItem) {
	adopting.value = true;
	try {
		const res = await aiopsApi.adoptRun(run.id);
		replaceRunInList(res.run);
		if (props.targetType === 'alert' && res.run.incident) {
			ElMessage.success(t('message.bubu.aiPanel.adoptAlertAndIncident'));
		} else if (props.targetType === 'incident' || res.run.incident) {
			ElMessage.success(t('message.bubu.aiPanel.adoptIncident'));
		} else {
			ElMessage.success(t('message.bubu.aiPanel.adoptAlert'));
		}
		emit('adopted', res.run);
	} finally {
		adopting.value = false;
	}
}

async function handleFeedback(run: AiDiagnosisRunItem, fb: AiFeedback) {
	const nextFb: AiFeedback = run.feedback === fb ? '' : fb;
	const updated = await aiopsApi.submitFeedback(run.id, nextFb, run.feedback_note || '');
	replaceRunInList(updated);
	ElMessage.success(
		nextFb === 'up'
			? t('message.bubu.aiPanel.feedbackUpSaved')
			: nextFb === 'down'
				? t('message.bubu.aiPanel.feedbackDownSaved')
				: t('message.bubu.aiPanel.feedbackCleared')
	);
}

async function handleDeleteRun(run: AiDiagnosisRunItem) {
	await ElMessageBox.confirm(t('message.bubu.aiPanel.deleteRunConfirm'), t('message.bubu.aiPanel.deleteRunTitle'), {
		type: 'warning',
	});
	await aiopsApi.removeRun(run.id);
	runs.value = runs.value.filter((r) => r.id !== run.id);
	activeRunId.value = runs.value[0]?.id ?? null;
	editingRun.value = false;
	ElMessage.success(t('message.bubu.aiPanel.deleteRunSuccess'));
}

function startEditRun() {
	if (!props.canHandle) return;
	editingRun.value = true;
}

function handleRunEditSaved(updated: AiDiagnosisRunItem) {
	replaceRunInList(updated);
	editingRun.value = false;
}

defineExpose({
	refresh: loadTargetData,
});

watch(
	() => [props.targetType, props.targetId],
	() => {
		activeRunId.value = null;
		editingRun.value = false;
		loadTargetData();
	}
);

onMounted(async () => {
	await fetchProviders();
	await loadTargetData();
});
</script>

<template>
	<div class="ai-panel" v-loading="loading">
		<!-- L4 Matched Runbooks Card (Always helpful even without LLM) -->
		<AiMatchedRunbooksCard :runbooks="runbooks" @manage="router.push('/bubusentry/runbooks')" />

		<!-- Trigger & Multi-Model Bar -->
		<div class="ai-trigger-card">
			<div class="ai-trigger-head">
				<div>
					<div class="ai-title">
						<span>{{ t('message.bubu.aiPanel.panelTitle') }}</span>
						<el-button link type="primary" size="small" @click="jumpToRunsLibrary(false)">{{ t('message.bubu.aiPanel.runsLibraryLink') }}</el-button>
					</div>
					<div class="ai-sub">
						{{ t('message.bubu.aiPanel.panelSubtitle') }}
					</div>
				</div>
				<div class="ai-trigger-ops">
					<template v-if="providers.length > 0">
						<el-select
							v-model="selectedProviderId"
							clearable
							size="small"
							:placeholder="t('message.bubu.aiPanel.providerPlaceholder')"
							style="width: 185px"
						>
							<el-option
								v-for="p in providers"
								:key="p.id"
								:label="`${p.name}${p.is_default ? t('message.bubu.aiPanel.providerDefaultSuffix') : ''}`"
								:value="p.id"
							/>
						</el-select>
						<el-button
							v-if="canHandle"
							type="primary"
							size="small"
							:loading="running"
							@click="handleRunDiagnosis"
						>
							{{ runs.length > 0 ? t('message.bubu.aiPanel.rerunDiagnosis') : t('message.bubu.aiPanel.startDiagnosis') }}
						</el-button>
					</template>
					<el-button
						v-else
						size="small"
						type="primary"
						plain
						@click="router.push('/bubusentry/aiops/providers')"
					>
						{{ t('message.bubu.aiPanel.configureProviders') }}
					</el-button>
				</div>
			</div>

			<!-- S18-02 Explicit Read-Only Degradation Banner -->
			<el-alert
				v-if="readiness && readiness.degraded_code !== 'ready'"
				:type="readiness.degraded_code === 'quota_exhausted' ? 'warning' : 'info'"
				:closable="false"
				show-icon
				style="margin-bottom: 10px"
				:title="readiness.degraded_reason"
				:description="readiness.action_hint"
			/>

			<!-- Persistent Runs History Selector -->
			<AiRunsHistoryStrip :runs="runs" :active-run-id="activeRun?.id ?? null" @select="handleSelectRun" />

			<!-- Active Run Output Viewer -->
			<div v-if="activeRun" class="run-detail">
				<div class="run-meta-bar">
					<div class="run-badges">
						<el-tag
							size="small"
							:type="activeRun.status === 'succeeded' ? 'success' : activeRun.status === 'failed' ? 'danger' : activeRun.status === 'skipped' ? 'info' : 'warning'"
						>
							{{ runStatusLabel(activeRun) }}
						</el-tag>
						<el-tag
							size="small"
							:type="activeRun.target_type === 'incident' ? 'primary' : 'info'"
							effect="plain"
							:style="isCrossLinkedRun(activeRun) ? { cursor: 'pointer' } : undefined"
							@click="isCrossLinkedRun(activeRun) && jumpToOriginTarget(activeRun)"
						>
							{{ runOriginFull(activeRun) }}{{ isCrossLinkedRun(activeRun) ? t('message.bubu.aiPanel.crossLinkedSuffix') : '' }}
						</el-tag>
						<span class="mono"><b>{{ activeRun.provider_name }}</b> · {{ activeRun.model_name }}</span>
						<el-tag v-if="activeRun.agent_mode" size="small" type="primary" effect="dark">
							{{ t('message.bubu.aiPanel.agentSteps', { count: activeRun.tool_steps_count || (activeRun.tool_trace_json || []).length }) }}
						</el-tag>
						<el-tag v-if="activeRun.used_fallback" size="small" type="warning" effect="light">
							{{ t('message.bubu.aiPanel.fallbackUsedBadge') }}
						</el-tag>
						<el-tag v-if="activeRun.trigger_mode === 'auto_policy'" size="small" type="info" effect="plain">
							{{ t('message.bubu.aiPanel.triggerAutoPolicy') }}
						</el-tag>
						<el-tag v-else-if="activeRun.trigger_mode === 'automation'" size="small" type="warning" effect="plain">
							{{ triggerSourceLabel(activeRun) }}
						</el-tag>
						<el-tag v-else size="small" type="info" effect="light">
							{{ t('message.bubu.aiPanel.triggerManual') }}
						</el-tag>
						<el-tag v-if="activeRun.redacted_count > 0" size="small" type="success" effect="plain">
							{{ t('message.bubu.aiPanel.redactedBadge', { count: activeRun.redacted_count }) }}
						</el-tag>
						<el-tag v-if="activeRun.edited_at" size="small" type="info" effect="light">
							{{ t('message.bubu.aiPanel.editedBadge', { editor: activeRun.edited_by_name }) }}
						</el-tag>
						<span v-if="activeRun.latency_ms !== null" class="mono muted">{{ activeRun.latency_ms }}ms</span>
						<span v-if="activeRun.usage_json?.total_tokens" class="mono muted">
							{{ activeRun.usage_json.total_tokens }} tok
						</span>
					</div>
					<div class="run-ops">
						<div v-if="activeRun.output_markdown && !editingRun" class="view-mode-seg">
							<button
								v-if="hasStructuredEvidence(activeRun.evidence_report)"
								type="button"
								class="vm-btn"
								:class="{ active: viewMode === 'structured' }"
								@click="viewMode = 'structured'"
							>
								{{ t('message.bubu.aiPanel.viewStructured') }}
							</button>
							<button
								type="button"
								class="vm-btn"
								:class="{ active: viewMode === 'full' }"
								@click="viewMode = 'full'"
							>
								{{ t('message.bubu.aiPanel.richView') }}
							</button>
							<button
								type="button"
								class="vm-btn"
								:class="{ active: viewMode === 'raw' }"
								@click="viewMode = 'raw'"
							>
								{{ t('message.bubu.aiPanel.rawMarkdown') }}
							</button>
						</div>
						<el-button
							v-if="canHandle && activeRun.status === 'succeeded' && !editingRun"
							link
							type="primary"
							size="small"
							@click="startEditRun"
						>
							{{ t('message.bubu.aiPanel.editDiagnosis') }}
						</el-button>
						<el-button v-if="activeRun.output_markdown" link type="info" size="small" @click="copyOutput(activeRun.output_markdown)">
							{{ t('message.bubu.domain.actions.copy') }}
						</el-button>
						<el-button
							v-if="(activeRun.tool_trace_json || []).length > 0"
							link
							type="primary"
							size="small"
							@click="showToolTrace = !showToolTrace"
						>
							{{ showToolTrace ? t('message.bubu.aiPanel.collapseTrace') : t('message.bubu.aiPanel.viewTrace', { count: activeRun.tool_trace_json?.length }) }}
						</el-button>
						<el-button link type="info" size="small" @click="showContextSnapshot = !showContextSnapshot">
							{{ showContextSnapshot ? t('message.bubu.aiPanel.hideContextSnapshot') : t('message.bubu.aiPanel.viewContextSnapshot') }}
						</el-button>
						<el-button
							v-if="canHandle && activeRun.status === 'succeeded'"
							link
							type="primary"
							size="small"
							:loading="adopting"
							@click="handleAdopt(activeRun)"
						>
							{{ activeRun.adopted_at ? t('message.bubu.aiPanel.reAdopt') : t('message.bubu.aiPanel.adopt') }}
						</el-button>
						<el-button v-if="canHandle" link type="danger" size="small" @click="handleDeleteRun(activeRun)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
					</div>
				</div>

				<!-- Skipped Reason Banner -->
				<el-alert
					v-if="activeRun.status === 'skipped'"
					type="info"
					:closable="false"
					show-icon
					style="margin-bottom: 10px"
					:title="t('message.bubu.aiPanel.skippedBanner', { reason: activeRun.skip_reason || t('message.bubu.aiPanel.defaultSkipReason'), source: triggerSourceLabel(activeRun) })"
				/>

				<!-- Compact Single-Line Agent Tool Trace Summary Bar -->
				<div
					v-if="activeTraceStats.count > 0"
					class="trace-summary-strip"
					@click="showToolTrace = true"
				>
					<span class="trace-summary-dot" :class="{ warn: activeTraceStats.ok < activeTraceStats.count }" />
					<span class="trace-summary-txt">
						{{
							t('message.bubu.aiPanel.traceSummaryBar', {
								count: activeTraceStats.count,
								ok: activeTraceStats.ok,
								ms: activeTraceStats.ms,
							})
						}}
					</span>
					<el-button link type="primary" size="small" style="margin-left: auto" @click.stop="showToolTrace = true">
						{{ t('message.bubu.aiPanel.inspectTraceLink') }}
					</el-button>
				</div>

				<!-- Context Stats Pills -->
				<div v-if="activeRun.context_stats && Object.keys(activeRun.context_stats).length > 0" class="ctx-stats-bar">
					<span>{{ t('message.bubu.aiPanel.contextStatsLabel') }}</span>
					<span v-if="activeRun.context_stats.raw_events_count" class="stat-pill">{{ t('message.bubu.aiPanel.statRawEvents', { count: activeRun.context_stats.raw_events_count }) }}</span>
					<span v-if="activeRun.context_stats.related_alerts_count" class="stat-pill">{{ t('message.bubu.aiPanel.statRelatedAlerts', { count: activeRun.context_stats.related_alerts_count }) }}</span>
					<span v-if="activeRun.context_stats.correlated_changes_count" class="stat-pill">{{ t('message.bubu.aiPanel.statCorrelatedChanges', { count: activeRun.context_stats.correlated_changes_count }) }}</span>
					<span v-if="activeRun.context_stats.similar_incidents_count" class="stat-pill">{{ t('message.bubu.aiPanel.statSimilarIncidents', { count: activeRun.context_stats.similar_incidents_count }) }}</span>
					<span v-if="activeRun.context_stats.runbooks_count" class="stat-pill">{{ t('message.bubu.aiPanel.statRunbooks', { count: activeRun.context_stats.runbooks_count }) }}</span>
					<span class="muted" style="margin-left: auto">{{ activeRun.created_by_name }} · {{ formatTime(activeRun.created_at) }}</span>
				</div>

				<!-- AI Suggested Consistent Incident Title Banner -->
				<AiRunSuggestedTitleBar
					v-if="!editingRun"
					:run="activeRun"
					:target-type="targetType"
					:can-handle="canHandle"
					@updated="replaceRunInList"
					@title-applied="(payload) => emit('title-applied', payload)"
				/>

				<!-- Inline Manual Editor -->
				<AiRunInlineEditor
					v-if="editingRun"
					:run="activeRun"
					@cancel="editingRun = false"
					@saved="handleRunEditSaved"
				/>

				<!-- View Mode: Focused Brief / Full Report / Raw Markdown -->
				<template v-else>
					<pre v-if="activeRun.output_markdown && showRawMarkdown" class="ai-output-text">{{ activeRun.output_markdown }}</pre>
					<template v-else>
						<el-alert
							v-if="activeRun.status === 'failed'"
							type="error"
							:closable="false"
							show-icon
							:title="activeRun.error_msg || t('message.bubu.aiPanel.diagnosisFailedFallback')"
							style="margin-top: 8px"
						/>
						<AiEvidenceReportCard
							v-if="viewMode === 'structured' && hasStructuredEvidence(activeRun.evidence_report)"
							:report="activeRun.evidence_report"
							:degradation="activeRun.degradation_info"
						/>
						<template v-else>
							<AiEvidenceReportCard
								v-if="activeRun.degradation_info?.degraded"
								:report="null"
								:degradation="activeRun.degradation_info"
							/>
							<div
								v-if="activeRun.output_markdown"
								class="ai-md-body"
								:class="{ 'is-editable': canHandle }"
								:title="canHandle ? t('message.bubu.aiPanel.dblclickToEditTitle') : undefined"
								@dblclick="canHandle && startEditRun()"
							>
								<MarkdownView :content="activeRun.output_markdown" compact />
							</div>
							<div v-else-if="activeRun.status !== 'failed'" class="muted small-txt" style="padding: 12px 0">
								{{ t('message.bubu.aiPanel.pendingOrRunning') }}
							</div>
						</template>
					</template>
				</template>

				<!-- Secondary Drill-Down Drawer: Agent Step-by-Step Tool Trace -->
				<el-drawer
					v-model="showToolTrace"
					direction="rtl"
					append-to-body
					class="ah-sub-drawer"
					:title="t('message.bubu.aiPanel.toolTraceTitle')"
				>
					<AiToolTraceList :run-id="activeRun.id" :steps="activeRun.tool_trace_json || []" />
				</el-drawer>

				<!-- Secondary Drill-Down Drawer: Auditable Redacted Context Snapshot -->
				<el-drawer
					v-model="showContextSnapshot"
					direction="rtl"
					append-to-body
					class="ah-sub-drawer"
					:title="t('message.bubu.aiPanel.contextSnapshotTitle')"
				>
					<pre v-if="activeRun.context_snapshot?.user_prompt" class="snap-drawer-pre">{{ activeRun.context_snapshot.user_prompt }}</pre>
				</el-drawer>

				<!-- Feedback Footer -->
				<AiRunFeedbackBar
					:run="activeRun"
					@feedback="(fb) => handleFeedback(activeRun!, fb)"
					@view-adopted="jumpToRunsLibrary(true)"
				/>
			</div>

			<div v-else-if="providers.length > 0" class="empty-tip">
				{{ t('message.bubu.aiPanel.emptyWithProviders') }}
			</div>
			<div v-else class="empty-tip">
				{{ t('message.bubu.aiPanel.emptyNoProviders') }}
			</div>
		</div>
	</div>
</template>

<style scoped>
.ai-panel {
	display: flex;
	flex-direction: column;
	gap: 12px;
}
.ai-trigger-card {
	background: linear-gradient(180deg, var(--ah-surface-subtle, #f8fafc) 0%, var(--ah-surface, #ffffff) 100%);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	padding: 12px 14px;
}
.ai-trigger-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	gap: 12px;
	flex-wrap: wrap;
}
.ai-title {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	font-size: 14px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.ai-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 3px;
}
.ai-trigger-ops {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.run-detail {
	margin-top: var(--ah-space-3, 12px);
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: var(--ah-radius-card, 12px);
	padding: var(--ah-space-3, 12px) var(--ah-space-4, 16px);
}
.view-mode-seg {
	display: inline-flex;
	align-items: center;
	gap: 2px;
	padding: 2px;
	border-radius: var(--ah-radius-md, 8px);
	border: 1px solid var(--ah-border, #e2e8f0);
	background: var(--ah-surface-subtle, #f1f5f9);
}
.vm-btn {
	padding: 2px var(--ah-space-2, 8px);
	border-radius: var(--ah-radius-sm, 6px);
	border: none;
	background: transparent;
	color: var(--ah-ink-secondary, #475569);
	font-size: 11.5px;
	font-weight: 500;
	cursor: pointer;
	transition: all 0.15s;
}
.vm-btn.active {
	background: var(--ah-surface, #ffffff);
	color: var(--ah-ink-strong, #0f172a);
	font-weight: 600;
	box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}
.trace-summary-strip {
	margin-top: var(--ah-space-2, 8px);
	padding: var(--ah-space-2, 8px) var(--ah-space-3, 12px);
	border-radius: var(--ah-radius-card-inner, 8px);
	border: 1px solid var(--ah-tint-info-border, #bfdbfe);
	background: var(--ah-tint-info-bg, #eff6ff);
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	cursor: pointer;
	transition: border-color 0.15s;
}
.trace-summary-strip:hover {
	border-color: var(--ah-accent, #38bdf8);
}
.trace-summary-dot {
	width: 8px;
	height: 8px;
	border-radius: 50%;
	background: var(--ah-success, #10b981);
	flex-shrink: 0;
}
.trace-summary-dot.warn {
	background: var(--ah-warning, #f59e0b);
}
.trace-summary-txt {
	font-size: 12px;
	font-weight: 500;
	color: var(--ah-tint-info-fg, #1d4ed8);
}
.snap-drawer-pre {
	margin: 0;
	background: #0f172a;
	color: #cbd5e1;
	border-radius: var(--ah-radius-card, 12px);
	padding: var(--ah-space-4, 16px);
	font-size: 12px;
	line-height: 1.55;
	white-space: pre-wrap;
	word-break: break-word;
}
.run-meta-bar {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	padding-bottom: 8px;
	border-bottom: 1px dashed var(--ah-border, #e2e8f0);
}
.run-badges,
.run-ops {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
	font-size: 12px;
}
.ctx-stats-bar {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
	margin-top: 8px;
	font-size: 12px;
	color: var(--ah-ink-secondary, #475569);
}
.stat-pill {
	background: var(--ah-surface-subtle, #f1f5f9);
	color: var(--ah-ink, #334155);
	padding: 1px 7px;
	border-radius: 999px;
	font-size: 11.5px;
}
.ai-output-text {
	margin: 10px 0 0;
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12.5px;
	line-height: 1.6;
	color: var(--ah-ink, #1e293b);
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 6px;
	padding: 10px 12px;
	white-space: pre-wrap;
	word-break: break-word;
}
.ai-md-body {
	margin-top: 10px;
	&.is-editable {
		cursor: text;
	}
}
.empty-tip {
	margin-top: 10px;
	font-size: 12.5px;
	color: var(--ah-ink-muted, #64748b);
	line-height: 1.55;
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
