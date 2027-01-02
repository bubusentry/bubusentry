<script setup lang="ts">
import { computed, onDeactivated, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { alertApi, type AlertItem } from '/@/api/bubusentry/alert';
import { integrationApi, type AdapterMetadata, type IntegrationItem } from '/@/api/bubusentry/integration';
import {
	pipelineApi,
	type PipelineSimulateMode,
	type PipelineSimulateResponse,
} from '/@/api/bubusentry/pipeline';
import KeyValueEditor from '/@/components/bubusentry/KeyValueEditor.vue';
import PipelineSimulatorResult from '/@/components/bubusentry/PipelineSimulatorResult.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { pluginName } from '/@/utils/pluginI18n';

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();
const canProbeHttp = computed(() => workspaceStore.activeCapabilities.can_handle);

const visible = ref(false);
const running = ref(false);
const optionsLoading = ref(false);
const mode = ref<PipelineSimulateMode>('normalized_event');
const selectedIntegrationId = ref<number | null>(null);
const payloadText = ref('{}');
const selectedAlertId = ref<number | null>(null);
const reRunEnrichment = ref(true);
const allowHttpEnrichment = ref(false);
const simError = ref('');

const normalizedForm = reactive({
	title: '',
	severity: 'P1',
	status: 'firing',
	host: '',
	labels: {} as Record<string, string>,
});

const integrations = ref<IntegrationItem[]>([]);
const adapters = ref<AdapterMetadata[]>([]);
const recentAlerts = ref<AlertItem[]>([]);
const simResult = ref<PipelineSimulateResponse | null>(null);
const activeEventIndex = ref(0);

let scopeGen = 0;
let openSeq = 0;
let optionsSeq = 0;
let runSeq = 0;

const adapterMap = computed<Record<string, AdapterMetadata>>(() =>
	Object.fromEntries(adapters.value.map((a) => [a.adapter_type, a]))
);

const activeEvent = computed(() => {
	const list = simResult.value?.events || [];
	return list[activeEventIndex.value] || list[0] || null;
});

function resetState() {
	runSeq += 1;
	running.value = false;
	simResult.value = null;
	simError.value = '';
	activeEventIndex.value = 0;
}

watch(
	() => workspaceStore.activeWorkspaceId,
	() => {
		scopeGen += 1;
		openSeq += 1;
		optionsSeq += 1;
		visible.value = false;
		integrations.value = [];
		recentAlerts.value = [];
		selectedIntegrationId.value = null;
		selectedAlertId.value = null;
		payloadText.value = '{}';
		normalizedForm.title = '';
		normalizedForm.severity = 'P1';
		normalizedForm.status = 'firing';
		normalizedForm.host = '';
		normalizedForm.labels = {};
		allowHttpEnrichment.value = false;
		resetState();
	}
);

watch(canProbeHttp, (allowed) => {
	if (!allowed) allowHttpEnrichment.value = false;
});

watch(mode, () => {
	resetState();
});

watch(
	visible,
	(isOpen) => {
		if (!isOpen) {
			openSeq += 1;
			runSeq += 1;
			running.value = false;
		}
	},
	{ flush: 'sync' }
);

onDeactivated(() => {
	visible.value = false;
});

async function ensureOptionsLoaded() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	const myGen = scopeGen;
	const myOptSeq = ++optionsSeq;
	optionsLoading.value = true;
	try {
		const [intRes, adpRes, alRes] = await Promise.all([
			integrationApi.list({ page_size: 100 }),
			adapters.value.length > 0 ? Promise.resolve({ adapters: adapters.value }) : integrationApi.listAdapters(),
			alertApi.list({ page_size: 30 }),
		]);
		if (myGen !== scopeGen || myOptSeq !== optionsSeq || wsId !== workspaceStore.activeWorkspaceId) return;
		integrations.value = intRes.results || [];
		adapters.value = adpRes.adapters || [];
		recentAlerts.value = alRes.results || [];
	} finally {
		if (myGen === scopeGen && myOptSeq === optionsSeq) optionsLoading.value = false;
	}
}

function fillSampleNormalizedEvent() {
	normalizedForm.title = 'api-gateway HTTP 5xx error rate elevated';
	normalizedForm.severity = 'P1';
	normalizedForm.status = 'firing';
	normalizedForm.host = 'api-node-01';
	normalizedForm.labels = {
		service: 'api-gateway',
		env: 'prod',
	};
}

function loadSampleForIntegration(intId?: number | null) {
	const targetId = intId ?? selectedIntegrationId.value;
	const item = integrations.value.find((i) => i.id === targetId);
	if (!item) return;
	const meta = adapterMap.value[item.adapter_type];
	if (meta?.sample_payload) {
		payloadText.value = JSON.stringify(meta.sample_payload, null, 2);
	}
}

async function open(defaultMode: PipelineSimulateMode = 'normalized_event') {
	const myGen = scopeGen;
	const myOpen = ++openSeq;
	mode.value = defaultMode;
	resetState();
	visible.value = true;
	await ensureOptionsLoaded();
	if (myGen !== scopeGen || myOpen !== openSeq || !visible.value) return;
}

async function openForIntegration(item: IntegrationItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	const myGen = scopeGen;
	const myOpen = ++openSeq;
	mode.value = 'integration_payload';
	selectedIntegrationId.value = item.id;
	resetState();
	visible.value = true;
	await ensureOptionsLoaded();
	if (myGen !== scopeGen || myOpen !== openSeq || !visible.value || wsId !== workspaceStore.activeWorkspaceId) {
		return;
	}
	loadSampleForIntegration(item.id);
}

async function openForAlert(alert: AlertItem) {
	const wsId = workspaceStore.activeWorkspaceId;
	const myGen = scopeGen;
	const myOpen = ++openSeq;
	mode.value = 'alert';
	selectedAlertId.value = alert.id;
	resetState();
	visible.value = true;
	await ensureOptionsLoaded();
	if (myGen !== scopeGen || myOpen !== openSeq || !visible.value || wsId !== workspaceStore.activeWorkspaceId) {
		return;
	}
	if (!recentAlerts.value.some((a) => a.id === alert.id)) {
		recentAlerts.value = [alert, ...recentAlerts.value];
	}
	await runSimulation();
}

async function runSimulation() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;

	let reqPayload: Record<string, any> = {
		mode: mode.value,
		allow_http_enrichment: canProbeHttp.value && allowHttpEnrichment.value,
		re_run_enrichment: reRunEnrichment.value,
	};

	if (mode.value === 'integration_payload') {
		if (!selectedIntegrationId.value) {
			ElMessage.warning(t('message.bubu.simulator.selectIntegrationError'));
			return;
		}
		try {
			const parsed = JSON.parse(payloadText.value || '{}');
			if (!parsed || typeof parsed !== 'object') {
				ElMessage.warning(t('message.bubu.simulator.invalidJsonError'));
				return;
			}
			reqPayload = {
				...reqPayload,
				integration_id: selectedIntegrationId.value,
				payload: parsed,
			};
		} catch {
			ElMessage.warning(t('message.bubu.simulator.invalidJsonError'));
			return;
		}
	} else if (mode.value === 'alert') {
		if (!selectedAlertId.value) {
			ElMessage.warning(t('message.bubu.simulator.selectAlertError'));
			return;
		}
		reqPayload = {
			...reqPayload,
			alert_id: selectedAlertId.value,
		};
	} else {
		if (!normalizedForm.title.trim()) {
			ElMessage.warning(t('message.bubu.simulator.enterTitleError'));
			return;
		}
		reqPayload = {
			...reqPayload,
			normalized_event: {
				title: normalizedForm.title.trim(),
				severity: normalizedForm.severity,
				status: normalizedForm.status,
				host: normalizedForm.host.trim(),
				labels: normalizedForm.labels || {},
			},
		};
	}

	const myGen = scopeGen;
	const mySeq = ++runSeq;
	simError.value = '';
	running.value = true;
	try {
		const res = await pipelineApi.simulate(reqPayload as any);
		if (myGen !== scopeGen || mySeq !== runSeq || wsId !== workspaceStore.activeWorkspaceId || !visible.value) {
			return;
		}
		simResult.value = res;
		activeEventIndex.value = 0;
	} catch (e: any) {
		if (myGen !== scopeGen || mySeq !== runSeq || !visible.value) return;
		// bubuClient response interceptor already shows a deduplicated error toast; show inline error without duplicate toast
		simError.value = e?.response?.data?.detail || t('message.bubu.simulator.runFailed');
	} finally {
		if (myGen === scopeGen && mySeq === runSeq) {
			running.value = false;
		}
	}
}

defineExpose({ open, openForIntegration, openForAlert });
</script>

<template>
	<el-drawer
		v-model="visible"
		:title="t('message.bubu.simulator.drawerTitle')"
		size="min(1080px, 94vw)"
		destroy-on-close
	>
		<div class="sim-drawer-body">
			<el-alert
				type="info"
				show-icon
				:closable="false"
				:title="t('message.bubu.simulator.readonlyNotice')"
				class="sim-banner"
			/>

			<div class="sim-layout">
				<!-- Left: Input Form -->
				<div class="sim-input-pane" v-loading="optionsLoading">
					<el-form label-position="top" size="default">
						<el-form-item :label="t('message.bubu.simulator.modeLabel')">
							<el-radio-group v-model="mode" size="small">
								<el-radio-button value="integration_payload">
									{{ t('message.bubu.simulator.modeIntegration') }}
								</el-radio-button>
								<el-radio-button value="alert">
									{{ t('message.bubu.simulator.modeAlert') }}
								</el-radio-button>
								<el-radio-button value="normalized_event">
									{{ t('message.bubu.simulator.modeNormalized') }}
								</el-radio-button>
							</el-radio-group>
						</el-form-item>

						<template v-if="mode === 'integration_payload'">
							<el-form-item :label="t('message.bubu.simulator.integrationLabel')">
								<div class="inline-row">
									<el-select
										v-model="selectedIntegrationId"
										:placeholder="t('message.bubu.simulator.integrationPlaceholder')"
										filterable
										style="flex: 1"
										@change="(val: number) => loadSampleForIntegration(val)"
									>
										<el-option
											v-for="item in integrations"
											:key="item.id"
											:label="`${item.name} (${pluginName('integrations', item.adapter_type, item.adapter_display_name || item.adapter_type)})`"
											:value="item.id"
										/>
									</el-select>
									<el-button :disabled="!selectedIntegrationId" @click="loadSampleForIntegration()">
										{{ t('message.bubu.simulator.loadSampleBtn') }}
									</el-button>
								</div>
							</el-form-item>
							<el-form-item :label="t('message.bubu.simulator.payloadLabel')">
								<el-input
									v-model="payloadText"
									type="textarea"
									:rows="12"
									:placeholder="t('message.bubu.simulator.payloadPlaceholder')"
									class="mono-input"
								/>
							</el-form-item>
						</template>

						<template v-else-if="mode === 'alert'">
							<el-form-item :label="t('message.bubu.simulator.alertIdLabel')">
								<el-select
									v-model="selectedAlertId"
									:placeholder="t('message.bubu.simulator.alertPlaceholder')"
									filterable
									style="width: 100%"
								>
									<el-option
										v-for="al in recentAlerts"
										:key="al.id"
										:label="`[#${al.id}] [${al.severity}] ${al.title}`"
										:value="al.id"
									/>
								</el-select>
							</el-form-item>
							<el-form-item>
								<el-checkbox v-model="reRunEnrichment">
									{{ t('message.bubu.simulator.reRunEnrichmentLabel') }}
								</el-checkbox>
							</el-form-item>
						</template>

						<template v-else>
							<div class="sample-bar">
								<el-button link type="primary" size="small" @click="fillSampleNormalizedEvent">
									{{ t('message.bubu.simulator.fillSampleEventBtn') }}
								</el-button>
							</div>
							<el-form-item :label="t('message.bubu.simulator.titleLabel')">
								<el-input v-model="normalizedForm.title" :placeholder="t('message.bubu.simulator.titlePlaceholder')" />
							</el-form-item>
							<div class="two-col">
								<el-form-item :label="t('message.bubu.simulator.severityLabel')">
									<el-select v-model="normalizedForm.severity" style="width: 100%">
										<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="s" :value="s" />
									</el-select>
								</el-form-item>
								<el-form-item :label="t('message.bubu.simulator.statusLabel')">
									<el-select v-model="normalizedForm.status" style="width: 100%">
										<el-option :label="t('message.bubu.simulator.statusFiring')" value="firing" />
										<el-option :label="t('message.bubu.simulator.statusResolved')" value="resolved" />
									</el-select>
								</el-form-item>
							</div>
							<el-form-item :label="t('message.bubu.simulator.hostLabel')">
								<el-input v-model="normalizedForm.host" :placeholder="t('message.bubu.simulator.hostPlaceholder')" />
							</el-form-item>
							<el-form-item :label="t('message.bubu.simulator.labelsLabel')">
								<KeyValueEditor v-model="normalizedForm.labels" />
							</el-form-item>
						</template>

						<el-form-item>
							<el-checkbox v-model="allowHttpEnrichment" :disabled="!canProbeHttp">
								{{ t('message.bubu.simulator.allowHttpEnrichmentLabel') }}
							</el-checkbox>
							<div class="field-help">
								{{ canProbeHttp ? t('message.bubu.simulator.allowHttpEnrichmentHelp') : t('message.bubu.simulator.allowHttpViewerHint') }}
							</div>
						</el-form-item>

						<div class="sim-actions">
							<el-button type="primary" :loading="running" @click="runSimulation">
								{{ running ? t('message.bubu.simulator.runningBtn') : t('message.bubu.simulator.runBtn') }}
							</el-button>
							<el-button :disabled="running || !simResult" @click="resetState">
								{{ t('message.bubu.simulator.resetBtn') }}
							</el-button>
						</div>
					</el-form>
				</div>

				<!-- Right: Pipeline Trace Result -->
				<div class="sim-output-pane" v-loading="running">
					<el-alert
						v-if="simError"
						type="error"
						show-icon
						:closable="false"
						:title="simError"
						style="margin-bottom: 10px"
					/>
					<template v-if="simResult && activeEvent">
						<div class="output-meta-bar">
							<div class="event-tabs" v-if="simResult.events.length > 1">
								<el-button
									v-for="(ev, idx) in simResult.events"
									:key="ev.index"
									size="small"
									:type="activeEventIndex === idx ? 'primary' : 'default'"
									plain
									@click="activeEventIndex = idx"
								>
									{{ t('message.bubu.simulator.eventTabLabel', { index: idx + 1 }) }}
								</el-button>
							</div>
							<el-tag size="small" type="info" effect="plain">
								{{ t('message.bubu.simulator.durationBadge', { ms: simResult.duration_ms }) }}
							</el-tag>
						</div>
						<el-alert
							v-if="simResult.truncated_count > 0"
							type="warning"
							show-icon
							:closable="false"
							:title="
								t('message.bubu.simulator.truncatedHint', {
									shown: simResult.event_count,
									omitted: simResult.truncated_count,
								})
							"
							style="margin-bottom: 10px"
						/>
						<PipelineSimulatorResult :event="activeEvent" />
					</template>
					<div v-else-if="simResult && simResult.events.length === 0" class="empty-output">
						{{ t('message.bubu.simulator.emptyEventsHint') }}
					</div>
					<div v-else class="empty-output">
						{{ t('message.bubu.simulator.emptyResultHint') }}
					</div>
				</div>
			</div>
		</div>
	</el-drawer>
</template>

<style scoped lang="scss">
.sim-drawer-body {
	display: flex;
	flex-direction: column;
	gap: 14px;
}
.sim-banner {
	margin: 0;
}
.sim-layout {
	display: grid;
	grid-template-columns: minmax(320px, 420px) minmax(0, 1fr);
	gap: 16px;
	align-items: start;
}
.sim-input-pane {
	border: 1px solid var(--ah-border, #e5e7eb);
	background: var(--ah-surface, #ffffff);
	border-radius: 10px;
	padding: 14px;
}
.sim-output-pane {
	min-height: 360px;
}
.inline-row {
	display: flex;
	gap: 8px;
	width: 100%;
}
.sample-bar {
	display: flex;
	justify-content: flex-end;
	margin-bottom: -6px;
}
.two-col {
	display: grid;
	grid-template-columns: repeat(2, minmax(0, 1fr));
	gap: 10px;
}
.mono-input :deep(textarea) {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.field-help {
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 2px;
}
.sim-actions {
	display: flex;
	gap: 8px;
}
.output-meta-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin-bottom: 10px;
	flex-wrap: wrap;
}
.event-tabs {
	display: flex;
	gap: 6px;
	flex-wrap: wrap;
}
.empty-output {
	border: 1px dashed var(--ah-border, #d1d5db);
	border-radius: 10px;
	padding: 48px 20px;
	text-align: center;
	font-size: 13px;
	color: var(--ah-ink-muted, #6b7280);
}
@media (max-width: 960px) {
	.sim-layout {
		grid-template-columns: minmax(0, 1fr);
	}
}
</style>
