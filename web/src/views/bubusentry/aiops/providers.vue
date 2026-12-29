<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	aiopsApi,
	type AiPluginMeta,
	type AiProviderItem,
	type BuiltinAgentToolMeta,
} from '/@/api/bubusentry/aiops';
import CollapsibleCatalogSection from '/@/components/bubusentry/CollapsibleCatalogSection.vue';
import KeyValueEditor from '/@/components/bubusentry/KeyValueEditor.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import PluginCatalogCard from '/@/components/bubusentry/PluginCatalogCard.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import AgentToolsTab from './AgentToolsTab.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import { pluginDescription, pluginFieldLabel, pluginFieldOptionLabel, pluginFieldPlaceholder, pluginName } from '/@/utils/pluginI18n';

const { t } = useI18n();

const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const activeTab = useRouteTab<'providers' | 'agentTools'>('providers', ['providers', 'agentTools']);

// Catalog & Providers
const plugins = ref<AiPluginMeta[]>([]);
const builtinAgentTools = ref<BuiltinAgentToolMeta[]>([]);
const providers = ref<AiProviderItem[]>([]);
const provLoading = ref(false);
const provTotal = ref(0);
const provPage = ref(1);
const provPageSize = ref(20);
const provFilterPlugin = ref('');
const provSearch = ref('');
const testingId = ref<number | null>(null);

const provDialogVisible = ref(false);
const editingProvId = ref<number | null>(null);
const provSaving = ref(false);
const provForm = reactive({
	name: '',
	description: '',
	plugin_type: 'openai_compatible',
	config: {} as Record<string, any>,
	enable_redaction: true,
	timeout_seconds: 45,
	temperature: 0.2,
	max_tokens: 1800,
	is_default: false,
	is_active: true,
});

const activePluginMeta = computed(
	() => plugins.value.find((p) => p.plugin_type === provForm.plugin_type) ?? plugins.value[0] ?? null
);

const openaiPresets = computed(() => [
	{ name: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', model: 'deepseek-chat', redaction: true },
	{ name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', redaction: true },
	{
		name: t('message.bubu.aiops.providers.presetQwen'),
		base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
		model: 'qwen-plus',
		redaction: true,
	},
	{ name: t('message.bubu.aiops.providers.presetOllama'), base_url: '', model: 'qwen2.5:14b', redaction: false },
]);

const categoryLabel = computed<Record<string, string>>(() => ({
	llm: t('message.bubu.aiops.providers.categoryLlm'),
	agent: t('message.bubu.aiops.providers.categoryAgent'),
	custom: t('message.bubu.aiops.providers.categoryCustom'),
}));

function initPluginDefaults(pluginType: string) {
	const meta = plugins.value.find((p) => p.plugin_type === pluginType);
	const cfg: Record<string, any> = {};
	for (const f of meta?.config_schema || []) {
		if (f.type === 'kv') cfg[f.key] = {};
		else cfg[f.key] = f.default !== undefined ? f.default : '';
	}
	provForm.config = cfg;
}

function applyOpenAiPreset(p: { name: string; base_url: string; model: string; redaction: boolean }) {
	if (!provForm.name) provForm.name = `${p.name} (${p.model})`;
	provForm.config.base_url = p.base_url;
	provForm.config.model = p.model;
	provForm.enable_redaction = p.redaction;
}

async function fetchCatalog() {
	const res = await aiopsApi.catalog();
	plugins.value = res.plugins || [];
	builtinAgentTools.value = res.builtin_agent_tools || [];
}

async function fetchProviders(resetPage = false) {
	if (resetPage) provPage.value = 1;
	provLoading.value = true;
	try {
		const params: Record<string, any> = { page: provPage.value, page_size: provPageSize.value };
		if (provFilterPlugin.value) params.plugin_type = provFilterPlugin.value;
		if (provSearch.value.trim()) params.search = provSearch.value.trim();
		const res = await aiopsApi.listProviders(params);
		providers.value = res.results || [];
		provTotal.value = res.count || 0;
	} finally {
		provLoading.value = false;
	}
}

function openCreateProvider(pluginType?: string) {
	if (!canConfigure.value) return;
	editingProvId.value = null;
	provForm.name = '';
	provForm.description = '';
	provForm.plugin_type = pluginType || plugins.value[0]?.plugin_type || 'openai_compatible';
	initPluginDefaults(provForm.plugin_type);
	provForm.enable_redaction = true;
	provForm.timeout_seconds = 45;
	provForm.temperature = 0.2;
	provForm.max_tokens = 1800;
	provForm.is_default = providers.value.length === 0;
	provForm.is_active = true;
	provDialogVisible.value = true;
}

function openEditProvider(row: AiProviderItem) {
	if (!canConfigure.value) return;
	editingProvId.value = row.id;
	provForm.name = row.name;
	provForm.description = row.description || '';
	provForm.plugin_type = row.plugin_type;
	initPluginDefaults(row.plugin_type);
	provForm.config = { ...provForm.config, ...(row.config || {}) };
	provForm.enable_redaction = row.enable_redaction;
	provForm.timeout_seconds = row.timeout_seconds;
	provForm.temperature = row.temperature;
	provForm.max_tokens = row.max_tokens;
	provForm.is_default = row.is_default;
	provForm.is_active = row.is_active;
	provDialogVisible.value = true;
}

async function submitProvider() {
	if (!provForm.name.trim()) {
		ElMessage.warning(t('message.bubu.aiops.providers.nameRequiredWarning'));
		return;
	}
	provSaving.value = true;
	try {
		const payload: Partial<AiProviderItem> = {
			name: provForm.name.trim(),
			description: provForm.description.trim(),
			plugin_type: provForm.plugin_type,
			config: provForm.config,
			enable_redaction: provForm.enable_redaction,
			timeout_seconds: provForm.timeout_seconds,
			temperature: provForm.temperature,
			max_tokens: provForm.max_tokens,
			is_default: provForm.is_default,
			is_active: provForm.is_active,
		};
		if (editingProvId.value) {
			await aiopsApi.updateProvider(editingProvId.value, payload);
			ElMessage.success(t('message.bubu.aiops.providers.updateSuccess'));
		} else {
			await aiopsApi.createProvider(payload);
			ElMessage.success(t('message.bubu.aiops.providers.createSuccess'));
		}
		provDialogVisible.value = false;
		await fetchProviders();
	} finally {
		provSaving.value = false;
	}
}

async function toggleProviderActive(row: AiProviderItem) {
	await aiopsApi.updateProvider(row.id, { is_active: row.is_active });
	ElMessage.success(
		row.is_active ? t('message.bubu.domain.actions.enabled') : t('message.bubu.domain.actions.disabled')
	);
	await fetchProviders();
}

async function setProviderDefault(row: AiProviderItem) {
	await aiopsApi.updateProvider(row.id, { is_default: true });
	ElMessage.success(t('message.bubu.aiops.providers.setDefaultSuccess', { name: row.name }));
	await fetchProviders();
}

async function handleTestProvider(row: AiProviderItem) {
	testingId.value = row.id;
	try {
		const res = await aiopsApi.testProvider(row.id);
		if (res.ok) {
			ElMessage.success(
				t('message.bubu.aiops.providers.testPassed', {
					model: res.model,
					latency: res.latency_ms,
					reply: res.reply,
				})
			);
		} else {
			ElMessage.error(t('message.bubu.aiops.providers.testFailed', { error: res.error }));
		}
	} catch (err: any) {
		ElMessage.error(err?.response?.data?.error || err?.message || t('message.bubu.aiops.providers.testError'));
	} finally {
		testingId.value = null;
	}
}

async function deleteProvider(row: AiProviderItem) {
	await ElMessageBox.confirm(
		t('message.bubu.aiops.providers.deleteConfirm', { name: row.name }),
		t('message.bubu.domain.feedback.confirmDeleteTitle'),
		{
			type: 'warning',
		}
	);
	await aiopsApi.removeProvider(row.id);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchProviders();
}

function syncTabFromRoute() {
	const tab = String(route.query.tab || '');
	if (tab === 'agentTools' || tab === 'providers') {
		activeTab.value = tab;
	}
}

watch(
	() => route.query.tab,
	() => syncTabFromRoute()
);

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		if (wsId) fetchProviders(true);
	}
);

onMounted(async () => {
	syncTabFromRoute();
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await fetchCatalog();
	if (workspaceStore.activeWorkspaceId) await fetchProviders(true);
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.aiops.providers.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.aiops.providers.pageDesc') }}
				</p>
			</div>
			<div style="display: flex; gap: 8px; flex-wrap: wrap">
				<el-button plain @click="router.push('/bubusentry/hub/overview')">{{ t('message.bubu.aiops.providers.backToHub') }}</el-button>
				<el-button plain @click="router.push('/bubusentry/aiops/config')">{{ t('message.bubu.aiops.common.aiPoliciesNav') }}</el-button>
				<el-button v-if="canConfigure && activeTab === 'providers'" type="primary" @click="openCreateProvider()">
					{{ t('message.bubu.aiops.providers.createBtn') }}
				</el-button>
			</div>
		</header>

		<section class="panel-card">
			<el-tabs v-model="activeTab">
				<el-tab-pane :label="t('message.bubu.aiops.providers.tabProviders', { count: provTotal })" name="providers">
					<div class="hub-section">
						<CollapsibleCatalogSection
							:title="t('message.bubu.aiops.providers.catalogTitle')"
							:subtitle="t('message.bubu.aiops.providers.catalogSub')"
							:plugin-count="plugins.length"
							:configured-count="provTotal"
							storage-key="aiops-providers"
							:framed="false"
						>
							<div class="bubu-plugin-grid">
							<PluginCatalogCard
								v-for="p in plugins"
								:key="p.plugin_type"
								:title="pluginName('aiops', p.plugin_type, p.display_name)"
								:description="pluginDescription('aiops', p.plugin_type, p.description)"
								:plugin-key="p.plugin_type"
								:accent-color="p.accent_color || '#7C3AED'"
								:clickable="canConfigure"
								:action-text="t('message.bubu.aiops.providers.actionConfigure')"
								@select="openCreateProvider(p.plugin_type)"
							>
								<template #icon>
									<svg v-if="p.category === 'agent'" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
										<rect x="3" y="8" width="18" height="12" rx="3" />
										<path d="M12 2v6" />
										<circle cx="9" cy="14" r="1" fill="currentColor" />
										<circle cx="15" cy="14" r="1" fill="currentColor" />
									</svg>
									<svg v-else viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
										<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z" />
										<path d="M5 19l.9 2.1L8 22l-2.1.9L5 25" opacity="0" />
										<circle cx="19" cy="18" r="2" />
									</svg>
								</template>
								<template #tags>
									<el-tag size="small" effect="plain">{{ categoryLabel[p.category] || p.category }}</el-tag>
									<el-tag v-if="p.source !== 'builtin'" size="small" type="success" effect="light">{{ p.source }}</el-tag>
								</template>
							</PluginCatalogCard>
							</div>
						</CollapsibleCatalogSection>

						<div class="inst-head">
							<div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
								<span class="sec-title">{{ t('message.bubu.aiops.providers.configuredTitle') }}</span>
								<TableSearchInput v-model="provSearch" size="small" :placeholder="t('message.bubu.aiops.providers.searchPlaceholder')" width="210px" @search="fetchProviders(true)" />
								<el-select v-model="provFilterPlugin" clearable :placeholder="t('message.bubu.aiops.providers.filterPluginPlaceholder')" size="small" style="width: 170px" @change="fetchProviders(true)">
									<el-option v-for="p in plugins" :key="p.plugin_type" :label="pluginName('aiops', p.plugin_type, p.display_name)" :value="p.plugin_type" />
								</el-select>
							</div>
							<span class="muted small-txt">{{ t('message.bubu.aiops.providers.dblclickTip') }}</span>
						</div>

						<el-table
							v-loading="provLoading"
							:data="providers"
							border
							stripe
							:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
							@row-dblclick="(row: AiProviderItem) => openEditProvider(row)"
						>
							<el-table-column :label="t('message.bubu.aiops.providers.colInstanceName')" min-width="200">
								<template #default="{ row }">
									<div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
										<span class="plugin-dot" :style="{ backgroundColor: row.plugin_accent_color }" />
										<b>{{ row.name }}</b>
										<el-tag v-if="row.is_default" size="small" type="success" effect="dark">{{ t('message.bubu.aiops.providers.defaultBadge') }}</el-tag>
									</div>
									<div v-if="row.description" class="muted small-txt">{{ row.description }}</div>
								</template>
							</el-table-column>
							<el-table-column :label="t('message.bubu.aiops.providers.colPluginModel')" min-width="200">
								<template #default="{ row }">
									<el-tag size="small" effect="plain">{{ pluginName('aiops', row.plugin_type, row.plugin_display_name) }}</el-tag>
									<div v-if="row.config?.model" class="mono small-txt" style="margin-top: 3px">{{ row.config.model }}</div>
									<div v-else-if="row.config?.endpoint_url || row.config?.base_url" class="mono muted small-txt" style="margin-top: 3px">
										{{ row.config.endpoint_url || row.config.base_url }}
									</div>
								</template>
							</el-table-column>
							<el-table-column :label="t('message.bubu.aiops.providers.colRedaction')" width="105" align="center">
								<template #default="{ row }">
									<el-tag size="small" :type="row.enable_redaction ? 'success' : 'info'" effect="light">
										{{ row.enable_redaction ? t('message.bubu.aiops.providers.redactionOn') : t('message.bubu.aiops.providers.redactionOff') }}
									</el-tag>
								</template>
							</el-table-column>
							<el-table-column :label="t('message.bubu.aiops.providers.colRunCount')" width="100" align="center">
								<template #default="{ row }">
									<span class="mono">{{ row.run_count || 0 }}</span>
								</template>
							</el-table-column>
							<el-table-column :label="t('message.bubu.aiops.providers.colEnabled')" width="84" align="center">
								<template #default="{ row }">
									<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleProviderActive(row)" />
								</template>
							</el-table-column>
							<el-table-column v-if="canConfigure" :label="t('message.bubu.aiops.providers.colActions')" width="250" fixed="right">
								<template #default="{ row }">
									<el-button link type="success" :loading="testingId === row.id" @click.stop="handleTestProvider(row)">
										{{ t('message.bubu.aiops.providers.testConnectivity') }}
									</el-button>
									<el-button v-if="!row.is_default" link type="warning" @click.stop="setProviderDefault(row)">
										{{ t('message.bubu.aiops.providers.setDefault') }}
									</el-button>
									<el-button link type="primary" @click.stop="openEditProvider(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
									<el-button link type="danger" @click.stop="deleteProvider(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
								</template>
							</el-table-column>
						</el-table>

						<PaginationBar v-model:page="provPage" v-model:page-size="provPageSize" :total="provTotal" @change="fetchProviders()" />
					</div>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.aiops.providers.tabAgentTools')" name="agentTools">
					<AgentToolsTab :can-configure="canConfigure" :builtin-tools="builtinAgentTools" />
				</el-tab-pane>
			</el-tabs>
		</section>

		<!-- Create / Edit AI Provider Dialog -->
		<el-dialog
			v-model="provDialogVisible"
			:title="editingProvId ? t('message.bubu.aiops.providers.dialogEditTitle') : t('message.bubu.aiops.providers.dialogCreateTitle')"
			width="660px"
			destroy-on-close
		>
			<el-form label-position="top">
				<el-row :gutter="12">
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.aiops.providers.fieldName')" required>
							<el-input v-model="provForm.name" :placeholder="t('message.bubu.aiops.providers.fieldNamePlaceholder')" />
						</el-form-item>
					</el-col>
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.aiops.providers.fieldPluginType')" required>
							<el-select
								v-model="provForm.plugin_type"
								:disabled="Boolean(editingProvId)"
								style="width: 100%"
								@change="initPluginDefaults"
							>
								<el-option v-for="p in plugins" :key="p.plugin_type" :label="pluginName('aiops', p.plugin_type, p.display_name)" :value="p.plugin_type" />
							</el-select>
						</el-form-item>
					</el-col>
				</el-row>

				<div v-if="provForm.plugin_type === 'openai_compatible'" class="preset-block">
					<div class="preset-bar">
						<span class="muted small-txt">{{ t('message.bubu.aiops.providers.presetBarLabel') }}</span>
						<el-button v-for="p in openaiPresets" :key="p.name" size="small" plain @click="applyOpenAiPreset(p)">
							{{ p.name }}
						</el-button>
					</div>
					<div class="field-help" style="margin-top: 0; margin-bottom: 12px">{{ t('message.bubu.aiops.providers.presetBarHelp') }}</div>
				</div>

				<template v-if="activePluginMeta">
					<el-form-item
						v-for="field in activePluginMeta.config_schema"
						:key="field.key"
						:label="pluginFieldLabel('aiops', activePluginMeta.plugin_type, field.key, field.label)"
						:required="Boolean(field.required)"
					>
						<el-select v-if="field.type === 'select'" v-model="provForm.config[field.key]" style="width: 100%">
							<el-option v-for="opt in field.options || []" :key="opt.value" :label="pluginFieldOptionLabel('aiops', activePluginMeta.plugin_type, field.key, opt.value, opt.label)" :value="opt.value" />
						</el-select>
						<KeyValueEditor v-else-if="field.type === 'kv'" v-model="provForm.config[field.key]" />
						<template v-else-if="field.type === 'password'">
							<el-input
								v-model="provForm.config[field.key]"
								type="password"
								show-password
								:placeholder="t('message.bubu.aiops.providers.secretPlaceholder')"
							/>
							<div class="field-help">{{ t('message.bubu.aiops.providers.secretHelp') }}</div>
						</template>
						<el-input v-else v-model="provForm.config[field.key]" :placeholder="pluginFieldPlaceholder('aiops', activePluginMeta.plugin_type, field.key, field.placeholder)" />
					</el-form-item>
				</template>

				<el-row :gutter="12">
					<el-col :span="8">
						<el-form-item :label="t('message.bubu.aiops.providers.fieldTimeout')">
							<el-input-number v-model="provForm.timeout_seconds" :min="5" :max="180" style="width: 100%" />
						</el-form-item>
					</el-col>
					<el-col :span="8">
						<el-form-item :label="t('message.bubu.aiops.providers.fieldTemperature')">
							<el-input-number v-model="provForm.temperature" :min="0" :max="2" :step="0.1" style="width: 100%" />
						</el-form-item>
					</el-col>
					<el-col :span="8">
						<el-form-item :label="t('message.bubu.aiops.providers.fieldMaxTokens')">
							<el-input-number v-model="provForm.max_tokens" :min="64" :max="32768" :step="256" style="width: 100%" />
						</el-form-item>
					</el-col>
				</el-row>

				<el-form-item :label="t('message.bubu.aiops.providers.fieldDescription')">
					<el-input v-model="provForm.description" :placeholder="t('message.bubu.aiops.providers.fieldDescriptionPlaceholder')" />
				</el-form-item>

				<div style="display: flex; gap: 20px; align-items: center; flex-wrap: wrap">
					<el-checkbox v-model="provForm.enable_redaction">{{ t('message.bubu.aiops.providers.checkEnableRedaction') }}</el-checkbox>
					<el-checkbox v-model="provForm.is_default">{{ t('message.bubu.aiops.providers.checkSetDefault') }}</el-checkbox>
					<el-checkbox v-model="provForm.is_active">{{ t('message.bubu.domain.actions.enable') }}</el-checkbox>
				</div>
				<div class="field-help">{{ t('message.bubu.aiops.providers.redactionCheckHelp') }}</div>
			</el-form>
			<template #footer>
				<el-button @click="provDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="provSaving" @click="submitProvider">{{ t('message.bubu.domain.actions.save') }}</el-button>
			</template>
		</el-dialog>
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
	max-width: 820px;
}
.panel-card {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 12px;
	padding: 12px 18px 18px;
}
.hub-section {
	display: flex;
	flex-direction: column;
	gap: 14px;
}
.section-head {
	display: flex;
	align-items: baseline;
	justify-content: space-between;
	gap: 8px;
	flex-wrap: wrap;
}
.section-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.section-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.catalog-grid {
	display: grid;
	grid-template-columns: repeat(auto-fill, minmax(250px, 1fr));
	gap: 12px;
}
.plugin-dot {
	width: 9px;
	height: 9px;
	border-radius: 50%;
	flex-shrink: 0;
}
.inst-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
}
.sec-title {
	font-size: 14.5px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.preset-bar {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
	margin-bottom: 6px;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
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
