<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	workflowsApi,
	type AutomationConflictItem,
	type EventWorkflowItem,
	type WorkflowActionMeta,
	type WorkflowExecutionPlanStep,
	type WorkflowStepItem,
	type WorkflowTriggerCode,
} from '/@/api/bubusentry/workflows';
import type { MatcherItem } from '/@/api/bubusentry/alert';
import type { AiProviderItem } from '/@/api/bubusentry/aiops';
import type { NotificationChannelItem } from '/@/api/bubusentry/oncall';
import type { OutboundConnectorItem } from '/@/api/bubusentry/openplatform';
import type { StatusPageItem } from '/@/api/bubusentry/statuspage';
import type { TeamItem, WorkspaceMemberItem } from '/@/api/bubusentry/workspace';
import MatcherEditor from '/@/components/bubusentry/MatcherEditor.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import WorkflowStepPalette from './WorkflowStepPalette.vue';
import WorkflowStepInspector from './WorkflowStepInspector.vue';

const props = defineProps<{
	localizedTriggers: Array<{ code: WorkflowTriggerCode; label: string }>;
	localizedActionsCatalog: WorkflowActionMeta[];
	triggerLabelMap: Record<string, string>;
	actionMetaMap: Record<string, WorkflowActionMeta>;
	teams: TeamItem[];
	members: WorkspaceMemberItem[];
	channels: NotificationChannelItem[];
	aiProviders: AiProviderItem[];
	outboundConnectors: OutboundConnectorItem[];
	statusPages: StatusPageItem[];
	metaPoolErrors: string[];
	remotePoolLoading: {
		channels: boolean;
		aiProviders: boolean;
		connectors: boolean;
		statusPages: boolean;
	};
	getWorkspacePoolGen: () => number;
	phaseLabel: (phase: string) => string;
	searchChannels: (query?: string) => void;
	searchAiProviders: (query?: string) => void;
	searchConnectors: (query?: string) => void;
	searchStatusPages: (query?: string) => void;
	hydrateReferencedStepResources: (steps: WorkflowStepItem[]) => Promise<void>;
}>();

const emit = defineEmits<{
	(e: 'saved'): void;
	(e: 'retry-meta-pools'): void;
	(
		e: 'open-draft-dry-run',
		draft: {
			name: string;
			trigger_event: WorkflowTriggerCode;
			match_all: boolean;
			matchers: MatcherItem[];
			steps_json: WorkflowStepItem[];
		}
	): void;
}>();

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();

const INLINE_ACTION_TYPES = new Set(['set_severity', 'set_labels']);

const visible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);
const wfForm = reactive({
	name: '',
	description: '',
	trigger_event: 'incident.created' as WorkflowTriggerCode,
	priority: 100,
	match_all: false,
	matchers: [] as MatcherItem[],
	is_active: true,
});
const orderedSteps = ref<WorkflowStepItem[]>([]);
const selectedStepIndex = ref<number>(0);

const conflictWarnings = ref<AutomationConflictItem[]>([]);
const checkingConflicts = ref(false);
let conflictCheckTimer: ReturnType<typeof setTimeout> | null = null;
let conflictCheckGen = 0;

const computedExecutionPlan = computed<WorkflowExecutionPlanStep[]>(() => {
	const plan: WorkflowExecutionPlanStep[] = [];
	let deferredStarted = false;
	orderedSteps.value.forEach((st, idx) => {
		if (!deferredStarted && !INLINE_ACTION_TYPES.has(st.type)) {
			deferredStarted = true;
		}
		const phase: 'inline' | 'deferred' = deferredStarted ? 'deferred' : 'inline';
		plan.push({
			index: idx + 1,
			id: st.id,
			type: st.type,
			name: st.name || props.actionMetaMap[st.type]?.label || st.type,
			phase,
			phase_label: props.phaseLabel(phase),
			continue_on_error: st.continue_on_error !== false,
		});
	});
	return plan;
});

const selectedStep = computed<WorkflowStepItem | null>(() => {
	if (selectedStepIndex.value < 0 || selectedStepIndex.value >= orderedSteps.value.length) return null;
	return orderedSteps.value[selectedStepIndex.value] || null;
});

const selectedActionMeta = computed<WorkflowActionMeta | null>(() => {
	if (!selectedStep.value) return null;
	return props.actionMetaMap[selectedStep.value.type] || null;
});

const compatibleActionsCatalog = computed(() => {
	const trig = wfForm.trigger_event;
	return props.localizedActionsCatalog.filter(
		(act) => !act.triggers || act.triggers.length === 0 || !trig || act.triggers.includes(trig)
	);
});

const incompatibleStepIndices = computed<number[]>(() => {
	const trig = wfForm.trigger_event;
	const bad: number[] = [];
	orderedSteps.value.forEach((st, idx) => {
		const meta = props.actionMetaMap[st.type];
		if (meta?.triggers?.length && trig && !meta.triggers.includes(trig)) {
			bad.push(idx + 1);
		}
	});
	return bad;
});

function defaultConfigForAction(type: string): Record<string, any> {
	switch (type) {
		case 'set_severity':
			return { severity: 'P0' };
		case 'set_labels':
			return { labels: {} };
		case 'assign_owner':
			return { team_id: null, user_id: null, comment: '' };
		case 'launch_warroom':
			return { channel_id: null, chat_name: '' };
		case 'trigger_ai_diagnosis':
			return { provider_id: null };
		case 'dispatch_outbound':
			return { connector_id: null };
		case 'create_status_draft':
			return {
				status_page_id: null,
				use_ai_polish: false,
				title_template: '',
				message_template: '',
				impact: 'major',
			};
		case 'send_notification':
			return { channel_id: null, message: '' };
		default:
			return {};
	}
}

function addOrderedStep(act: WorkflowActionMeta) {
	const step: WorkflowStepItem = {
		id: `step_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
		type: act.type,
		name: act.label,
		config: defaultConfigForAction(act.type),
		continue_on_error: true,
	};
	orderedSteps.value = [...orderedSteps.value, step];
	selectedStepIndex.value = orderedSteps.value.length - 1;
	scheduleConflictCheck();
}

function moveStep(idx: number, delta: -1 | 1) {
	const target = idx + delta;
	if (target < 0 || target >= orderedSteps.value.length) return;
	const list = [...orderedSteps.value];
	const [item] = list.splice(idx, 1);
	list.splice(target, 0, item);
	orderedSteps.value = list;
	selectedStepIndex.value = target;
	scheduleConflictCheck();
}

function removeStep(idx: number) {
	if (idx < 0 || idx >= orderedSteps.value.length) return;
	const list = [...orderedSteps.value];
	list.splice(idx, 1);
	orderedSteps.value = list;
	if (list.length === 0) {
		selectedStepIndex.value = -1;
	} else if (selectedStepIndex.value >= list.length) {
		selectedStepIndex.value = list.length - 1;
	}
	scheduleConflictCheck();
}

function scheduleConflictCheck() {
	if (!visible.value || !workspaceStore.activeWorkspaceId) return;
	if (conflictCheckTimer) clearTimeout(conflictCheckTimer);
	conflictCheckTimer = setTimeout(() => {
		runConflictCheck();
	}, 240);
}

async function runConflictCheck() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !visible.value) return;
	if (orderedSteps.value.length === 0) {
		conflictWarnings.value = [];
		return;
	}
	conflictCheckGen += 1;
	const myGen = conflictCheckGen;
	const poolGen = props.getWorkspacePoolGen();
	checkingConflicts.value = true;
	try {
		const res = await workflowsApi.checkConflicts({
			trigger_event: wfForm.trigger_event,
			steps_json: orderedSteps.value,
		});
		if (
			myGen !== conflictCheckGen ||
			poolGen !== props.getWorkspacePoolGen() ||
			reqWsId !== workspaceStore.activeWorkspaceId
		) {
			return;
		}
		conflictWarnings.value = res.conflicts || [];
	} catch {
		if (myGen === conflictCheckGen) conflictWarnings.value = [];
	} finally {
		if (myGen === conflictCheckGen) checkingConflicts.value = false;
	}
}

watch(
	() => [wfForm.trigger_event, orderedSteps.value],
	() => {
		scheduleConflictCheck();
	},
	{ deep: true }
);

function openCreate() {
	editingId.value = null;
	wfForm.name = '';
	wfForm.description = '';
	wfForm.trigger_event = 'incident.created';
	wfForm.priority = 100;
	wfForm.match_all = false;
	wfForm.matchers = [{ key: 'severity', op: '=', value: 'P0' }];
	wfForm.is_active = true;
	orderedSteps.value = [];
	selectedStepIndex.value = -1;
	conflictWarnings.value = [];
	visible.value = true;
}

async function openEdit(row: EventWorkflowItem) {
	editingId.value = row.id;
	wfForm.name = row.name;
	wfForm.description = row.description || '';
	wfForm.trigger_event = row.trigger_event;
	wfForm.priority = row.priority;
	wfForm.match_all = Boolean(row.match_all);
	wfForm.matchers = JSON.parse(JSON.stringify(row.matchers || []));
	wfForm.is_active = row.is_active;
	orderedSteps.value = JSON.parse(JSON.stringify(row.steps_json || [])).map((st: any, idx: number) => ({
		id: String(st.id || `step_${idx + 1}`),
		type: String(st.type || ''),
		name: String(
			st.name ||
				props.actionMetaMap[st.type]?.label ||
				st.type ||
				t('message.bubu.workflows.stepDefaultName', { index: idx + 1 })
		),
		config: st.config && typeof st.config === 'object' ? st.config : defaultConfigForAction(st.type),
		continue_on_error: st.continue_on_error !== false,
	}));
	selectedStepIndex.value = orderedSteps.value.length > 0 ? 0 : -1;
	conflictWarnings.value = [];
	visible.value = true;
	await props.hydrateReferencedStepResources(orderedSteps.value);
	await runConflictCheck();
}

function close() {
	visible.value = false;
}

function emitDraftDryRun() {
	emit('open-draft-dry-run', {
		name: wfForm.name || t('message.bubu.workflows.draftDryRunName'),
		trigger_event: wfForm.trigger_event,
		match_all: wfForm.match_all,
		matchers: wfForm.match_all ? [] : wfForm.matchers,
		steps_json: orderedSteps.value,
	});
}

async function saveWorkflow() {
	if (!wfForm.name.trim()) {
		ElMessage.warning(t('message.bubu.workflows.nameRequired'));
		return;
	}
	if (!wfForm.match_all && wfForm.matchers.length === 0) {
		ElMessage.warning(t('message.bubu.workflows.matcherRequired'));
		return;
	}
	if (orderedSteps.value.length === 0) {
		ElMessage.warning(t('message.bubu.workflows.stepRequired'));
		return;
	}
	if (incompatibleStepIndices.value.length > 0) {
		ElMessage.warning(
			t('message.bubu.workflows.incompatibleStepsWarn', {
				indices: incompatibleStepIndices.value.join(t('message.bubu.workflows.listSeparator')),
			})
		);
		return;
	}
	saving.value = true;
	try {
		const payload = {
			name: wfForm.name.trim(),
			description: wfForm.description.trim(),
			trigger_event: wfForm.trigger_event,
			priority: wfForm.priority,
			match_all: wfForm.match_all,
			matchers: wfForm.match_all ? [] : wfForm.matchers,
			steps_json: orderedSteps.value,
			nodes_json: [],
			edges_json: [],
			is_active: wfForm.is_active,
		};
		if (editingId.value) {
			await workflowsApi.update(editingId.value, payload);
			ElMessage.success(t('message.bubu.workflows.ruleUpdated'));
		} else {
			await workflowsApi.create(payload);
			ElMessage.success(t('message.bubu.workflows.ruleCreated'));
		}
		visible.value = false;
		emit('saved');
	} finally {
		saving.value = false;
	}
}

defineExpose({ openCreate, openEdit, close });
</script>

<template>
	<el-drawer
		v-model="visible"
		:title="
			editingId
				? t('message.bubu.workflows.editDrawerTitle', { name: wfForm.name })
				: t('message.bubu.workflows.createDrawerTitle')
		"
		size="90%"
		destroy-on-close
	>
		<div class="editor-shell">
			<div class="editor-topbar">
				<div class="editor-meta">
					<el-input
						v-model="wfForm.name"
						:placeholder="t('message.bubu.workflows.ruleNamePlaceholder')"
						style="width: 320px"
					/>
					<el-select v-model="wfForm.trigger_event" style="width: 190px">
						<el-option v-for="trig in localizedTriggers" :key="trig.code" :label="trig.label" :value="trig.code" />
					</el-select>
					<el-input-number v-model="wfForm.priority" :min="1" :max="9999" size="default" style="width: 120px" />
					<el-switch
						v-model="wfForm.is_active"
						:active-text="t('message.bubu.domain.actions.enable')"
						:inactive-text="t('message.bubu.domain.actions.disable')"
					/>
				</div>
				<div class="editor-ops">
					<el-button type="warning" plain @click="emitDraftDryRun">
						▶ {{ t('message.bubu.workflows.draftDryRunBtn') }}
					</el-button>
					<el-button @click="visible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
					<el-button type="primary" :loading="saving" @click="saveWorkflow">
						{{ t('message.bubu.workflows.saveRuleBtn') }}
					</el-button>
				</div>
			</div>

			<div class="cond-panel">
				<div class="cond-grid">
					<div>
						<div class="section-label">{{ t('message.bubu.workflows.sectionDescription') }}</div>
						<el-input v-model="wfForm.description" :placeholder="t('message.bubu.workflows.descriptionPlaceholder')" />
					</div>
					<div>
						<div class="section-label" style="display: flex; align-items: center; justify-content: space-between">
							<span>{{ t('message.bubu.workflows.sectionConditions') }}</span>
							<el-switch
								v-model="wfForm.match_all"
								size="small"
								:active-text="t('message.bubu.workflows.matchAllActive')"
								:inactive-text="t('message.bubu.workflows.matchAllInactive')"
							/>
						</div>
						<el-alert
							v-if="wfForm.match_all"
							type="warning"
							:closable="false"
							show-icon
							:title="t('message.bubu.workflows.matchAllAlert')"
						/>
						<MatcherEditor v-else v-model="wfForm.matchers" />
					</div>
				</div>
			</div>

			<div v-if="conflictWarnings.length > 0" class="conflict-panel">
				<div class="conflict-head">
					<span>{{ t('message.bubu.workflows.conflictHeadTitle', { count: conflictWarnings.length }) }}</span>
					<span class="muted">{{ t('message.bubu.workflows.conflictHeadHint') }}</span>
				</div>
				<el-alert
					v-for="(c, idx) in conflictWarnings"
					:key="`${c.code}-${c.step_index}-${idx}`"
					:type="c.severity === 'warning' ? 'warning' : 'info'"
					:closable="false"
					show-icon
					style="margin-top: 6px"
					:title="t('message.bubu.workflows.conflictAlertTitle', { title: c.title, source: c.source })"
					:description="c.detail"
				/>
			</div>

			<div class="phase-legend">
				<el-tag size="small" type="success" effect="light">{{ t('message.bubu.workflows.phaseInline') }}</el-tag>
				<span>{{ t('message.bubu.workflows.phaseInlineLegend') }}</span>
				<el-tag size="small" type="primary" effect="light">{{ t('message.bubu.workflows.phaseDeferred') }}</el-tag>
				<span>{{ t('message.bubu.workflows.phaseDeferredLegend') }}</span>
			</div>

			<div class="editor-body">
				<WorkflowStepPalette
					:compatible-actions-catalog="compatibleActionsCatalog"
					:meta-pool-errors="metaPoolErrors"
					@add-step="addOrderedStep"
					@retry-meta-pools="emit('retry-meta-pools')"
				/>

				<div class="steps-pane">
					<div class="steps-head">
						<div class="pane-title" style="margin: 0">
							{{
								t('message.bubu.workflows.stepsListTitle', {
									count: orderedSteps.length,
									end: orderedSteps.length || 1,
								})
							}}
						</div>
						<el-tag v-if="incompatibleStepIndices.length > 0" type="danger" size="small">
							{{
								t('message.bubu.workflows.incompatibleBadge', {
									indices: incompatibleStepIndices.join(t('message.bubu.workflows.listSeparator')),
								})
							}}
						</el-tag>
					</div>

					<el-empty
						v-if="orderedSteps.length === 0"
						:description="t('message.bubu.workflows.emptyStepsDesc')"
						:image-size="72"
					/>

					<div v-else class="ordered-list">
						<div
							v-for="(step, idx) in orderedSteps"
							:key="step.id"
							class="step-card"
							:class="{
								active: selectedStepIndex === idx,
								incompatible: incompatibleStepIndices.includes(idx + 1),
							}"
							@click="selectedStepIndex = idx"
						>
							<div class="step-card-left">
								<div class="step-order-badge">#{{ idx + 1 }}</div>
								<div class="step-card-info">
									<div class="step-card-title">
										<b>{{ step.name || actionMetaMap[step.type]?.label || step.type }}</b>
										<el-tag
											size="small"
											:type="computedExecutionPlan[idx]?.phase === 'inline' ? 'success' : 'primary'"
											effect="light"
										>
											{{ computedExecutionPlan[idx]?.phase_label }}
										</el-tag>
										<el-tag
											size="small"
											:type="step.continue_on_error !== false ? 'info' : 'danger'"
											effect="plain"
										>
											{{
												step.continue_on_error !== false
													? t('message.bubu.workflows.continueOnErrorYes')
													: t('message.bubu.workflows.continueOnErrorNo')
											}}
										</el-tag>
									</div>
									<div class="step-card-sub">
										<code>{{ step.type }}</code>
										<span v-if="incompatibleStepIndices.includes(idx + 1)" class="step-incompatible-text">
											{{
												t('message.bubu.workflows.stepIncompatibleHint', {
													trigger: triggerLabelMap[wfForm.trigger_event] || wfForm.trigger_event,
												})
											}}
										</span>
									</div>
								</div>
							</div>
							<div class="step-card-actions" @click.stop>
								<el-button size="small" text :disabled="idx === 0" @click="moveStep(idx, -1)">
									{{ t('message.bubu.workflows.moveUp') }}
								</el-button>
								<el-button
									size="small"
									text
									:disabled="idx === orderedSteps.length - 1"
									@click="moveStep(idx, 1)"
								>
									{{ t('message.bubu.workflows.moveDown') }}
								</el-button>
								<el-button size="small" text type="danger" @click="removeStep(idx)">
									{{ t('message.bubu.domain.actions.delete') }}
								</el-button>
							</div>
						</div>
					</div>
				</div>

				<WorkflowStepInspector
					:selected-step="selectedStep"
					:selected-step-index="selectedStepIndex"
					:selected-action-meta="selectedActionMeta"
					:teams="teams"
					:members="members"
					:channels="channels"
					:ai-providers="aiProviders"
					:outbound-connectors="outboundConnectors"
					:status-pages="statusPages"
					:remote-pool-loading="remotePoolLoading"
					:search-channels="searchChannels"
					:search-ai-providers="searchAiProviders"
					:search-connectors="searchConnectors"
					:search-status-pages="searchStatusPages"
					@remove="removeStep"
				/>
			</div>
		</div>
	</el-drawer>
</template>

<style scoped lang="scss">
.editor-shell {
	display: flex;
	flex-direction: column;
	gap: 12px;
	height: calc(100vh - 108px);
}
.editor-topbar {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
	padding-bottom: 10px;
	border-bottom: 1px solid var(--ah-border, #e2e8f0);
}
.editor-meta,
.editor-ops {
	display: flex;
	gap: 8px;
	align-items: center;
	flex-wrap: wrap;
}
.cond-panel {
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	padding: 12px 14px;
}
.cond-grid {
	display: grid;
	grid-template-columns: 320px 1fr;
	gap: 14px;
	align-items: start;
}
.section-label {
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-ink, #334155);
	margin-bottom: 6px;
}
.conflict-panel {
	background: var(--ah-tint-warn-bg, #fffbeb);
	border: 1px solid var(--ah-tint-warn-border, #fde68a);
	border-radius: 10px;
	padding: 10px 14px;
}
.conflict-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-tint-warn-fg, #92400e);
}
.phase-legend {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	font-size: 12px;
	color: var(--ah-ink-secondary, #475569);
	padding: 6px 10px;
	background: var(--ah-surface-subtle, #f8fafc);
	border-radius: 8px;
}
.editor-body {
	flex: 1;
	min-height: 0;
	display: grid;
	grid-template-columns: 260px 1fr 340px;
	gap: 12px;
}
.steps-pane {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	padding: 12px;
	overflow-y: auto;
}
.pane-title {
	font-size: 13px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	margin-bottom: 10px;
}
.steps-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin-bottom: 10px;
}
.ordered-list {
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.step-card {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	padding: 10px 12px;
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	background: var(--ah-surface-subtle, #fafbfc);
	cursor: pointer;
	transition: all 0.14s ease;
	&:hover {
		border-color: #94a3b8;
		background: var(--ah-surface, #ffffff);
	}
	&.active {
		border-color: #2563eb;
		background: var(--ah-tint-info-bg, #eff6ff);
		box-shadow: 0 0 0 1px rgba(37, 99, 235, 0.25);
	}
	&.incompatible {
		border-color: var(--ah-tint-danger-border, #ef4444);
		background: var(--ah-tint-danger-bg, #fef2f2);
	}
}
.step-card-left {
	display: flex;
	align-items: center;
	gap: 10px;
	min-width: 0;
}
.step-order-badge {
	width: 30px;
	height: 30px;
	border-radius: 50%;
	background: #0f172a;
	color: #ffffff;
	font-size: 12px;
	font-weight: 700;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	flex-shrink: 0;
}
.step-card-info {
	min-width: 0;
}
.step-card-title {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
	font-size: 13.5px;
	color: var(--ah-ink-strong, #0f172a);
}
.step-card-sub {
	font-size: 11.5px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 3px;
}
.step-incompatible-text {
	color: var(--ah-tint-danger-fg, #b91c1c);
	margin-left: 4px;
}
.step-card-actions {
	display: flex;
	align-items: center;
	gap: 2px;
	flex-shrink: 0;
}
.muted {
	color: var(--ah-ink-muted, #64748b);
	font-size: 12px;
}
</style>
