<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	aiopsApi,
	type AiDiagnosisRunItem,
	type AiDiagnosisRunSummary,
	type AiEvalStats,
	type AiFeedback,
	type AiProviderItem,
	type AiReadinessInfo,
} from '/@/api/bubusentry/aiops';
import AiEvidenceReportCard from '/@/components/bubusentry/AiEvidenceReportCard.vue';
import AiToolTraceList from '/@/components/bubusentry/AiToolTraceList.vue';
import MarkdownView from '/@/components/bubusentry/MarkdownView.vue';
import MarkdownEditor from '/@/components/bubusentry/MarkdownEditor.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { formatDateTime } from '/@/utils/bubusentryFormat';
import AiRunsEvalSummary, { type AiRunPreset } from './AiRunsEvalSummary.vue';
import AiRunsTable, { type AiRunsFilterState } from './AiRunsTable.vue';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);

const loading = ref(false);
const runs = ref<AiDiagnosisRunItem[]>([]);
const providers = ref<AiProviderItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const runPreset = ref<AiRunPreset>('all');

const summary = reactive<AiDiagnosisRunSummary>({
	total: 0,
	succeeded: 0,
	failed: 0,
	skipped: 0,
	adopted: 0,
	feedback_up: 0,
	feedback_down: 0,
	today_auto_used: 0,
	auto_daily_quota: null,
});

const filters = reactive<AiRunsFilterState>({
	target_type: '',
	trigger_mode: '',
	provider: '',
	search: '',
});

const evalStats = ref<AiEvalStats | null>(null);
const readiness = ref<AiReadinessInfo | null>(null);

const drawerVisible = ref(false);
const activeRun = ref<AiDiagnosisRunItem | null>(null);
const drawerViewMode = ref<'structured' | 'full' | 'raw'>('structured');
const drawerShowTrace = ref(false);
const drawerShowContext = ref(false);
const drawerAdopting = ref(false);
const drawerEditing = ref(false);
const drawerSavingEdit = ref(false);
const drawerEditTitle = ref('');
const drawerEditMarkdown = ref('');
const drawerApplyingTitle = ref(false);

const hasDrawerStructuredEvidence = computed(() => {
	const r = activeRun.value?.evidence_report;
	if (!r) return false;
	return Boolean(
		(r.facts && r.facts.length > 0) ||
		(r.inferences && r.inferences.length > 0) ||
		(r.unverified_gaps && r.unverified_gaps.length > 0)
	);
});

const drawerShowRaw = computed({
	get: () => drawerViewMode.value === 'raw',
	set: (val: boolean) => {
		drawerViewMode.value = val ? 'raw' : hasDrawerStructuredEvidence.value ? 'structured' : 'full';
	},
});

const drawerTraceStats = computed(() => {
	const steps = activeRun.value?.tool_trace_json || [];
	const ok = steps.filter((s) => s.ok).length;
	const ms = steps.reduce((acc, s) => acc + (Number(s.duration_ms) || 0), 0);
	return { count: steps.length, ok, ms };
});

const formatTime = (val?: string | null) => formatDateTime(val);

function runStatusLabel(row: AiDiagnosisRunItem): string {
	const key = `message.bubu.aiops.common.status.${row.status}`;
	const translated = t(key);
	return translated !== key ? translated : row.status_label || row.status;
}

async function fetchProviders() {
	try {
		const res = await aiopsApi.listProviders({ page: 1, page_size: 100 });
		providers.value = res.results || [];
	} catch {
		providers.value = [];
	}
}

async function fetchSummary() {
	try {
		const [res, ev, rd] = await Promise.all([
			aiopsApi.runsSummary(),
			aiopsApi.evalStats(),
			aiopsApi.readiness().catch(() => null),
		]);
		Object.assign(summary, res);
		evalStats.value = ev;
		readiness.value = rd;
	} catch {
		// ignore
	}
}

async function fetchRuns(resetPage = false) {
	if (resetPage) page.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = {
			page: page.value,
			page_size: pageSize.value,
		};
		if (runPreset.value === 'adopted') params.adopted = '1';
		else if (runPreset.value === 'up') params.feedback = 'up';
		else if (runPreset.value === 'down') params.feedback = 'down';
		else if (runPreset.value === 'failed') params.status = 'failed';
		else if (runPreset.value === 'skipped') params.status = 'skipped';
		if (filters.target_type) params.target_type = filters.target_type;
		if (filters.trigger_mode) params.trigger_mode = filters.trigger_mode;
		if (filters.provider) params.provider = filters.provider;
		if (filters.search.trim()) params.search = filters.search.trim();

		const res = await aiopsApi.listRuns(params);
		runs.value = res.results || [];
		total.value = res.count || 0;
	} finally {
		loading.value = false;
	}
}

function selectPreset(preset: AiRunPreset) {
	runPreset.value = preset;
	fetchRuns(true);
}

function resetFilters() {
	runPreset.value = 'all';
	filters.target_type = '';
	filters.trigger_mode = '';
	filters.provider = '';
	filters.search = '';
	fetchRuns(true);
}

function openDetail(row: AiDiagnosisRunItem) {
	activeRun.value = row;
	const r = row.evidence_report;
	const hasStruct = Boolean(
		r &&
			((r.facts && r.facts.length > 0) ||
				(r.inferences && r.inferences.length > 0) ||
				(r.unverified_gaps && r.unverified_gaps.length > 0))
	);
	drawerViewMode.value = hasStruct ? 'structured' : 'full';
	drawerShowTrace.value = false;
	drawerShowContext.value = false;
	drawerEditing.value = false;
	drawerVisible.value = true;
}

function startDrawerEdit(row: AiDiagnosisRunItem) {
	if (!canHandle.value) return;
	drawerEditTitle.value = row.suggested_title || '';
	drawerEditMarkdown.value = row.output_markdown || '';
	drawerEditing.value = true;
}

async function saveDrawerEdit(row: AiDiagnosisRunItem) {
	if (!drawerEditMarkdown.value.trim()) {
		ElMessage.warning(t('message.bubu.aiops.runs.editEmptyWarning'));
		return;
	}
	drawerSavingEdit.value = true;
	try {
		const updated = await aiopsApi.updateRun(row.id, {
			suggested_title: drawerEditTitle.value.trim(),
			output_markdown: drawerEditMarkdown.value.trim(),
		});
		const idx = runs.value.findIndex((r) => r.id === row.id);
		if (idx >= 0) runs.value[idx] = updated;
		activeRun.value = updated;
		drawerEditing.value = false;
		ElMessage.success(t('message.bubu.aiops.runs.editSaveSuccess'));
	} finally {
		drawerSavingEdit.value = false;
	}
}

async function handleDrawerApplyTitle(row: AiDiagnosisRunItem) {
	if (!row.suggested_title?.trim()) return;
	drawerApplyingTitle.value = true;
	try {
		const res = await aiopsApi.applyRunTitle(row.id, row.suggested_title.trim());
		const idx = runs.value.findIndex((r) => r.id === row.id);
		if (idx >= 0) runs.value[idx] = res.run;
		activeRun.value = res.run;
		ElMessage.success(
			t('message.bubu.aiops.runs.applyTitleSuccess', {
				no: res.incident_no,
				title: res.incident_title,
			})
		);
	} catch (err: any) {
		ElMessage.warning(err?.response?.data?.detail || t('message.bubu.aiops.runs.applyTitleFailed'));
	} finally {
		drawerApplyingTitle.value = false;
	}
}

function jumpToAlert(alertId: number) {
	router.push({ path: '/bubusentry/alerts', query: { alert_id: String(alertId) } });
}

function jumpToIncident(incidentId: number) {
	router.push({ path: '/bubusentry/incidents', query: { incident_id: String(incidentId) } });
}

async function copyOutput(text: string) {
	try {
		await navigator.clipboard.writeText(text);
		ElMessage.success(t('message.bubu.aiops.runs.copiedMarkdown'));
	} catch {
		ElMessage.warning(t('message.bubu.domain.actions.copyFailed'));
	}
}

async function handleAdopt(row: AiDiagnosisRunItem) {
	drawerAdopting.value = true;
	try {
		const res = await aiopsApi.adoptRun(row.id);
		const idx = runs.value.findIndex((r) => r.id === row.id);
		if (idx >= 0) runs.value[idx] = res.run;
		if (activeRun.value?.id === row.id) activeRun.value = res.run;
		ElMessage.success(
			res.run.incident
				? t('message.bubu.aiops.runs.adoptIncidentSuccess')
				: t('message.bubu.aiops.runs.adoptAlertSuccess')
		);
		await fetchSummary();
	} finally {
		drawerAdopting.value = false;
	}
}

async function handleFeedback(row: AiDiagnosisRunItem, fb: AiFeedback) {
	const nextFb: AiFeedback = row.feedback === fb ? '' : fb;
	const updated = await aiopsApi.submitFeedback(row.id, nextFb, row.feedback_note || '');
	const idx = runs.value.findIndex((r) => r.id === row.id);
	if (idx >= 0) runs.value[idx] = updated;
	if (activeRun.value?.id === row.id) activeRun.value = updated;
	ElMessage.success(
		nextFb === 'up'
			? t('message.bubu.aiops.runs.feedbackUpSaved')
			: nextFb === 'down'
				? t('message.bubu.aiops.runs.feedbackDownSaved')
				: t('message.bubu.aiops.runs.feedbackCleared')
	);
	await fetchSummary();
}

async function handleDelete(row: AiDiagnosisRunItem) {
	await ElMessageBox.confirm(
		t('message.bubu.aiops.runs.deleteConfirm', { id: row.id }),
		t('message.bubu.domain.feedback.confirmDeleteTitle'),
		{ type: 'warning' }
	);
	await aiopsApi.removeRun(row.id);
	if (activeRun.value?.id === row.id) {
		drawerVisible.value = false;
		activeRun.value = null;
	}
	ElMessage.success(t('message.bubu.aiops.runs.deleteSuccess'));
	await Promise.all([fetchRuns(), fetchSummary()]);
}

function syncFromRoute() {
	if (String(route.query.adopted || '') === '1') {
		runPreset.value = 'adopted';
	} else if (String(route.query.status || '') === 'failed') {
		runPreset.value = 'failed';
	}
}

async function refreshAll() {
	await Promise.all([fetchProviders(), fetchSummary(), fetchRuns(true)]);
}

watch(
	() => [route.query.adopted, route.query.status],
	() => {
		syncFromRoute();
		if (workspaceStore.activeWorkspaceId) fetchRuns(true);
	}
);

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		if (wsId) refreshAll();
	}
);

onMounted(async () => {
	syncFromRoute();
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	if (workspaceStore.activeWorkspaceId) await refreshAll();
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.aiops.runs.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.aiops.runs.pageDesc') }}
				</p>
			</div>
			<div style="display: flex; gap: 8px; flex-wrap: wrap">
				<el-button plain @click="router.push('/bubusentry/runbooks')">{{ t('message.bubu.aiops.common.runbooksNav') }}</el-button>
				<el-button type="primary" plain @click="router.push('/bubusentry/aiops/providers')">{{ t('message.bubu.aiops.common.modelsAndMcpNav') }}</el-button>
			</div>
		</header>

		<el-alert
			v-if="readiness && readiness.degraded_code !== 'ready'"
			:type="readiness.degraded_code === 'quota_exhausted' ? 'warning' : 'info'"
			:closable="false"
			show-icon
			:title="readiness.degraded_reason"
			:description="readiness.action_hint"
		/>

		<section class="panel-card">
			<AiRunsEvalSummary
				:summary="summary"
				:eval-stats="evalStats"
				:run-preset="runPreset"
				@select-preset="selectPreset"
			/>

			<AiRunsTable
				v-model:page="page"
				v-model:page-size="pageSize"
				:loading="loading"
				:runs="runs"
				:providers="providers"
				:filters="filters"
				:total="total"
				:can-handle="canHandle"
				:run-status-label="runStatusLabel"
				@search="fetchRuns"
				@reset="resetFilters"
				@open-detail="openDetail"
				@adopt="handleAdopt"
				@delete="handleDelete"
				@jump-alert="jumpToAlert"
				@jump-incident="jumpToIncident"
			/>
		</section>

		<!-- Full Markdown Report & Auditable Context Drawer -->
		<el-drawer
			v-model="drawerVisible"
			:title="activeRun ? t('message.bubu.aiops.runs.drawerTitleWithId', { id: activeRun.id }) : t('message.bubu.aiops.runs.drawerTitle')"
			size="700px"
			destroy-on-close
		>
			<div v-if="activeRun" class="run-drawer-body">
				<div class="drawer-target-bar">
					<el-tag size="small" :type="activeRun.target_type === 'incident' ? 'primary' : 'info'" effect="plain">
						{{ activeRun.target_type === 'incident' ? t('message.bubu.aiops.runs.incidentScope') : t('message.bubu.aiops.runs.alertScope') }}
					</el-tag>
					<el-button v-if="activeRun.incident" size="small" type="primary" plain @click="jumpToIncident(activeRun.incident)">
						{{ t('message.bubu.aiops.runs.goIncidentBtn', { no: activeRun.incident_no || `#${activeRun.incident}` }) }}
					</el-button>
					<el-button v-if="activeRun.alert" size="small" plain @click="jumpToAlert(activeRun.alert)">
						{{ t('message.bubu.aiops.runs.goAlertBtn', { id: activeRun.alert }) }}
					</el-button>
				</div>

				<div class="drawer-meta-box">
					<div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
						<el-tag size="small" :type="activeRun.status === 'succeeded' ? 'success' : activeRun.status === 'failed' ? 'danger' : 'warning'">
							{{ runStatusLabel(activeRun) }}
						</el-tag>
						<span class="mono"><b>{{ activeRun.provider_name }}</b> · {{ activeRun.model_name }}</span>
						<el-tag v-if="activeRun.agent_mode" size="small" type="primary" effect="dark">
							{{ t('message.bubu.aiops.runs.agentStepsBadge', { count: activeRun.tool_steps_count || (activeRun.tool_trace_json || []).length }) }}
						</el-tag>
						<el-tag v-if="activeRun.used_fallback" size="small" type="warning" effect="light">
							{{ t('message.bubu.aiops.runs.fallbackUsedBadge') }}
						</el-tag>
						<el-tag v-if="activeRun.redacted_count > 0" size="small" type="success" effect="plain">
							{{ t('message.bubu.aiops.runs.redactedBadge', { count: activeRun.redacted_count }) }}
						</el-tag>
						<el-tag v-if="activeRun.adopted_at" size="small" type="success" effect="dark">
							{{ t('message.bubu.aiops.runs.adoptedAtBadge', { time: formatTime(activeRun.adopted_at) }) }}
						</el-tag>
						<el-tag v-if="activeRun.edited_at" size="small" type="info" effect="light">
							{{ t('message.bubu.aiops.runs.editedBadge', { editor: activeRun.edited_by_name }) }}
						</el-tag>
					</div>
					<div class="muted small-txt" style="margin-top: 6px">
						{{ t('message.bubu.aiops.runs.metaSummary', { creator: activeRun.created_by_name, time: formatTime(activeRun.created_at) }) }}
						<span v-if="activeRun.latency_ms !== null" class="mono">{{ t('message.bubu.aiops.runs.metaLatency', { ms: activeRun.latency_ms }) }}</span>
						<span v-if="activeRun.usage_json?.total_tokens" class="mono">{{ t('message.bubu.aiops.runs.metaTokens', { count: activeRun.usage_json.total_tokens }) }}</span>
					</div>
				</div>

				<div class="drawer-ops-bar">
					<el-button
						v-if="canHandle && activeRun.status === 'succeeded'"
						type="primary"
						size="small"
						:loading="drawerAdopting"
						@click="handleAdopt(activeRun)"
					>
						{{ activeRun.adopted_at ? t('message.bubu.aiops.runs.reAdoptBtn') : t('message.bubu.aiops.runs.adoptBtn') }}
					</el-button>
					<el-button
						v-if="activeRun.status === 'succeeded'"
						size="small"
						:type="activeRun.feedback === 'up' ? 'success' : 'default'"
						:plain="activeRun.feedback !== 'up'"
						@click="handleFeedback(activeRun, 'up')"
					>
						{{ t('message.bubu.aiops.runs.helpfulBtn') }}
					</el-button>
					<el-button
						v-if="activeRun.status === 'succeeded'"
						size="small"
						:type="activeRun.feedback === 'down' ? 'danger' : 'default'"
						:plain="activeRun.feedback !== 'down'"
						@click="handleFeedback(activeRun, 'down')"
					>
						{{ t('message.bubu.aiops.runs.inaccurateBtn') }}
					</el-button>
					<el-button
						v-if="canHandle && activeRun.status === 'succeeded' && !drawerEditing"
						size="small"
						plain
						@click="startDrawerEdit(activeRun)"
					>
						{{ t('message.bubu.aiops.runs.editContentBtn') }}
					</el-button>
					<el-button
						v-if="hasDrawerStructuredEvidence && !drawerEditing"
						size="small"
						:type="drawerViewMode === 'structured' ? 'primary' : 'default'"
						:plain="drawerViewMode !== 'structured'"
						@click="drawerViewMode = 'structured'"
					>
						{{ t('message.bubu.aiops.runs.viewStructuredBtn') }}
					</el-button>
					<el-button
						v-if="activeRun.output_markdown && !drawerEditing"
						size="small"
						:type="drawerViewMode === 'full' ? 'primary' : 'default'"
						:plain="drawerViewMode !== 'full'"
						@click="drawerViewMode = 'full'"
					>
						{{ t('message.bubu.aiops.runs.richViewBtn') }}
					</el-button>
					<el-button
						v-if="activeRun.output_markdown && !drawerEditing"
						size="small"
						:type="drawerViewMode === 'raw' ? 'primary' : 'default'"
						:plain="drawerViewMode !== 'raw'"
						@click="drawerViewMode = 'raw'"
					>
						{{ t('message.bubu.aiops.runs.rawMarkdownBtn') }}
					</el-button>
					<el-button v-if="activeRun.output_markdown" size="small" plain @click="copyOutput(activeRun.output_markdown)">
						{{ t('message.bubu.domain.actions.copy') }}
					</el-button>
					<el-button
						v-if="activeRun.context_snapshot?.user_prompt"
						size="small"
						plain
						@click="drawerShowContext = !drawerShowContext"
					>
						{{ drawerShowContext ? t('message.bubu.aiops.runs.hideContextBtn') : t('message.bubu.aiops.runs.viewContextBtn') }}
					</el-button>
				</div>

				<div v-if="drawerTraceStats.count > 0" class="drawer-trace-summary" @click="drawerShowTrace = true">
					<span class="drawer-trace-dot" :class="{ warn: drawerTraceStats.ok < drawerTraceStats.count }" />
					<span class="drawer-trace-txt">
						{{
							t('message.bubu.aiops.runs.traceSummaryBar', {
								count: drawerTraceStats.count,
								ok: drawerTraceStats.ok,
								ms: drawerTraceStats.ms,
							})
						}}
					</span>
					<el-button link type="primary" size="small" style="margin-left: auto" @click.stop="drawerShowTrace = true">
						{{ t('message.bubu.aiops.runs.inspectTraceBtn') }}
					</el-button>
				</div>

				<div v-if="!drawerEditing && activeRun.suggested_title" class="drawer-st-bar">
					<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap; flex: 1">
						<span class="drawer-st-badge">{{ t('message.bubu.aiops.runs.suggestedTitleBadge') }}</span>
						<b>{{ activeRun.suggested_title }}</b>
					</div>
					<el-button
						v-if="canHandle && activeRun.incident"
						size="small"
						type="primary"
						plain
						:loading="drawerApplyingTitle"
						@click="handleDrawerApplyTitle(activeRun)"
					>
						{{ t('message.bubu.aiops.runs.applyTitleBtn') }}
					</el-button>
				</div>

				<AiEvidenceReportCard
					v-if="!drawerEditing && !drawerShowRaw"
					:report="drawerViewMode === 'structured' ? activeRun.evidence_report : null"
					:degradation="activeRun.degradation_info"
				/>

				<div v-if="drawerEditing" class="drawer-editor-box">
					<el-input
						v-model="drawerEditTitle"
						size="small"
						maxlength="255"
						:placeholder="t('message.bubu.aiops.runs.editTitlePlaceholder')"
						style="margin-bottom: 8px"
					>
						<template #prepend>{{ t('message.bubu.aiops.runs.editTitlePrepend') }}</template>
					</el-input>
					<MarkdownEditor
						v-model="drawerEditMarkdown"
						mode="full"
						:rows="12"
						:placeholder="t('message.bubu.aiops.runs.editMarkdownPlaceholder')"
					/>
					<div style="display: flex; justify-content: flex-end; gap: 8px; margin-top: 8px">
						<el-button size="small" @click="drawerEditing = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
						<el-button size="small" type="primary" :loading="drawerSavingEdit" @click="saveDrawerEdit(activeRun)">
							{{ t('message.bubu.aiops.runs.saveRevisionBtn') }}
						</el-button>
					</div>
				</div>

				<el-alert
					v-else-if="activeRun.status === 'failed'"
					type="error"
					:closable="false"
					show-icon
					:title="activeRun.error_msg || t('message.bubu.aiops.runs.failedFallback')"
				/>
				<pre v-else-if="activeRun.output_markdown && drawerShowRaw" class="drawer-raw-pre">{{ activeRun.output_markdown }}</pre>
				<div
					v-else-if="activeRun.output_markdown && (drawerViewMode === 'full' || !hasDrawerStructuredEvidence)"
					class="drawer-md-card"
					:title="canHandle ? t('message.bubu.aiops.runs.dblclickEditTitle') : undefined"
					@dblclick="canHandle && startDrawerEdit(activeRun)"
				>
					<MarkdownView :content="activeRun.output_markdown" />
				</div>
				<div v-else-if="!hasDrawerStructuredEvidence" class="muted small-txt">{{ t('message.bubu.aiops.runs.emptyOutput') }}</div>

				<el-drawer
					v-model="drawerShowTrace"
					direction="rtl"
					append-to-body
					class="ah-sub-drawer"
					:title="t('message.bubu.aiops.runs.traceTitle', { count: activeRun.tool_trace_json?.length || 0 })"
				>
					<AiToolTraceList :run-id="activeRun.id" :steps="activeRun.tool_trace_json || []" />
				</el-drawer>

				<el-drawer
					v-model="drawerShowContext"
					direction="rtl"
					append-to-body
					class="ah-sub-drawer"
					:title="t('message.bubu.aiops.runs.contextSnapshotTitle')"
				>
					<pre v-if="activeRun.context_snapshot?.user_prompt" class="drawer-snap-pre">{{ activeRun.context_snapshot.user_prompt }}</pre>
				</el-drawer>
			</div>
		</el-drawer>
	</div>
</template>

<style scoped>
.bubusentry-page {
	padding: 18px 22px;
	display: flex;
	flex-direction: column;
	gap: 14px;
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	gap: 14px;
	flex-wrap: wrap;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #64748b);
}
.panel-card {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 12px;
	padding: 16px 18px;
	display: flex;
	flex-direction: column;
	gap: 14px;
}
.run-drawer-body {
	display: flex;
	flex-direction: column;
	gap: 12px;
}
.drawer-target-bar {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.drawer-meta-box {
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 10px 12px;
}
.drawer-ops-bar {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.drawer-snap-pre {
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
.drawer-raw-pre {
	margin: 0;
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12.5px;
	line-height: 1.6;
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 12px;
	white-space: pre-wrap;
	word-break: break-word;
}
.drawer-md-card {
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 12px 14px;
	background: var(--ah-surface, #ffffff);
}
.drawer-st-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	flex-wrap: wrap;
	padding: 8px 12px;
	border-radius: 8px;
	background: var(--ah-accent-soft, #f5f3ff);
	border: 1px solid var(--ah-border-strong, #ddd6fe);
	font-size: 13px;
	color: var(--ah-ink-strong, #1e1b4b);
}
.drawer-st-badge {
	font-size: 11.5px;
	font-weight: 700;
	color: var(--ah-accent-link, #6d28d9);
	background: var(--ah-surface, #ede9fe);
	padding: 2px 7px;
	border-radius: 5px;
}
.drawer-editor-box {
	border: 1px solid var(--ah-border-strong, #cbd5e1);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #f8fafc);
}
.drawer-trace-summary {
	padding: var(--ah-space-2, 8px) var(--ah-space-3, 12px);
	border-radius: var(--ah-radius-card-inner, 8px);
	border: 1px solid var(--ah-tint-info-border, #bfdbfe);
	background: var(--ah-tint-info-bg, #eff6ff);
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	cursor: pointer;
}
.drawer-trace-dot {
	width: 8px;
	height: 8px;
	border-radius: 50%;
	background: var(--ah-success, #10b981);
	flex-shrink: 0;
}
.drawer-trace-dot.warn {
	background: var(--ah-warning, #f59e0b);
}
.drawer-trace-txt {
	font-size: 12px;
	font-weight: 500;
	color: var(--ah-tint-info-fg, #1d4ed8);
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
