<script setup lang="ts">
import { ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ArrowDown } from '@element-plus/icons-vue';
import { alertApi, type AlertActionLogItem, type AlertDecisionTrace, type AlertItem, type TagMetaItem } from '/@/api/bubusentry/alert';
import type { AlertHandleActionCode } from '/@/api/bubusentry/workspace';
import { useWorkspaceStore } from '/@/stores/workspace';
import {
	buildMatchersFromAlert,
	buildSuggestedRuleName,
	getRuleDraftRouteLocation,
	saveRuleDraftPrefill,
	type RuleDraftTarget,
} from '/@/utils/ruleDraftPrefill';
import AiDiagnosisPanel from '/@/components/bubusentry/AiDiagnosisPanel.vue';
import AlertActionLogsTab from './AlertActionLogsTab.vue';
import AlertDecisionTraceTab from './AlertDecisionTraceTab.vue';

const props = defineProps<{
	selectedAlert: AlertItem;
	loading: boolean;
	total: number;
	canHandle: boolean;
	canConfigure: boolean;
	canManageLabels: boolean;
	checkedAlertIds: number[];
	hasCheckedOpenAlerts: boolean;
	hasCheckedClosedAlerts: boolean;
	escalating: boolean;
	selectedLabels: string[];
	detailError: string;
	activeDetailTab: 'logs' | 'trace' | 'raw' | 'ai';
	actionLogs: AlertActionLogItem[];
	rawEvents: any[];
	canEditActionLog: (row: AlertActionLogItem) => boolean;
	getActionTypeLabel: (action?: string | null) => string;
	getInhibitedSourceTooltip: (alert: AlertItem) => string;
	resolveTagMeta: (key: string, val?: string) => TagMetaItem | null;
	resolveTagStyle: (color?: string) => Record<string, string> | undefined;
	isLabelSelected: (key: string, val: string) => boolean;
}>();

const emit = defineEmits<{
	(e: 'update:activeDetailTab', val: 'logs' | 'trace' | 'raw' | 'ai'): void;
	(e: 'jump-incident', id: number): void;
	(e: 'jump-routing'): void;
	(e: 'jump-source-alert', id: number): void;
	(e: 'open-handle', action: AlertHandleActionCode): void;
	(e: 'escalate'): void;
	(e: 'open-attach'): void;
	(e: 'open-quick-silence'): void;
	(e: 'open-add-label'): void;
	(e: 'simulate-alert', alert: AlertItem): void;
	(e: 'toggle-label', labelStr: string): void;
	(e: 'remove-label', key: string): void;
	(e: 'close-to-filtered'): void;
	(e: 'clear-labels'): void;
	(e: 'retry-detail'): void;
	(e: 'edit-log', row: AlertActionLogItem): void;
	(e: 'ai-diagnosed', alertId: number): void;
	(e: 'ai-adopted', alertId: number): void;
}>();

const { t } = useI18n();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const aiPanelRef = ref<InstanceType<typeof AiDiagnosisPanel> | null>(null);
const decisionTrace = ref<AlertDecisionTrace | null>(null);
const traceLoading = ref(false);
const traceError = ref('');
let traceFetchGen = 0;

async function loadDecisionTrace(alertId: number) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	traceFetchGen += 1;
	const myGen = traceFetchGen;
	traceError.value = '';
	traceLoading.value = true;
	try {
		const res = await alertApi.decisionTrace(alertId);
		if (
			myGen !== traceFetchGen ||
			reqWsId !== workspaceStore.activeWorkspaceId ||
			props.selectedAlert?.id !== alertId
		) {
			return;
		}
		decisionTrace.value = res;
	} catch (e: any) {
		if (myGen !== traceFetchGen) return;
		decisionTrace.value = null;
		traceError.value = e?.response?.data?.detail || t('message.bubu.alerts.trace.loadFailed');
	} finally {
		if (myGen === traceFetchGen) traceLoading.value = false;
	}
}

watch(
	() => [props.selectedAlert?.id, props.activeDetailTab] as const,
	([alertId, tab], prev) => {
		const prevAlertId = prev?.[0];
		if (alertId !== prevAlertId) {
			decisionTrace.value = null;
			traceError.value = '';
		}
		if (alertId && tab === 'trace') loadDecisionTrace(alertId);
	},
	{ immediate: true }
);

function handleCreateRuleFromAlert(target: RuleDraftTarget) {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId || !props.selectedAlert) return;
	if (target === 'silence' ? !props.canHandle : !props.canConfigure) return;
	const matchers = buildMatchersFromAlert(props.selectedAlert, props.selectedLabels);
	if (matchers.length === 0) return;
	const prefixKeyMap: Record<RuleDraftTarget, string> = {
		silence: 'message.bubu.workbench.rulePrefill.prefixSilence',
		inhibit: 'message.bubu.workbench.rulePrefill.prefixInhibit',
		drop: 'message.bubu.workbench.rulePrefill.prefixDrop',
		routing: 'message.bubu.workbench.rulePrefill.prefixRouting',
	};
	const subject = props.selectedAlert.title || props.selectedAlert.host || `#${props.selectedAlert.id}`;
	const draft = saveRuleDraftPrefill({
		workspaceId: wsId,
		target,
		matchers,
		suggestedName: buildSuggestedRuleName(t(prefixKeyMap[target]), subject),
		sourceKind: 'alert',
		sourceLabel: subject,
	});
	emit('close-to-filtered');
	router.push(getRuleDraftRouteLocation(draft));
}

function refreshAiPanel() {
	aiPanelRef.value?.refresh();
}

defineExpose({ refreshAiPanel });
</script>

<template>
	<div>
		<div class="detail-header">
			<div class="detail-sub">
				<span>{{ t('message.bubu.alerts.detail.source', { name: selectedAlert.integration_name }) }}</span>
				<span>{{ t('message.bubu.alerts.detail.hostLabel') }}<code class="mono">{{ selectedAlert.host || '-' }}</code></span>
				<span>{{ t('message.bubu.alerts.detail.triggerCount', { count: selectedAlert.trigger_count }) }}</span>
				<span>{{ t('message.bubu.alerts.detail.firstFired', { time: selectedAlert.first_fired_at }) }}</span>
				<span>{{ t('message.bubu.alerts.detail.lastFired', { time: selectedAlert.last_fired_at }) }}</span>
				<el-button
					v-if="selectedAlert.incident && selectedAlert.incident_no"
					link
					type="primary"
					size="small"
					@click="emit('jump-incident', selectedAlert.incident)"
				>
					{{ t('message.bubu.alerts.detail.linkedIncident', { incidentNo: selectedAlert.incident_no }) }}
				</el-button>
				<template v-else>
					<span style="color: #9ca3af">{{ t('message.bubu.alerts.detail.noIncident') }}</span>
					<el-button link type="primary" size="small" @click="emit('jump-routing')">
						{{ t('message.bubu.alerts.detail.configureRouting') }}
					</el-button>
				</template>
				<el-tag v-if="selectedAlert.is_silenced" size="small" type="info">
					{{
						t('message.bubu.alerts.detail.silencedByRule', {
							rule: selectedAlert.silenced_by_rule_name || t('message.bubu.alerts.detail.silenceRuleFallback'),
						})
					}}
				</el-tag>
				<el-tag v-if="selectedAlert.is_inhibited" size="small" type="warning">
					{{
						t('message.bubu.alerts.detail.inhibitedByRule', {
							rule: selectedAlert.inhibited_by_rule_name || t('message.bubu.alerts.detail.inhibitRuleFallback'),
						})
					}}
				</el-tag>
				<el-tooltip
					v-if="selectedAlert.is_inhibited && selectedAlert.inhibited_by_alert"
					:content="getInhibitedSourceTooltip(selectedAlert)"
					placement="top"
				>
					<el-button link type="warning" size="small" @click="emit('jump-source-alert', selectedAlert.inhibited_by_alert)">
						{{ t('message.bubu.alerts.detail.sourceAlertLink', { id: selectedAlert.inhibited_by_alert }) }}
					</el-button>
				</el-tooltip>
			</div>
		</div>

		<!-- Action Toolbar -->
		<div class="action-toolbar">
			<div v-if="canHandle" class="action-group">
				<el-tag v-if="checkedAlertIds.length > 0" size="small" type="primary" effect="dark" class="batch-scope-tag">
					{{ t('message.bubu.alerts.actions.batchScopeTag', { count: checkedAlertIds.length }) }}
				</el-tag>
				<el-button size="small" type="warning" @click="emit('open-handle', 'process')">
					{{ t('message.bubu.alerts.actions.process') }}{{ checkedAlertIds.length > 1 ? ` (${checkedAlertIds.length})` : '' }}
				</el-button>
				<el-button size="small" @click="emit('open-handle', 'observe')">
					{{ t('message.bubu.alerts.actions.observe') }}{{ checkedAlertIds.length > 1 ? ` (${checkedAlertIds.length})` : '' }}
				</el-button>
				<el-button size="small" type="info" plain @click="emit('open-handle', 'ignore')">
					{{ t('message.bubu.alerts.actions.ignore') }}{{ checkedAlertIds.length > 1 ? ` (${checkedAlertIds.length})` : '' }}
				</el-button>
				<el-button
					v-if="checkedAlertIds.length > 0 ? hasCheckedOpenAlerts : selectedAlert.handling_status !== 'closed'"
					size="small"
					type="danger"
					@click="emit('open-handle', 'close')"
				>
					{{ t('message.bubu.alerts.actions.close') }}{{ checkedAlertIds.length > 1 ? ` (${checkedAlertIds.length})` : '' }}
				</el-button>
				<el-button
					v-if="checkedAlertIds.length > 0 ? hasCheckedClosedAlerts : selectedAlert.handling_status === 'closed'"
					size="small"
					type="primary"
					plain
					@click="emit('open-handle', 'reopen')"
				>
					{{ t('message.bubu.alerts.actions.reopen') }}{{ checkedAlertIds.length > 1 ? ` (${checkedAlertIds.length})` : '' }}
				</el-button>
			</div>
			<div v-else class="action-group">
				<el-tag size="small" type="info" effect="plain">
					{{ t('message.bubu.alerts.actions.readonlyMode') }}
				</el-tag>
			</div>
			<div class="action-group">
				<template v-if="canHandle && !selectedAlert.incident">
					<el-button size="small" type="primary" :loading="escalating" @click="emit('escalate')">
						{{ t('message.bubu.alerts.actions.escalateToIncident') }}
					</el-button>
					<el-button size="small" plain @click="emit('open-attach')">
						{{ t('message.bubu.alerts.actions.attachToIncident') }}
					</el-button>
				</template>
				<el-tooltip
					v-if="canHandle"
					:content="t('message.bubu.workbench.rulePrefill.quickSilenceTooltip')"
					placement="top"
				>
					<el-button size="small" type="primary" plain @click="emit('open-quick-silence')">
						{{ t('message.bubu.alerts.actions.quickSilence') }}
					</el-button>
				</el-tooltip>
				<el-dropdown
					v-if="canHandle || canConfigure"
					trigger="click"
					size="small"
					@command="(cmd: RuleDraftTarget) => handleCreateRuleFromAlert(cmd)"
				>
					<el-button size="small" plain>
						{{
							selectedLabels.length > 0
								? t('message.bubu.workbench.rulePrefill.entryBtnWithLabels', { count: selectedLabels.length })
								: t('message.bubu.workbench.rulePrefill.entryBtn')
						}}
						<el-icon class="el-icon--right"><ArrowDown /></el-icon>
					</el-button>
					<template #dropdown>
						<el-dropdown-menu>
							<el-dropdown-item disabled class="rule-prefill-menu-hint">
								{{
									selectedLabels.length > 0
										? t('message.bubu.workbench.rulePrefill.menuHintSelectedLabels', { count: selectedLabels.length })
										: t('message.bubu.workbench.rulePrefill.menuHintAutoLabels')
								}}
							</el-dropdown-item>
							<el-dropdown-item v-if="canHandle" divided command="silence">
								{{ t('message.bubu.workbench.rulePrefill.createSilence') }}
							</el-dropdown-item>
							<el-dropdown-item v-if="canConfigure" :divided="!canHandle" command="inhibit">
								{{ t('message.bubu.workbench.rulePrefill.createInhibit') }}
							</el-dropdown-item>
							<el-dropdown-item v-if="canConfigure" command="drop">
								{{ t('message.bubu.workbench.rulePrefill.createDrop') }}
							</el-dropdown-item>
							<el-dropdown-item v-if="canConfigure" command="routing">
								{{ t('message.bubu.workbench.rulePrefill.createRouting') }}
							</el-dropdown-item>
						</el-dropdown-menu>
					</template>
				</el-dropdown>
				<el-button v-if="canManageLabels" size="small" plain @click="emit('open-add-label')">
					{{ t('message.bubu.alerts.actions.addLabel') }}
				</el-button>
				<el-button size="small" plain @click="emit('simulate-alert', selectedAlert)">
					{{ t('message.bubu.simulator.entryBtn') }}
				</el-button>
				<a v-if="selectedAlert.external_url" :href="selectedAlert.external_url" target="_blank" class="ext-link">
					{{ t('message.bubu.alerts.actions.viewExternalSystem') }}
				</a>
			</div>
		</div>

		<div class="detail-desc" v-if="selectedAlert.description">
			{{ selectedAlert.description }}
		</div>

		<div class="detail-labels">
			<span
				v-for="(val, key) in selectedAlert.labels_json"
				:key="key"
				class="label-chip"
				:class="{
					mono: !resolveTagMeta(String(key), String(val))?.display_name,
					selected: isLabelSelected(String(key), String(val)),
				}"
				:aria-pressed="isLabelSelected(String(key), String(val))"
				:title="`${key}=${val} · ${t('message.bubu.alerts.detail.labelChipFilterHint')}`"
				:style="resolveTagStyle(resolveTagMeta(String(key), String(val))?.color)"
				@click="emit('toggle-label', `${key}:${val}`)"
			>
				<span v-if="isLabelSelected(String(key), String(val))" class="label-chip-check" aria-hidden="true">✓</span>
				<template v-if="resolveTagMeta(String(key), String(val))?.display_name">
					<strong>{{ resolveTagMeta(String(key), String(val))?.display_name }}</strong>
					<span class="chip-raw mono">({{ key }}={{ val }})</span>
				</template>
				<template v-else>
					<strong>{{ key }}</strong>={{ val }}
				</template>
				<button
					v-if="canManageLabels"
					type="button"
					class="label-chip-remove"
					:title="t('message.bubu.alerts.detail.removeLabelTitle')"
					@click.stop="emit('remove-label', String(key))"
				>
					×
				</button>
			</span>
		</div>

		<div v-if="selectedLabels.length > 0" class="drawer-filter-bar">
			<span class="drawer-filter-summary">
				{{
					loading
						? t('message.bubu.alerts.detail.labelFilterLoading', { labelCount: selectedLabels.length })
						: t('message.bubu.alerts.detail.labelFilterSummary', {
								labelCount: selectedLabels.length,
								total,
							})
				}}
			</span>
			<div class="drawer-filter-actions">
				<el-button size="small" type="primary" @click="emit('close-to-filtered')">
					{{ t('message.bubu.alerts.detail.viewFilteredList') }}
				</el-button>
				<el-button size="small" text @click="emit('clear-labels')">
					{{ t('message.bubu.alerts.detail.clearLabelFilters') }}
				</el-button>
			</div>
		</div>

		<el-alert v-if="detailError" type="warning" :closable="false" show-icon style="margin-bottom: 8px">
			<template #title>
				<span>{{ detailError }}</span>
				<el-button link type="primary" size="small" style="margin-left: 8px" @click="emit('retry-detail')">
					{{ t('message.bubu.alerts.detail.retryLoad') }}
				</el-button>
			</template>
		</el-alert>

		<el-tabs
			:model-value="activeDetailTab"
			class="detail-tabs"
			@update:model-value="(v) => emit('update:activeDetailTab', v as any)"
		>
			<el-tab-pane :label="t('message.bubu.alerts.tabs.actionLogs', { count: actionLogs.length })" name="logs">
				<AlertActionLogsTab
					:logs="actionLogs"
					:can-edit-log="canEditActionLog"
					:get-action-type-label="getActionTypeLabel"
					@edit-log="(row) => emit('edit-log', row)"
				/>
			</el-tab-pane>
			<el-tab-pane :label="t('message.bubu.alerts.tabs.decisionTrace')" name="trace">
				<AlertDecisionTraceTab
					:alert-id="selectedAlert?.id"
					:trace="decisionTrace"
					:loading="traceLoading"
					:error="traceError"
					@refresh="loadDecisionTrace"
					@jump-incident="(id) => emit('jump-incident', id)"
				/>
			</el-tab-pane>
			<el-tab-pane :label="t('message.bubu.alerts.tabs.rawEvents', { count: rawEvents.length })" name="raw">
				<div v-for="re in rawEvents" :key="re.id" class="raw-box">
					<div class="raw-head">RawEvent #{{ re.id }} · {{ re.received_at }}</div>
					<pre class="mono">{{ JSON.stringify(re.payload, null, 2) }}</pre>
				</div>
			</el-tab-pane>
			<el-tab-pane :label="t('message.bubu.alerts.tabs.aiDiagnosis')" name="ai">
				<AiDiagnosisPanel
					ref="aiPanelRef"
					target-type="alert"
					:target-id="selectedAlert.id"
					scenario="alert_triage"
					:can-handle="canHandle"
					:can-configure="canConfigure"
					@diagnosed="emit('ai-diagnosed', selectedAlert.id)"
					@adopted="emit('ai-adopted', selectedAlert.id)"
				/>
			</el-tab-pane>
		</el-tabs>
	</div>
</template>

<style scoped lang="scss">
.detail-sub {
	margin-top: 6px;
	display: flex;
	gap: 14px;
	flex-wrap: wrap;
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.action-toolbar {
	display: flex;
	justify-content: space-between;
	align-items: center;
	flex-wrap: wrap;
	gap: 8px;
	padding: 10px 0;
	border-top: 1px solid var(--ah-border, #eef0f4);
	border-bottom: 1px solid var(--ah-border, #eef0f4);
	margin: 10px 0;
}
.action-group {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.batch-scope-tag {
	flex-shrink: 0;
}
.ext-link {
	font-size: 12px;
	color: #2563eb;
	text-decoration: none;
	margin-left: 4px;
}
.detail-desc {
	background: var(--ah-surface-subtle, #f9fafb);
	border: 1px solid var(--ah-border, #eef0f4);
	border-radius: 5px;
	padding: 10px 12px;
	font-size: 13px;
	color: var(--ah-ink-secondary, #374151);
	white-space: pre-wrap;
	line-height: 1.5;
	margin-bottom: 10px;
}
.detail-labels {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
	margin-bottom: 8px;
}
.label-chip {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	font-size: 11px;
	background: var(--ah-surface-subtle, #f3f4f6);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 4px;
	padding: 2px 7px;
	color: var(--ah-ink, #1f2937);
	cursor: pointer;
	transition: border-color 0.15s, background-color 0.15s, box-shadow 0.15s;
	&:hover {
		border-color: #60a5fa;
		background: var(--ah-tint-info-bg, #eff6ff);
	}
	&.selected {
		border-color: var(--el-color-primary, #2563eb);
		background: var(--ah-tint-info-bg, #eff6ff);
		color: var(--ah-tint-info-fg, #1d4ed8);
		box-shadow: 0 0 0 1px var(--el-color-primary, #2563eb);
		font-weight: 600;
	}
}
.label-chip-check {
	font-size: 11px;
	font-weight: 700;
	line-height: 1;
	color: var(--el-color-primary, #2563eb);
}
.chip-raw {
	font-size: 11px;
	opacity: 0.72;
	margin-left: 4px;
}
.label-chip-remove {
	border: none;
	background: transparent;
	color: inherit;
	opacity: 0.55;
	cursor: pointer;
	margin-left: 4px;
	padding: 0 2px;
	font-size: 13px;
	line-height: 1;
	&:hover {
		opacity: 1;
		color: #dc2626;
	}
}
.drawer-filter-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: var(--ah-space-3, 12px);
	flex-wrap: wrap;
	margin-top: var(--ah-space-2, 8px);
	margin-bottom: var(--ah-space-2, 8px);
	padding: var(--ah-space-2, 8px) var(--ah-space-3, 12px);
	border-radius: var(--ah-radius-sm, 6px);
	border: 1px solid var(--ah-tint-info-border, #bfdbfe);
	background: var(--ah-tint-info-bg, #eff6ff);
	color: var(--ah-tint-info-fg, #1d4ed8);
	font-size: 12px;
}
.drawer-filter-summary {
	font-weight: 500;
}
.drawer-filter-actions {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-1, 4px);
}
.raw-box {
	margin-bottom: 10px;
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 5px;
	overflow: hidden;
	.raw-head {
		background: var(--ah-surface-subtle, #f9fafb);
		padding: 6px 10px;
		font-size: 11px;
		color: var(--ah-ink-muted, #6b7280);
		border-bottom: 1px solid var(--ah-border, #e5e7eb);
	}
	pre {
		margin: 0;
		padding: 10px;
		font-size: 11px;
		max-height: 220px;
		overflow: auto;
		background: var(--ah-surface, #ffffff);
	}
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
</style>
