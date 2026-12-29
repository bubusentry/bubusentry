<script setup lang="ts">
import { computed, onDeactivated, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	workflowsApi,
	type EventWorkflowItem,
	type WorkflowActionMeta,
	type WorkflowExecutionLogItem,
	type WorkflowStepItem,
	type WorkflowTriggerCode,
} from '/@/api/bubusentry/workflows';
import { aiopsApi, type AiProviderItem } from '/@/api/bubusentry/aiops';
import { notificationApi, type NotificationChannelItem } from '/@/api/bubusentry/oncall';
import { openplatformApi, type OutboundConnectorItem } from '/@/api/bubusentry/openplatform';
import { statusPageApi, type StatusPageItem } from '/@/api/bubusentry/statuspage';
import { workspaceApi, type TeamItem, type WorkspaceMemberItem } from '/@/api/bubusentry/workspace';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import WorkflowRulesTab from './WorkflowRulesTab.vue';
import WorkflowExecutionsTab from './WorkflowExecutionsTab.vue';
import WorkflowEditorDrawer from './WorkflowEditorDrawer.vue';
import WorkflowDryRunDialog from './WorkflowDryRunDialog.vue';
import WorkflowExecutionDetailDrawer from './WorkflowExecutionDetailDrawer.vue';

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const activeTab = useRouteTab<'workflows' | 'executions'>('workflows', ['workflows', 'executions']);
const triggers = ref<Array<{ code: WorkflowTriggerCode; label: string }>>([]);
const actionsCatalog = ref<WorkflowActionMeta[]>([]);

const editorDrawerRef = ref<InstanceType<typeof WorkflowEditorDrawer> | null>(null);
const dryRunDialogRef = ref<InstanceType<typeof WorkflowDryRunDialog> | null>(null);

const TRIGGER_I18N_KEY_MAP: Record<string, string> = {
	'alert.ingested': 'message.bubu.workflows.triggerCatalog.alertIngested',
	'incident.created': 'message.bubu.workflows.triggerCatalog.incidentCreated',
	'incident.acknowledged': 'message.bubu.workflows.triggerCatalog.incidentAcknowledged',
	'incident.resolved': 'message.bubu.workflows.triggerCatalog.incidentResolved',
	'incident.escalated': 'message.bubu.workflows.triggerCatalog.incidentEscalated',
};

const ACTION_I18N_KEY_MAP: Record<string, { category: string; label: string; desc: string }> = {
	set_severity: {
		category: 'message.bubu.workflows.actionCatalog.setSeverity.category',
		label: 'message.bubu.workflows.actionCatalog.setSeverity.label',
		desc: 'message.bubu.workflows.actionCatalog.setSeverity.desc',
	},
	set_labels: {
		category: 'message.bubu.workflows.actionCatalog.setLabels.category',
		label: 'message.bubu.workflows.actionCatalog.setLabels.label',
		desc: 'message.bubu.workflows.actionCatalog.setLabels.desc',
	},
	assign_owner: {
		category: 'message.bubu.workflows.actionCatalog.assignOwner.category',
		label: 'message.bubu.workflows.actionCatalog.assignOwner.label',
		desc: 'message.bubu.workflows.actionCatalog.assignOwner.desc',
	},
	launch_warroom: {
		category: 'message.bubu.workflows.actionCatalog.launchWarroom.category',
		label: 'message.bubu.workflows.actionCatalog.launchWarroom.label',
		desc: 'message.bubu.workflows.actionCatalog.launchWarroom.desc',
	},
	trigger_ai_diagnosis: {
		category: 'message.bubu.workflows.actionCatalog.triggerAiDiagnosis.category',
		label: 'message.bubu.workflows.actionCatalog.triggerAiDiagnosis.label',
		desc: 'message.bubu.workflows.actionCatalog.triggerAiDiagnosis.desc',
	},
	dispatch_outbound: {
		category: 'message.bubu.workflows.actionCatalog.dispatchOutbound.category',
		label: 'message.bubu.workflows.actionCatalog.dispatchOutbound.label',
		desc: 'message.bubu.workflows.actionCatalog.dispatchOutbound.desc',
	},
	create_status_draft: {
		category: 'message.bubu.workflows.actionCatalog.createStatusDraft.category',
		label: 'message.bubu.workflows.actionCatalog.createStatusDraft.label',
		desc: 'message.bubu.workflows.actionCatalog.createStatusDraft.desc',
	},
	send_notification: {
		category: 'message.bubu.workflows.actionCatalog.sendNotification.category',
		label: 'message.bubu.workflows.actionCatalog.sendNotification.label',
		desc: 'message.bubu.workflows.actionCatalog.sendNotification.desc',
	},
};

const localizedTriggers = computed(() =>
	triggers.value.map((trig) => {
		const key = TRIGGER_I18N_KEY_MAP[trig.code];
		return {
			...trig,
			label: key ? t(key) : trig.label,
		};
	})
);

const localizedActionsCatalog = computed(() =>
	actionsCatalog.value.map((act) => {
		const keys = ACTION_I18N_KEY_MAP[act.type];
		if (!keys) return act;
		return {
			...act,
			category: t(keys.category),
			label: t(keys.label),
			desc: t(keys.desc),
		};
	})
);

const triggerLabelMap = computed(() => {
	const m: Record<string, string> = {};
	for (const trig of localizedTriggers.value) m[trig.code] = trig.label;
	return m;
});

const actionMetaMap = computed(() => {
	const m: Record<string, WorkflowActionMeta> = {};
	for (const a of localizedActionsCatalog.value) m[a.type] = a;
	return m;
});

const teams = ref<TeamItem[]>([]);
const members = ref<WorkspaceMemberItem[]>([]);
const channels = ref<NotificationChannelItem[]>([]);
const aiProviders = ref<AiProviderItem[]>([]);
const outboundConnectors = ref<OutboundConnectorItem[]>([]);
const statusPages = ref<StatusPageItem[]>([]);

const loading = ref(false);
const workflows = ref<EventWorkflowItem[]>([]);
const wfTotal = ref(0);
const wfPage = ref(1);
const wfPageSize = ref(20);
const wfSearch = ref('');

const execLoading = ref(false);
const executions = ref<WorkflowExecutionLogItem[]>([]);
const execTotal = ref(0);
const execPage = ref(1);
const execPageSize = ref(20);
const execStatusFilter = ref<string>('');
const execSearch = ref('');
const execDetailVisible = ref(false);
const activeExecution = ref<WorkflowExecutionLogItem | null>(null);
const reviewNote = ref('');
const reviewSubmitting = ref(false);

const needsReviewCount = computed(() => executions.value.filter((e) => e.status === 'needs_review').length);

function execStatusTagType(st: string): 'success' | 'warning' | 'danger' | 'info' {
	if (st === 'succeeded') return 'success';
	if (st === 'partial' || st === 'running' || st === 'pending') return 'warning';
	if (st === 'needs_review' || st === 'failed') return 'danger';
	return 'info';
}

function execStatusLabel(st: string): string {
	switch (st) {
		case 'pending':
			return t('message.bubu.workflows.execStatus.pending');
		case 'running':
			return t('message.bubu.workflows.execStatus.running');
		case 'needs_review':
			return t('message.bubu.workflows.execStatus.needs_review');
		case 'succeeded':
			return t('message.bubu.workflows.execStatus.succeeded');
		case 'partial':
			return t('message.bubu.workflows.execStatus.partial');
		case 'failed':
			return t('message.bubu.workflows.execStatus.failed');
		case 'skipped':
			return t('message.bubu.workflows.execStatus.skipped');
		default:
			return st;
	}
}

function stepStatusTagType(st: string): 'success' | 'warning' | 'danger' | 'info' {
	if (st === 'succeeded' || st === 'simulated') return 'success';
	if (st === 'uncertain') return 'warning';
	if (st === 'failed') return 'danger';
	return 'info';
}

function stepStatusLabel(st: string): string {
	switch (st) {
		case 'succeeded':
			return t('message.bubu.workflows.stepStatus.succeeded');
		case 'simulated':
			return t('message.bubu.workflows.stepStatus.simulated');
		case 'uncertain':
			return t('message.bubu.workflows.stepStatus.uncertain');
		case 'failed':
			return t('message.bubu.workflows.stepStatus.failed');
		case 'skipped':
			return t('message.bubu.workflows.stepStatus.skipped');
		default:
			return st;
	}
}

function phaseLabel(phase: string): string {
	return phase === 'inline' ? t('message.bubu.workflows.phaseInline') : t('message.bubu.workflows.phaseDeferred');
}

const metaPoolErrors = ref<string[]>([]);
const remotePoolLoading = reactive({
	channels: false,
	aiProviders: false,
	connectors: false,
	statusPages: false,
});

function mergeById<T extends { id: number }>(target: { value: T[] }, incoming: T[]) {
	const map = new Map<number, T>();
	for (const item of target.value) map.set(item.id, item);
	for (const item of incoming) map.set(item.id, item);
	target.value = Array.from(map.values());
}

let workspacePoolGen = 0;
let execDetailGen = 0;
let chanSearchGen = 0;
let aiSearchGen = 0;
let connSearchGen = 0;
let spSearchGen = 0;

async function hydrateReferencedStepResources(steps: WorkflowStepItem[]) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const poolGen = workspacePoolGen;
	const needChannels = new Set<number>();
	const needProviders = new Set<number>();
	const needConnectors = new Set<number>();
	const needPages = new Set<number>();
	for (const st of steps) {
		const cfg = st.config || {};
		if (cfg.channel_id && !channels.value.some((c) => c.id === Number(cfg.channel_id))) {
			needChannels.add(Number(cfg.channel_id));
		}
		if (cfg.provider_id && !aiProviders.value.some((p) => p.id === Number(cfg.provider_id))) {
			needProviders.add(Number(cfg.provider_id));
		}
		if (cfg.connector_id && !outboundConnectors.value.some((c) => c.id === Number(cfg.connector_id))) {
			needConnectors.add(Number(cfg.connector_id));
		}
		if (cfg.status_page_id && !statusPages.value.some((p) => p.id === Number(cfg.status_page_id))) {
			needPages.add(Number(cfg.status_page_id));
		}
	}
	const tasks: Promise<void>[] = [];
	for (const id of needChannels) {
		tasks.push(
			notificationApi
				.getChannel(id)
				.then((item) => {
					if (poolGen === workspacePoolGen && reqWsId === workspaceStore.activeWorkspaceId) mergeById(channels, [item]);
				})
				.catch(() => {})
		);
	}
	for (const id of needProviders) {
		tasks.push(
			aiopsApi
				.getProvider(id)
				.then((item) => {
					if (poolGen === workspacePoolGen && reqWsId === workspaceStore.activeWorkspaceId) mergeById(aiProviders, [item]);
				})
				.catch(() => {})
		);
	}
	for (const id of needConnectors) {
		tasks.push(
			openplatformApi
				.getConnector(id)
				.then((item) => {
					if (poolGen === workspacePoolGen && reqWsId === workspaceStore.activeWorkspaceId) mergeById(outboundConnectors, [item]);
				})
				.catch(() => {})
		);
	}
	for (const id of needPages) {
		tasks.push(
			statusPageApi
				.getPage(id)
				.then((item) => {
					if (poolGen === workspacePoolGen && reqWsId === workspaceStore.activeWorkspaceId) mergeById(statusPages, [item]);
				})
				.catch(() => {})
		);
	}
	if (tasks.length > 0) await Promise.allSettled(tasks);
}

async function toggleWorkflowActive(row: EventWorkflowItem, val: boolean) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	const myGen = workspacePoolGen;
	if (!reqWsId) return;
	await workflowsApi.update(row.id, { is_active: val });
	if (myGen === workspacePoolGen && reqWsId === workspaceStore.activeWorkspaceId) {
		row.is_active = val;
	}
	ElMessage.success(val ? t('message.bubu.workflows.ruleEnabled') : t('message.bubu.workflows.ruleDisabled'));
}

async function deleteWorkflow(row: EventWorkflowItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	const myGen = workspacePoolGen;
	if (!reqWsId) return;
	await ElMessageBox.confirm(
		t('message.bubu.workflows.deleteConfirm', { name: row.name }),
		t('message.bubu.domain.feedback.confirmDeleteTitle'),
		{ type: 'warning' }
	);
	if (myGen !== workspacePoolGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
	await workflowsApi.remove(row.id);
	ElMessage.success(t('message.bubu.workflows.ruleDeleted'));
	if (myGen === workspacePoolGen && reqWsId === workspaceStore.activeWorkspaceId) {
		await fetchWorkflows();
	}
}

function getInFlightStepMeta(exec: WorkflowExecutionLogItem | null) {
	const raw = exec?.in_flight_step_json;
	if (!raw || typeof raw !== 'object') {
		return { name: '', type: '', idempotency_key: '' };
	}
	const nested = raw.step && typeof raw.step === 'object' ? raw.step : raw;
	const stepType = String(nested.type || raw.type || '');
	const stepName = String(nested.name || raw.name || stepType || '');
	const stepKey = String(raw.idempotency_key || nested.idempotency_key || '');
	return { name: stepName, type: stepType, idempotency_key: stepKey };
}

async function openExecutionDetail(row: WorkflowExecutionLogItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const poolGen = workspacePoolGen;
	execDetailGen += 1;
	const myGen = execDetailGen;
	reviewNote.value = '';
	const detail = await workflowsApi.getExecution(row.id);
	if (myGen !== execDetailGen || poolGen !== workspacePoolGen || reqWsId !== workspaceStore.activeWorkspaceId) {
		return;
	}
	activeExecution.value = detail;
	execDetailVisible.value = true;
}

async function submitWorkflowReview(action: 'confirm_succeeded' | 'skip_step' | 'retry_step') {
	if (!activeExecution.value || !canConfigure.value) return;
	const tr = (key: string, params?: Record<string, unknown>) => {
		if (typeof t === 'function') return params ? t(key, params) : t(key);
		return params?.id !== undefined ? `${key} #${params.id}` : key;
	};
	const snapWsId = workspaceStore.activeWorkspaceId;
	const snapPoolGen = workspacePoolGen;
	const snapDetailGen = execDetailGen;
	const snapExecId = activeExecution.value.id;
	const snapWfName =
		activeExecution.value.workflow_name ||
		tr('message.bubu.workflows.reviewExecFallbackName', { id: snapExecId });
	const snapStep = getInFlightStepMeta(activeExecution.value);
	const snapStepKey = snapStep.idempotency_key;
	const snapReviewVer =
		typeof activeExecution.value.review_version === 'number' ? activeExecution.value.review_version : undefined;
	const snapNote = reviewNote.value.trim();

	const actionLabel =
		action === 'confirm_succeeded'
			? tr('message.bubu.workflows.reviewActionConfirm')
			: action === 'skip_step'
				? tr('message.bubu.workflows.reviewActionSkip')
				: tr('message.bubu.workflows.reviewActionRetry');
	await ElMessageBox.confirm(
		tr('message.bubu.workflows.reviewConfirmMessage', {
			id: snapExecId,
			name: snapWfName,
			step: snapStep.name || snapStep.type || '-',
			action: actionLabel,
		}),
		tr('message.bubu.workflows.reviewConfirmTitle'),
		{ type: 'warning' }
	);

	const curStepKey = getInFlightStepMeta(activeExecution.value).idempotency_key;
	if (
		snapWsId !== workspaceStore.activeWorkspaceId ||
		snapPoolGen !== workspacePoolGen ||
		snapDetailGen !== execDetailGen ||
		!activeExecution.value ||
		activeExecution.value.id !== snapExecId ||
		curStepKey !== snapStepKey
	) {
		ElMessage.warning(tr('message.bubu.workflows.reviewAbortedToast'));
		return;
	}

	reviewSubmitting.value = true;
	try {
		const res = await workflowsApi.resolveReview(snapExecId, {
			action,
			note: snapNote,
			expected_step_key: snapStepKey,
			expected_review_version: snapReviewVer,
		});
		if (
			snapDetailGen === execDetailGen &&
			snapPoolGen === workspacePoolGen &&
			snapWsId === workspaceStore.activeWorkspaceId
		) {
			activeExecution.value = res;
			reviewNote.value = '';
		}
		if (res.enqueued === false) {
			ElMessage.warning(
				tr('message.bubu.workflows.reviewEnqueueWarn', {
					reason: res.enqueue_error || tr('message.bubu.workflows.reviewEnqueueFallback'),
				})
			);
		} else {
			ElMessage.success(tr('message.bubu.workflows.reviewSubmitSuccess'));
		}
		await fetchExecutions();
	} catch (err: any) {
		const statusCode = err?.response?.status;
		if (statusCode === 409) {
			ElMessage.warning(err?.response?.data?.detail || tr('message.bubu.workflows.reviewConflictRefresh'));
			if (
				snapDetailGen === execDetailGen &&
				snapPoolGen === workspacePoolGen &&
				snapWsId === workspaceStore.activeWorkspaceId
			) {
				const latest = await workflowsApi.getExecution(snapExecId);
				if (snapDetailGen === execDetailGen && snapPoolGen === workspacePoolGen) {
					activeExecution.value = latest;
				}
			}
			await fetchExecutions();
		} else {
			throw err;
		}
	} finally {
		reviewSubmitting.value = false;
	}
}

function resetWorkspacePools() {
	workspacePoolGen += 1;
	execDetailGen += 1;
	chanSearchGen += 1;
	aiSearchGen += 1;
	connSearchGen += 1;
	spSearchGen += 1;
	execDetailVisible.value = false;
	activeExecution.value = null;
	reviewNote.value = '';
	teams.value = [];
	members.value = [];
	channels.value = [];
	aiProviders.value = [];
	outboundConnectors.value = [];
	statusPages.value = [];
	workflows.value = [];
	wfTotal.value = 0;
	executions.value = [];
	execTotal.value = 0;
	metaPoolErrors.value = [];
	remotePoolLoading.channels = false;
	remotePoolLoading.aiProviders = false;
	remotePoolLoading.connectors = false;
	remotePoolLoading.statusPages = false;
}

async function fetchWorkflows() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const myGen = workspacePoolGen;
	loading.value = true;
	try {
		const res = await workflowsApi.list({
			page: wfPage.value,
			page_size: wfPageSize.value,
			search: wfSearch.value.trim() || undefined,
		});
		if (myGen !== workspacePoolGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		workflows.value = res.results || [];
		wfTotal.value = res.count || 0;
	} finally {
		if (myGen === workspacePoolGen) loading.value = false;
	}
}

async function fetchExecutions() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const myGen = workspacePoolGen;
	execLoading.value = true;
	try {
		const res = await workflowsApi.listExecutions({
			page: execPage.value,
			page_size: execPageSize.value,
			status: execStatusFilter.value || undefined,
			search: execSearch.value.trim() || undefined,
		});
		if (myGen !== workspacePoolGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		executions.value = res.results || [];
		execTotal.value = res.count || 0;
	} finally {
		if (myGen === workspacePoolGen) execLoading.value = false;
	}
}

async function searchChannels(query = '') {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	chanSearchGen += 1;
	const myGen = chanSearchGen;
	const poolGen = workspacePoolGen;
	remotePoolLoading.channels = true;
	try {
		const res = await notificationApi.listChannels({ search: query.trim() || undefined, page_size: 50 });
		if (myGen !== chanSearchGen || poolGen !== workspacePoolGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		mergeById(channels, res.results || []);
	} catch {
		if (myGen === chanSearchGen && poolGen === workspacePoolGen) {
			ElMessage.error(t('message.bubu.workflows.searchChannelsFailed'));
		}
	} finally {
		if (myGen === chanSearchGen) remotePoolLoading.channels = false;
	}
}

async function searchAiProviders(query = '') {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	aiSearchGen += 1;
	const myGen = aiSearchGen;
	const poolGen = workspacePoolGen;
	remotePoolLoading.aiProviders = true;
	try {
		const res = await aiopsApi.listProviders({ search: query.trim() || undefined, page_size: 50 });
		if (myGen !== aiSearchGen || poolGen !== workspacePoolGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		mergeById(aiProviders, res.results || []);
	} catch {
		if (myGen === aiSearchGen && poolGen === workspacePoolGen) {
			ElMessage.error(t('message.bubu.workflows.searchAiFailed'));
		}
	} finally {
		if (myGen === aiSearchGen) remotePoolLoading.aiProviders = false;
	}
}

async function searchConnectors(query = '') {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	connSearchGen += 1;
	const myGen = connSearchGen;
	const poolGen = workspacePoolGen;
	remotePoolLoading.connectors = true;
	try {
		const res = await openplatformApi.listConnectors({ search: query.trim() || undefined, page_size: 50 });
		if (myGen !== connSearchGen || poolGen !== workspacePoolGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		mergeById(outboundConnectors, res.results || []);
	} catch {
		if (myGen === connSearchGen && poolGen === workspacePoolGen) {
			ElMessage.error(t('message.bubu.workflows.searchConnectorsFailed'));
		}
	} finally {
		if (myGen === connSearchGen) remotePoolLoading.connectors = false;
	}
}

async function searchStatusPages(query = '') {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	spSearchGen += 1;
	const myGen = spSearchGen;
	const poolGen = workspacePoolGen;
	remotePoolLoading.statusPages = true;
	try {
		const res = await statusPageApi.listPages({ search: query.trim() || undefined, page_size: 50 });
		if (myGen !== spSearchGen || poolGen !== workspacePoolGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		mergeById(statusPages, res.results || []);
	} catch {
		if (myGen === spSearchGen && poolGen === workspacePoolGen) {
			ElMessage.error(t('message.bubu.workflows.searchStatusPagesFailed'));
		}
	} finally {
		if (myGen === spSearchGen) remotePoolLoading.statusPages = false;
	}
}

async function fetchMetaPools() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	const myGen = workspacePoolGen;
	metaPoolErrors.value = [];
	const settled = await Promise.allSettled([
		workflowsApi.catalog(),
		workspaceApi.listTeams(wsId),
		workspaceApi.listMembers(wsId),
		notificationApi.listChannels({ page_size: 50 }),
		aiopsApi.listProviders({ page_size: 50 }),
		openplatformApi.listConnectors({ page_size: 50 }),
		statusPageApi.listPages({ page_size: 50 }),
	]);
	if (myGen !== workspacePoolGen || wsId !== workspaceStore.activeWorkspaceId) return;
	const [rCat, rTeams, rMembers, rCh, rAi, rConn, rSp] = settled;
	const errs: string[] = [];
	if (rCat.status === 'fulfilled') {
		triggers.value = rCat.value.triggers || [];
		actionsCatalog.value = rCat.value.actions || [];
	} else errs.push(t('message.bubu.workflows.poolCatalog'));
	if (rTeams.status === 'fulfilled') teams.value = rTeams.value || [];
	else errs.push(t('message.bubu.workflows.poolTeams'));
	if (rMembers.status === 'fulfilled') members.value = rMembers.value || [];
	else errs.push(t('message.bubu.workflows.poolMembers'));
	if (rCh.status === 'fulfilled') channels.value = rCh.value.results || [];
	else errs.push(t('message.bubu.workflows.poolChannels'));
	if (rAi.status === 'fulfilled') aiProviders.value = rAi.value.results || [];
	else errs.push(t('message.bubu.workflows.poolAiProviders'));
	if (rConn.status === 'fulfilled') outboundConnectors.value = rConn.value.results || [];
	else errs.push(t('message.bubu.workflows.poolConnectors'));
	if (rSp.status === 'fulfilled') statusPages.value = rSp.value.results || [];
	else errs.push(t('message.bubu.workflows.poolStatusPages'));
	metaPoolErrors.value = errs;
}

watch(
	() => workspaceStore.activeWorkspaceId,
	async (wsId) => {
		editorDrawerRef.value?.close();
		dryRunDialogRef.value?.close();
		resetWorkspacePools();
		loading.value = false;
		execLoading.value = false;
		wfPage.value = 1;
		execPage.value = 1;
		if (wsId) {
			await fetchMetaPools();
			await Promise.all([fetchWorkflows(), fetchExecutions()]);
		}
	}
);

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	if (workspaceStore.activeWorkspaceId) {
		await fetchMetaPools();
		await Promise.all([fetchWorkflows(), fetchExecutions()]);
	}
});

onDeactivated(() => {
	editorDrawerRef.value?.close();
	dryRunDialogRef.value?.close();
	execDetailVisible.value = false;
});
</script>

<template>
	<div class="workflow-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.workflows.pageTitle') }}</h2>
				<p class="page-sub">{{ t('message.bubu.workflows.pageSub') }}</p>
			</div>
			<div class="head-ops">
				<el-button v-if="canConfigure" type="primary" @click="editorDrawerRef?.openCreate()">
					{{ t('message.bubu.workflows.newAutomationBtn') }}
				</el-button>
				<el-button @click="activeTab === 'workflows' ? fetchWorkflows() : fetchExecutions()">
					{{ t('message.bubu.domain.actions.refresh') }}
				</el-button>
			</div>
		</header>

		<el-tabs v-model="activeTab" class="main-tabs" @tab-change="(tab: any) => tab === 'executions' && fetchExecutions()">
			<el-tab-pane :label="t('message.bubu.workflows.tabRules')" name="workflows">
				<WorkflowRulesTab
					v-model:page="wfPage"
					v-model:page-size="wfPageSize"
					v-model:search="wfSearch"
					:workflows="workflows"
					:loading="loading"
					:total="wfTotal"
					:can-configure="canConfigure"
					:trigger-label-map="triggerLabelMap"
					@search="
						() => {
							wfPage = 1;
							fetchWorkflows();
						}
					"
					@page-change="fetchWorkflows"
					@toggle-active="toggleWorkflowActive"
					@dry-run="(row) => dryRunDialogRef?.openForWorkflow(row.id)"
					@edit="(row) => editorDrawerRef?.openEdit(row)"
					@delete="deleteWorkflow"
				/>
			</el-tab-pane>

			<el-tab-pane name="executions">
				<template #label>
					<span>{{ t('message.bubu.workflows.tabExecutions') }}</span>
					<el-tag v-if="needsReviewCount > 0" size="small" type="danger" effect="dark" style="margin-left: 6px">
						{{ t('message.bubu.workflows.needsReviewBadge', { count: needsReviewCount }) }}
					</el-tag>
				</template>
				<WorkflowExecutionsTab
					v-model:page="execPage"
					v-model:page-size="execPageSize"
					v-model:search="execSearch"
					v-model:status-filter="execStatusFilter"
					:executions="executions"
					:loading="execLoading"
					:total="execTotal"
					:can-configure="canConfigure"
					:trigger-label-map="triggerLabelMap"
					:exec-status-tag-type="execStatusTagType"
					:exec-status-label="execStatusLabel"
					@search="
						() => {
							execPage = 1;
							fetchExecutions();
						}
					"
					@refresh="fetchExecutions"
					@page-change="fetchExecutions"
					@open-detail="openExecutionDetail"
				/>
			</el-tab-pane>
		</el-tabs>

		<WorkflowEditorDrawer
			ref="editorDrawerRef"
			:localized-triggers="localizedTriggers"
			:localized-actions-catalog="localizedActionsCatalog"
			:trigger-label-map="triggerLabelMap"
			:action-meta-map="actionMetaMap"
			:teams="teams"
			:members="members"
			:channels="channels"
			:ai-providers="aiProviders"
			:outbound-connectors="outboundConnectors"
			:status-pages="statusPages"
			:meta-pool-errors="metaPoolErrors"
			:remote-pool-loading="remotePoolLoading"
			:get-workspace-pool-gen="() => workspacePoolGen"
			:phase-label="phaseLabel"
			:search-channels="searchChannels"
			:search-ai-providers="searchAiProviders"
			:search-connectors="searchConnectors"
			:search-status-pages="searchStatusPages"
			:hydrate-referenced-step-resources="hydrateReferencedStepResources"
			@saved="fetchWorkflows"
			@retry-meta-pools="fetchMetaPools"
			@open-draft-dry-run="(draft) => dryRunDialogRef?.openForDraft(draft)"
		/>

		<WorkflowDryRunDialog
			ref="dryRunDialogRef"
			:exec-status-tag-type="execStatusTagType"
			:exec-status-label="execStatusLabel"
			:step-status-tag-type="stepStatusTagType"
			:step-status-label="stepStatusLabel"
			:phase-label="phaseLabel"
			@completed="() => activeTab === 'executions' && fetchExecutions()"
		/>

		<WorkflowExecutionDetailDrawer
			v-model:visible="execDetailVisible"
			v-model:review-note="reviewNote"
			:active-execution="activeExecution"
			:review-submitting="reviewSubmitting"
			:can-configure="canConfigure"
			:trigger-label-map="triggerLabelMap"
			:exec-status-tag-type="execStatusTagType"
			:exec-status-label="execStatusLabel"
			:step-status-tag-type="stepStatusTagType"
			:step-status-label="stepStatusLabel"
			:get-in-flight-step-meta="getInFlightStepMeta"
			@submit-review="submitWorkflowReview"
		/>
	</div>
</template>

<style scoped lang="scss">
.workflow-page {
	padding: 16px 20px;
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	gap: 12px;
	margin-bottom: 14px;
}
.page-title {
	margin: 0;
	font-size: 18px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.page-sub {
	margin: 4px 0 0;
	font-size: 12.5px;
	color: var(--ah-ink-muted, #64748b);
	max-width: 920px;
}
.head-ops {
	display: flex;
	gap: 8px;
	align-items: center;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
</style>
