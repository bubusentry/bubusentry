<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	aiopsApi,
	type AgentToolSourceItem,
	type AiProviderItem,
	type BuiltinAgentToolMeta,
	type RedactionRuleItem,
	type WorkspaceAiSettings,
} from '/@/api/bubusentry/aiops';
import MatcherEditor from '/@/components/bubusentry/MatcherEditor.vue';

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
	canConfigure: boolean;
	builtinAgentTools: BuiltinAgentToolMeta[];
	defaultRedactionPresets: RedactionRuleItem[];
}>();

const { t } = useI18n();
const router = useRouter();

const titleStylePresets = computed(() => [
	{
		label: t('message.bubu.aiops.config.titlePreset1Label'),
		value: t('message.bubu.aiops.config.titlePreset1Value'),
	},
	{
		label: t('message.bubu.aiops.config.titlePreset2Label'),
		value: t('message.bubu.aiops.config.titlePreset2Value'),
	},
	{
		label: t('message.bubu.aiops.config.titlePreset3Label'),
		value: t('message.bubu.aiops.config.titlePreset3Value'),
	},
]);

function createDefaultAiSettings(): WorkspaceAiSettings {
	return {
		alert_primary_provider: null,
		alert_fallback_provider: null,
		alert_system_prompt: '',
		incident_primary_provider: null,
		incident_fallback_provider: null,
		incident_system_prompt: '',
		postmortem_primary_provider: null,
		postmortem_fallback_provider: null,
		postmortem_system_prompt: '',
		incident_title_style: '',
		auto_apply_suggested_title: false,
		include_raw_events: true,
		max_raw_event_chars: 2000,
		include_related_alerts: true,
		related_alerts_window_minutes: 30,
		related_alerts_limit: 10,
		related_alerts_match_keys: ['host', 'service', 'app'],
		include_correlated_changes: true,
		correlated_changes_limit: 5,
		include_similar_incidents: true,
		similar_incidents_limit: 3,
		include_runbooks: true,
		max_runbook_chars: 3000,
		redaction_rules: [],
		auto_alert_enabled: false,
		auto_alert_matchers: [],
		auto_incident_enabled: false,
		auto_incident_matchers: [],
		auto_cooldown_minutes: 30,
		auto_daily_quota: 100,
		agent_mode_enabled: false,
		agent_max_steps: 5,
		agent_max_duration_seconds: 45,
		agent_token_budget: 12000,
		agent_enabled_builtin_tools: [
			'query_related_alerts',
			'query_recent_changes',
			'query_cmdb_asset',
			'search_runbooks',
			'search_similar_postmortems',
			'get_incident_timeline',
		],
	};
}

const allActiveProviders = ref<AiProviderItem[]>([]);
const externalAgentTools = ref<AgentToolSourceItem[]>([]);
const savingExtToolId = ref<number | null>(null);
const settingsLoading = ref(false);
const settingsSaving = ref(false);
const aiSettings = reactive<WorkspaceAiSettings>(createDefaultAiSettings());

let fetchSeq = 0;
let extResourceSeq = 0;
let saveSessionSeq = 0;

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === props.getWorkspaceId() && reqScopeGen === props.getWorkspaceScopeGen();
}

function resetWorkspaceState() {
	fetchSeq += 1;
	extResourceSeq += 1;
	saveSessionSeq += 1;
	allActiveProviders.value = [];
	externalAgentTools.value = [];
	savingExtToolId.value = null;
	settingsLoading.value = false;
	settingsSaving.value = false;
	Object.assign(aiSettings, createDefaultAiSettings());
}

async function refreshExternalResources() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	extResourceSeq += 1;
	const myExt = extResourceSeq;
	const [provRes, toolRes] = await Promise.allSettled([
		aiopsApi.listProviders({ page: 1, page_size: 100, is_active: true }),
		aiopsApi.listAgentTools({ page: 1, page_size: 100 }),
	]);
	if (!isScopeValid(reqWsId, reqScopeGen) || myExt !== extResourceSeq) return;
	if (provRes.status === 'fulfilled') {
		allActiveProviders.value = provRes.value.results || [];
	}
	if (toolRes.status === 'fulfilled') {
		externalAgentTools.value = toolRes.value.results || [];
	}
}

async function loadWorkspaceData() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	fetchSeq += 1;
	const myFetch = fetchSeq;
	extResourceSeq += 1;
	const myExt = extResourceSeq;
	settingsLoading.value = true;
	try {
		const [provRes, toolRes, settingsRes] = await Promise.allSettled([
			aiopsApi.listProviders({ page: 1, page_size: 100, is_active: true }),
			aiopsApi.listAgentTools({ page: 1, page_size: 100 }),
			aiopsApi.getSettings(),
		]);
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== fetchSeq) return;
		if (myExt === extResourceSeq) {
			if (provRes.status === 'fulfilled') {
				allActiveProviders.value = provRes.value.results || [];
			}
			if (toolRes.status === 'fulfilled') {
				externalAgentTools.value = toolRes.value.results || [];
			}
		}
		if (settingsRes.status === 'fulfilled' && settingsRes.value) {
			Object.assign(aiSettings, settingsRes.value);
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === fetchSeq) {
			settingsLoading.value = false;
		}
	}
}

async function toggleExternalSourceActive(src: AgentToolSourceItem, val: string | number | boolean) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const nextActive = Boolean(val);
	const prev = !nextActive;
	savingExtToolId.value = src.id;
	try {
		await aiopsApi.updateAgentTool(src.id, { is_active: nextActive });
		if (!isScopeValid(reqWsId, reqScopeGen)) return;
		ElMessage.success(
			nextActive
				? t('message.bubu.aiops.config.extSourceEnabled', { name: src.name })
				: t('message.bubu.aiops.config.extSourceDisabled', { name: src.name })
		);
	} catch {
		if (isScopeValid(reqWsId, reqScopeGen)) {
			src.is_active = prev;
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && savingExtToolId.value === src.id) {
			savingExtToolId.value = null;
		}
	}
}

async function updateExternalAllowedTools(src: AgentToolSourceItem, nextNames: (string | number | boolean)[]) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const cleaned = nextNames.map((v) => String(v)).filter(Boolean);
	savingExtToolId.value = src.id;
	try {
		const updated = await aiopsApi.updateAgentTool(src.id, { allowed_tool_names: cleaned });
		if (!isScopeValid(reqWsId, reqScopeGen)) return;
		src.allowed_tool_names = updated.allowed_tool_names || cleaned;
		ElMessage.success(
			t('message.bubu.aiops.config.extWhitelistUpdated', {
				name: src.name,
				count: src.allowed_tool_names.length,
			})
		);
	} catch {
		if (isScopeValid(reqWsId, reqScopeGen)) {
			await refreshExternalResources();
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && savingExtToolId.value === src.id) {
			savingExtToolId.value = null;
		}
	}
}

function addRedactionRule() {
	aiSettings.redaction_rules.push({
		name: '',
		pattern: '',
		replacement: '[REDACTED]',
		is_active: true,
	});
}

function removeRedactionRule(idx: number) {
	aiSettings.redaction_rules.splice(idx, 1);
}

function restoreRedactionPresets() {
	aiSettings.redaction_rules = props.defaultRedactionPresets.map((r) => ({ ...r }));
}

async function saveAiSettings() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	saveSessionSeq += 1;
	const mySave = saveSessionSeq;
	settingsSaving.value = true;
	try {
		const saved = await aiopsApi.updateSettings({
			alert_primary_provider: aiSettings.alert_primary_provider,
			alert_fallback_provider: aiSettings.alert_fallback_provider,
			alert_system_prompt: aiSettings.alert_system_prompt,
			incident_primary_provider: aiSettings.incident_primary_provider,
			incident_fallback_provider: aiSettings.incident_fallback_provider,
			incident_system_prompt: aiSettings.incident_system_prompt,
			postmortem_primary_provider: aiSettings.postmortem_primary_provider,
			postmortem_fallback_provider: aiSettings.postmortem_fallback_provider,
			postmortem_system_prompt: aiSettings.postmortem_system_prompt,
			incident_title_style: aiSettings.incident_title_style,
			auto_apply_suggested_title: aiSettings.auto_apply_suggested_title,
			include_raw_events: aiSettings.include_raw_events,
			max_raw_event_chars: aiSettings.max_raw_event_chars,
			include_related_alerts: aiSettings.include_related_alerts,
			related_alerts_window_minutes: aiSettings.related_alerts_window_minutes,
			related_alerts_limit: aiSettings.related_alerts_limit,
			related_alerts_match_keys: aiSettings.related_alerts_match_keys,
			include_correlated_changes: aiSettings.include_correlated_changes,
			correlated_changes_limit: aiSettings.correlated_changes_limit,
			include_similar_incidents: aiSettings.include_similar_incidents,
			similar_incidents_limit: aiSettings.similar_incidents_limit,
			include_runbooks: aiSettings.include_runbooks,
			max_runbook_chars: aiSettings.max_runbook_chars,
			redaction_rules: aiSettings.redaction_rules,
			auto_alert_enabled: aiSettings.auto_alert_enabled,
			auto_alert_matchers: aiSettings.auto_alert_matchers,
			auto_incident_enabled: aiSettings.auto_incident_enabled,
			auto_incident_matchers: aiSettings.auto_incident_matchers,
			auto_cooldown_minutes: aiSettings.auto_cooldown_minutes,
			auto_daily_quota: aiSettings.auto_daily_quota,
			agent_mode_enabled: aiSettings.agent_mode_enabled,
			agent_max_steps: aiSettings.agent_max_steps,
			agent_max_duration_seconds: aiSettings.agent_max_duration_seconds,
			agent_token_budget: aiSettings.agent_token_budget,
			agent_enabled_builtin_tools: aiSettings.agent_enabled_builtin_tools,
		});
		if (!isScopeValid(reqWsId, reqScopeGen) || mySave !== saveSessionSeq) return;
		Object.assign(aiSettings, saved);
		ElMessage.success(t('message.bubu.aiops.config.saveStrategySuccess'));
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySave === saveSessionSeq) {
			settingsSaving.value = false;
		}
	}
}

defineExpose({ loadWorkspaceData, refreshExternalResources, resetWorkspaceState });
</script>

<template>
	<div v-loading="settingsLoading" class="hub-section">
		<el-form label-position="top" :disabled="!canConfigure">
			<div class="cfg-card">
				<div class="cfg-card-title">{{ t('message.bubu.aiops.config.card1Title') }}</div>
				<div class="field-help" style="margin-bottom: 10px">{{ t('message.bubu.aiops.config.card1Help') }}</div>
				<el-row :gutter="14">
					<el-col :span="8">
						<div class="scenario-box">
							<div class="sc-hd">{{ t('message.bubu.aiops.config.scenarioAlert') }}</div>
							<el-form-item :label="t('message.bubu.aiops.config.primaryProvider')">
								<el-select v-model="aiSettings.alert_primary_provider" clearable :placeholder="t('message.bubu.aiops.config.followWorkspaceDefault')" style="width: 100%">
									<el-option v-for="p in allActiveProviders" :key="p.id" :label="p.name" :value="p.id" />
								</el-select>
							</el-form-item>
							<el-form-item :label="t('message.bubu.aiops.config.fallbackProvider')">
								<el-select v-model="aiSettings.alert_fallback_provider" clearable :placeholder="t('message.bubu.aiops.config.noFallback')" style="width: 100%">
									<el-option v-for="p in allActiveProviders" :key="p.id" :label="p.name" :value="p.id" />
								</el-select>
							</el-form-item>
							<el-form-item :label="t('message.bubu.aiops.config.customSystemPrompt')">
								<el-input v-model="aiSettings.alert_system_prompt" type="textarea" :rows="2" :placeholder="t('message.bubu.aiops.config.customPromptPlaceholder')" />
							</el-form-item>
						</div>
					</el-col>
					<el-col :span="8">
						<div class="scenario-box">
							<div class="sc-hd">{{ t('message.bubu.aiops.config.scenarioIncident') }}</div>
							<el-form-item :label="t('message.bubu.aiops.config.primaryProvider')">
								<el-select v-model="aiSettings.incident_primary_provider" clearable :placeholder="t('message.bubu.aiops.config.followWorkspaceDefault')" style="width: 100%">
									<el-option v-for="p in allActiveProviders" :key="p.id" :label="p.name" :value="p.id" />
								</el-select>
							</el-form-item>
							<el-form-item :label="t('message.bubu.aiops.config.fallbackProvider')">
								<el-select v-model="aiSettings.incident_fallback_provider" clearable :placeholder="t('message.bubu.aiops.config.noFallback')" style="width: 100%">
									<el-option v-for="p in allActiveProviders" :key="p.id" :label="p.name" :value="p.id" />
								</el-select>
							</el-form-item>
							<el-form-item :label="t('message.bubu.aiops.config.customSystemPrompt')">
								<el-input v-model="aiSettings.incident_system_prompt" type="textarea" :rows="2" :placeholder="t('message.bubu.aiops.config.customPromptPlaceholder')" />
							</el-form-item>
						</div>
					</el-col>
					<el-col :span="8">
						<div class="scenario-box">
							<div class="sc-hd">{{ t('message.bubu.aiops.config.scenarioPostmortem') }}</div>
							<el-form-item :label="t('message.bubu.aiops.config.primaryProvider')">
								<el-select v-model="aiSettings.postmortem_primary_provider" clearable :placeholder="t('message.bubu.aiops.config.followWorkspaceDefault')" style="width: 100%">
									<el-option v-for="p in allActiveProviders" :key="p.id" :label="p.name" :value="p.id" />
								</el-select>
							</el-form-item>
							<el-form-item :label="t('message.bubu.aiops.config.fallbackProvider')">
								<el-select v-model="aiSettings.postmortem_fallback_provider" clearable :placeholder="t('message.bubu.aiops.config.noFallback')" style="width: 100%">
									<el-option v-for="p in allActiveProviders" :key="p.id" :label="p.name" :value="p.id" />
								</el-select>
							</el-form-item>
							<el-form-item :label="t('message.bubu.aiops.config.customSystemPrompt')">
								<el-input v-model="aiSettings.postmortem_system_prompt" type="textarea" :rows="2" :placeholder="t('message.bubu.aiops.config.customPromptPlaceholder')" />
							</el-form-item>
						</div>
					</el-col>
				</el-row>
			</div>

			<div class="cfg-card">
				<div class="cfg-head-row">
					<div class="cfg-card-title" style="margin: 0">{{ t('message.bubu.aiops.config.card2Title') }}</div>
					<el-switch
						v-model="aiSettings.auto_apply_suggested_title"
						:active-text="t('message.bubu.aiops.config.autoApplyTitleOn')"
						:inactive-text="t('message.bubu.aiops.config.autoApplyTitleOff')"
					/>
				</div>
				<div class="preset-bar">
					<span class="muted small-txt">{{ t('message.bubu.aiops.config.titlePresetBarLabel') }}</span>
					<el-button
						v-for="preset in titleStylePresets"
						:key="preset.label"
						size="small"
						plain
						@click="aiSettings.incident_title_style = preset.value"
					>
						{{ preset.label }}
					</el-button>
				</div>
				<el-form-item :label="t('message.bubu.aiops.config.titleStyleLabel')" style="margin-bottom: 0">
					<el-input
						v-model="aiSettings.incident_title_style"
						type="textarea"
						:rows="2"
						:placeholder="t('message.bubu.aiops.config.titleStylePlaceholder')"
					/>
					<div class="field-help">{{ t('message.bubu.aiops.config.titleStyleHelp') }}</div>
				</el-form-item>
			</div>

			<div class="cfg-card">
				<div class="cfg-card-title">{{ t('message.bubu.aiops.config.card3Title') }}</div>
				<div class="field-help" style="margin-bottom: 10px">{{ t('message.bubu.aiops.config.card3Help') }}</div>
				<el-row :gutter="16">
					<el-col :span="12">
						<div class="ctx-row">
							<el-checkbox v-model="aiSettings.include_raw_events">{{ t('message.bubu.aiops.config.ctxRawEvents') }}</el-checkbox>
							<div class="ctx-ctrl">
								<span>{{ t('message.bubu.aiops.config.maxChars') }}</span>
								<el-input-number v-model="aiSettings.max_raw_event_chars" size="small" :min="200" :max="10000" :step="200" style="width: 115px" />
							</div>
						</div>
						<div class="ctx-row">
							<el-checkbox v-model="aiSettings.include_related_alerts">{{ t('message.bubu.aiops.config.ctxRelatedAlerts') }}</el-checkbox>
							<div class="ctx-ctrl">
								<span>{{ t('message.bubu.aiops.config.windowMinutes') }}</span>
								<el-input-number v-model="aiSettings.related_alerts_window_minutes" size="small" :min="5" :max="1440" style="width: 90px" />
								<span>{{ t('message.bubu.aiops.config.maxCount') }}</span>
								<el-input-number v-model="aiSettings.related_alerts_limit" size="small" :min="1" :max="30" style="width: 82px" />
							</div>
						</div>
						<el-form-item :label="t('message.bubu.aiops.config.relatedMatchKeysLabel')" style="margin-top: 8px">
							<el-select v-model="aiSettings.related_alerts_match_keys" multiple filterable allow-create size="small" style="width: 100%">
								<el-option v-for="k in ['host', 'service', 'app', 'cluster', 'namespace']" :key="k" :label="k" :value="k" />
							</el-select>
						</el-form-item>
					</el-col>
					<el-col :span="12">
						<div class="ctx-row">
							<el-checkbox v-model="aiSettings.include_correlated_changes">{{ t('message.bubu.aiops.config.ctxCorrelatedChanges') }}</el-checkbox>
							<div class="ctx-ctrl">
								<span>{{ t('message.bubu.aiops.config.maxCount') }}</span>
								<el-input-number v-model="aiSettings.correlated_changes_limit" size="small" :min="1" :max="15" style="width: 95px" />
							</div>
						</div>
						<div class="ctx-row">
							<el-checkbox v-model="aiSettings.include_similar_incidents">{{ t('message.bubu.aiops.config.ctxSimilarIncidents') }}</el-checkbox>
							<div class="ctx-ctrl">
								<span>{{ t('message.bubu.aiops.config.maxCount') }}</span>
								<el-input-number v-model="aiSettings.similar_incidents_limit" size="small" :min="1" :max="10" style="width: 95px" />
							</div>
						</div>
						<div class="ctx-row">
							<el-checkbox v-model="aiSettings.include_runbooks">{{ t('message.bubu.aiops.config.ctxRunbooks') }}</el-checkbox>
							<div class="ctx-ctrl">
								<span>{{ t('message.bubu.aiops.config.maxChars') }}</span>
								<el-input-number v-model="aiSettings.max_runbook_chars" size="small" :min="300" :max="12000" :step="300" style="width: 115px" />
							</div>
						</div>
					</el-col>
				</el-row>
			</div>

			<div class="cfg-card">
				<div class="cfg-head-row">
					<div class="cfg-card-title" style="margin: 0">{{ t('message.bubu.aiops.config.card4Title') }}</div>
					<div v-if="canConfigure" style="display: flex; gap: 6px">
						<el-button size="small" plain @click="restoreRedactionPresets">{{ t('message.bubu.aiops.config.restorePresets') }}</el-button>
						<el-button size="small" type="primary" plain @click="addRedactionRule">{{ t('message.bubu.aiops.config.addRedactionRule') }}</el-button>
					</div>
				</div>
				<div class="field-help" style="margin-bottom: 10px">{{ t('message.bubu.aiops.config.card4Help') }}</div>
				<div v-for="(r, idx) in aiSettings.redaction_rules" :key="idx" class="redaction-row">
					<el-switch v-model="r.is_active" size="small" />
					<el-input v-model="r.name" size="small" :placeholder="t('message.bubu.aiops.config.redactionNamePlaceholder')" style="width: 150px" />
					<el-input v-model="r.pattern" size="small" :placeholder="t('message.bubu.aiops.config.redactionPatternPlaceholder')" style="flex: 1" />
					<el-input v-model="r.replacement" size="small" :placeholder="t('message.bubu.aiops.config.redactionReplacementPlaceholder')" style="width: 150px" />
					<el-button v-if="canConfigure" link type="danger" size="small" @click="removeRedactionRule(idx)">{{ t('message.bubu.domain.actions.remove') }}</el-button>
				</div>
			</div>

			<div class="cfg-card">
				<div class="cfg-card-title">{{ t('message.bubu.aiops.config.card5Title') }}</div>
				<el-alert
					type="info"
					:closable="false"
					show-icon
					style="margin-bottom: 12px"
					:title="t('message.bubu.aiops.config.autoGuardrailAlert')"
				/>
				<el-row :gutter="14">
					<el-col :span="12">
						<div class="auto-box">
							<el-switch
								v-model="aiSettings.auto_alert_enabled"
								:active-text="t('message.bubu.aiops.config.autoAlertOn')"
								:inactive-text="t('message.bubu.aiops.config.autoPolicyOff')"
							/>
							<div v-if="aiSettings.auto_alert_enabled" style="margin-top: 10px">
								<div class="field-help" style="margin-bottom: 6px">{{ t('message.bubu.aiops.config.autoAlertMatcherHelp') }}</div>
								<MatcherEditor v-model="aiSettings.auto_alert_matchers" />
							</div>
						</div>
					</el-col>
					<el-col :span="12">
						<div class="auto-box">
							<el-switch
								v-model="aiSettings.auto_incident_enabled"
								:active-text="t('message.bubu.aiops.config.autoIncidentOn')"
								:inactive-text="t('message.bubu.aiops.config.autoPolicyOff')"
							/>
							<div v-if="aiSettings.auto_incident_enabled" style="margin-top: 10px">
								<div class="field-help" style="margin-bottom: 6px">{{ t('message.bubu.aiops.config.autoIncidentMatcherHelp') }}</div>
								<MatcherEditor v-model="aiSettings.auto_incident_matchers" />
							</div>
						</div>
					</el-col>
				</el-row>
				<el-row :gutter="14" style="margin-top: 12px">
					<el-col :span="8">
						<el-form-item :label="t('message.bubu.aiops.config.autoCooldownLabel')">
							<el-input-number v-model="aiSettings.auto_cooldown_minutes" :min="1" :max="1440" style="width: 100%" />
						</el-form-item>
					</el-col>
					<el-col :span="8">
						<el-form-item :label="t('message.bubu.aiops.config.autoQuotaLabel')">
							<el-input-number v-model="aiSettings.auto_daily_quota" :min="0" :max="10000" style="width: 100%" />
							<div class="field-help">{{ t('message.bubu.aiops.config.autoQuotaHelp') }}</div>
						</el-form-item>
					</el-col>
				</el-row>
			</div>

			<div class="cfg-card">
				<div class="cfg-card-title">{{ t('message.bubu.aiops.config.card6Title') }}</div>
				<div class="field-help" style="margin-bottom: 10px">{{ t('message.bubu.aiops.config.card6Help') }}</div>
				<div style="margin-bottom: 12px">
					<el-switch
						v-model="aiSettings.agent_mode_enabled"
						:active-text="t('message.bubu.aiops.config.agentModeOn')"
						:inactive-text="t('message.bubu.aiops.config.agentModeOff')"
					/>
				</div>
				<template v-if="aiSettings.agent_mode_enabled">
					<el-row :gutter="14">
						<el-col :span="8">
							<el-form-item :label="t('message.bubu.aiops.config.agentMaxStepsLabel')">
								<el-input-number v-model="aiSettings.agent_max_steps" :min="1" :max="12" style="width: 100%" />
							</el-form-item>
						</el-col>
						<el-col :span="8">
							<el-form-item :label="t('message.bubu.aiops.config.agentMaxDurationLabel')">
								<el-input-number v-model="aiSettings.agent_max_duration_seconds" :min="10" :max="180" style="width: 100%" />
							</el-form-item>
						</el-col>
						<el-col :span="8">
							<el-form-item :label="t('message.bubu.aiops.config.agentTokenBudgetLabel')">
								<el-input-number v-model="aiSettings.agent_token_budget" :min="0" :max="200000" :step="2000" style="width: 100%" />
								<div class="field-help">{{ t('message.bubu.aiops.config.agentTokenBudgetHelp') }}</div>
							</el-form-item>
						</el-col>
					</el-row>
					<el-form-item :label="t('message.bubu.aiops.config.builtinToolsLabel')">
						<el-checkbox-group v-model="aiSettings.agent_enabled_builtin_tools">
							<el-checkbox v-for="tool in builtinAgentTools" :key="tool.name" :value="tool.name">
								{{ tool.label }} ({{ tool.name }})
							</el-checkbox>
						</el-checkbox-group>
					</el-form-item>

					<div class="ext-tools-panel">
						<div class="ext-tools-head">
							<span class="ext-tools-label">
								{{ t('message.bubu.aiops.config.extToolsLabel', { count: externalAgentTools.length }) }}
							</span>
							<el-button
								link
								type="primary"
								@click="router.push({ path: '/bubusentry/aiops/providers', query: { tab: 'agentTools' } })"
							>
								{{ t('message.bubu.aiops.config.manageExtToolsBtn') }}
							</el-button>
						</div>

						<div v-if="externalAgentTools.length === 0" class="ext-tools-empty">
							<span>{{ t('message.bubu.aiops.config.extToolsEmpty') }}</span>
							<el-button
								link
								type="primary"
								@click="router.push({ path: '/bubusentry/aiops/providers', query: { tab: 'agentTools' } })"
							>
								{{ t('message.bubu.aiops.config.goMountExtToolsBtn') }}
							</el-button>
						</div>

						<div v-else class="ext-tools-list">
							<div v-for="src in externalAgentTools" :key="src.id" class="ext-tool-card">
								<div class="ext-tool-row">
									<div class="ext-tool-meta">
										<strong>{{ src.name }}</strong>
										<el-tag
											size="small"
											:type="src.source_type === 'mcp_http' ? 'primary' : 'success'"
											effect="plain"
										>
											{{ src.source_type === 'mcp_http' ? t('message.bubu.aiops.config.mcpServerTag') : t('message.bubu.aiops.config.readonlyHttpTag') }}
										</el-tag>
										<span class="mono muted">{{ src.endpoint_url }}</span>
									</div>
									<el-switch
										v-model="src.is_active"
										:disabled="!canConfigure"
										:loading="savingExtToolId === src.id"
										:active-text="t('message.bubu.aiops.config.extToolActiveOn')"
										:inactive-text="t('message.bubu.aiops.config.extToolActiveOff')"
										@change="(val: any) => toggleExternalSourceActive(src, val)"
									/>
								</div>

								<div v-if="src.source_type === 'mcp_http'" class="ext-tool-checks">
									<template v-if="(src.discovered_tools || []).length">
										<el-checkbox-group
											:model-value="src.allowed_tool_names || []"
											:disabled="!canConfigure || !src.is_active || savingExtToolId === src.id"
											@update:model-value="(vals: any) => updateExternalAllowedTools(src, vals)"
										>
											<el-checkbox
												v-for="dt in src.discovered_tools"
												:key="dt.name"
												:value="dt.name"
												class="ext-tool-chk"
											>
												<span>{{ dt.name }}</span>
												<el-tag
													v-if="dt.risk_flag"
													size="small"
													type="danger"
													effect="light"
													style="margin-left: 4px"
												>
													{{ t('message.bubu.aiops.config.highRiskWriteTag') }}
												</el-tag>
											</el-checkbox>
										</el-checkbox-group>
									</template>
									<span v-else class="muted small-txt">
										{{ t('message.bubu.aiops.config.noDiscoveredToolsHint') }}
									</span>
								</div>
								<div v-else class="ext-tool-checks">
									<el-tag size="small" type="success" effect="light">
										{{ src.config?.tool_name || `http_tool_${src.id}` }}
									</el-tag>
									<span class="muted small-txt" style="margin-left: 8px">
										{{ src.config?.tool_description || src.description || t('message.bubu.aiops.config.defaultHttpToolDesc') }}
									</span>
								</div>
							</div>
						</div>
					</div>
				</template>
			</div>

			<div v-if="canConfigure" class="cfg-footer">
				<el-button type="primary" :loading="settingsSaving" @click="saveAiSettings">{{ t('message.bubu.aiops.config.saveStrategyBtn') }}</el-button>
			</div>
		</el-form>
	</div>
</template>

<style scoped>
.hub-section {
	display: flex;
	flex-direction: column;
	gap: 14px;
}
.cfg-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 10px;
	padding: 14px 16px;
	background: var(--ah-surface-subtle, #fafafa);
	margin-bottom: 12px;
}
.cfg-card-title {
	font-size: 14px;
	font-weight: 700;
	color: var(--ah-ink-strong, #111827);
	margin-bottom: 12px;
}
.cfg-head-row {
	display: flex;
	justify-content: space-between;
	align-items: center;
	margin-bottom: 10px;
	gap: 10px;
}
.scenario-box,
.auto-box {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 12px;
}
.sc-hd {
	font-size: 13px;
	font-weight: 700;
	color: var(--ah-tint-info-fg, #1d4ed8);
	margin-bottom: 8px;
}
.ctx-row {
	display: flex;
	justify-content: space-between;
	align-items: center;
	padding: 7px 10px;
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	margin-bottom: 8px;
	gap: 8px;
	flex-wrap: wrap;
}
.ctx-ctrl {
	display: flex;
	align-items: center;
	gap: 6px;
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.redaction-row {
	display: flex;
	align-items: center;
	gap: 8px;
	margin-bottom: 8px;
}
.preset-bar {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.cfg-footer {
	display: flex;
	justify-content: flex-end;
	gap: 10px;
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
.ext-tools-panel {
	margin-top: 8px;
	padding: 12px 14px;
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
}
.ext-tools-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	flex-wrap: wrap;
	margin-bottom: 10px;
}
.ext-tools-label {
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-ink, #334155);
}
.ext-tools-empty {
	display: flex;
	align-items: center;
	gap: 8px;
	font-size: 12.5px;
	color: var(--ah-ink-muted, #64748b);
}
.ext-tools-list {
	display: flex;
	flex-direction: column;
	gap: 10px;
}
.ext-tool-card {
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
}
.ext-tool-row {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	flex-wrap: wrap;
}
.ext-tool-meta {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	font-size: 13px;
	color: var(--ah-ink-strong, #0f172a);
}
.ext-tool-checks {
	margin-top: 8px;
	padding-top: 8px;
	border-top: 1px dashed var(--ah-border, #e2e8f0);
	display: flex;
	align-items: center;
	flex-wrap: wrap;
	gap: 6px;
}
.ext-tool-chk {
	margin-right: 16px;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
