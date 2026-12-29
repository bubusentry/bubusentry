<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	aiopsApi,
	type AgentToolSourceItem,
	type BuiltinAgentToolMeta,
} from '/@/api/bubusentry/aiops';
import CollapsibleCatalogSection from '/@/components/bubusentry/CollapsibleCatalogSection.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import PluginCatalogCard from '/@/components/bubusentry/PluginCatalogCard.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { builtinAgentToolDesc, builtinAgentToolLabel } from '/@/utils/pluginI18n';

const { t } = useI18n();

const props = defineProps<{
	canConfigure: boolean;
	builtinTools: BuiltinAgentToolMeta[];
}>();

const workspaceStore = useWorkspaceStore();
const sources = ref<AgentToolSourceItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const loading = ref(false);
const discoveringId = ref<number | null>(null);

// Create / Edit Dialog
const dialogVisible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);
const form = reactive({
	name: '',
	description: '',
	source_type: 'mcp_http' as 'mcp_http' | 'http_readonly',
	endpoint_url: '',
	authorization: '',
	http_method: 'GET' as 'GET' | 'POST',
	tool_name: '',
	tool_description: '',
	response_jmespath: '',
	timeout_seconds: 15,
	is_active: true,
});

// Whitelist Governance Drawer
const whitelistVisible = ref(false);
const whitelistSource = ref<AgentToolSourceItem | null>(null);
const selectedToolNames = ref<string[]>([]);
const whitelistSaving = ref(false);

// Single-Tool Online Dry-Run Dialog
const dryRunVisible = ref(false);
const dryRunSource = ref<AgentToolSourceItem | null>(null);
const dryRunToolName = ref('');
const dryRunArgsJson = ref('{}');
const dryRunRunning = ref(false);
const dryRunResult = ref<{ ok: boolean; duration_ms: number; result: any; error: string } | null>(null);

const searchQuery = ref('');

async function fetchSources(resetPage = false) {
	if (resetPage) page.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: page.value, page_size: pageSize.value };
		if (searchQuery.value.trim()) params.search = searchQuery.value.trim();
		const res = await aiopsApi.listAgentTools(params);
		sources.value = res.results || [];
		total.value = res.count || 0;
	} finally {
		loading.value = false;
	}
}

function openCreate(presetType?: 'mcp_http' | 'http_readonly') {
	editingId.value = null;
	form.source_type = presetType || 'mcp_http';
	form.name = '';
	form.description = '';
	form.endpoint_url = '';
	form.authorization = '';
	form.http_method = 'GET';
	form.tool_name = '';
	form.tool_description = '';
	form.response_jmespath = '';
	form.timeout_seconds = 15;
	form.is_active = true;
	dialogVisible.value = true;
}

function openEdit(row: AgentToolSourceItem) {
	editingId.value = row.id;
	form.source_type = row.source_type;
	form.name = row.name;
	form.description = row.description || '';
	form.endpoint_url = row.endpoint_url || '';
	form.authorization = row.config?.authorization || '';
	form.http_method = (row.config?.method || 'GET').toUpperCase() === 'POST' ? 'POST' : 'GET';
	form.tool_name = row.config?.tool_name || '';
	form.tool_description = row.config?.tool_description || '';
	form.response_jmespath = row.config?.response_jmespath || '';
	form.timeout_seconds = row.timeout_seconds || 15;
	form.is_active = Boolean(row.is_active);
	dialogVisible.value = true;
}

async function submitForm() {
	if (!form.name.trim() || !form.endpoint_url.trim()) {
		ElMessage.warning(t('message.bubu.aiops.tools.nameUrlRequired'));
		return;
	}
	saving.value = true;
	try {
		const cfg: Record<string, any> = {};
		if (form.authorization !== undefined) cfg.authorization = form.authorization;
		if (form.source_type === 'http_readonly') {
			cfg.method = form.http_method;
			cfg.tool_name = form.tool_name.trim() || 'custom_http_query';
			cfg.tool_description = form.tool_description.trim() || form.description.trim() || form.name.trim();
			cfg.response_jmespath = form.response_jmespath.trim();
		}
		const payload: Partial<AgentToolSourceItem> = {
			name: form.name.trim(),
			description: form.description.trim(),
			source_type: form.source_type,
			endpoint_url: form.endpoint_url.trim(),
			config: cfg,
			timeout_seconds: form.timeout_seconds,
			is_active: form.is_active,
		};
		if (editingId.value) {
			await aiopsApi.updateAgentTool(editingId.value, payload);
			ElMessage.success(t('message.bubu.aiops.tools.updateSuccess'));
		} else {
			await aiopsApi.createAgentTool(payload);
			ElMessage.success(t('message.bubu.aiops.tools.createSuccess'));
		}
		dialogVisible.value = false;
		await fetchSources();
	} finally {
		saving.value = false;
	}
}

async function toggleActive(row: AgentToolSourceItem) {
	await aiopsApi.updateAgentTool(row.id, { is_active: row.is_active });
	ElMessage.success(
		row.is_active ? t('message.bubu.aiops.tools.enabledSuccess') : t('message.bubu.aiops.tools.disabledSuccess')
	);
}

async function deleteSource(row: AgentToolSourceItem) {
	await ElMessageBox.confirm(
		t('message.bubu.aiops.tools.deleteConfirm', { name: row.name }),
		t('message.bubu.domain.feedback.confirmDeleteTitle'),
		{
			type: 'warning',
			confirmButtonText: t('message.bubu.domain.actions.delete'),
			cancelButtonText: t('message.bubu.domain.actions.cancel'),
		}
	);
	await aiopsApi.removeAgentTool(row.id);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchSources();
}

async function discover(row: AgentToolSourceItem) {
	discoveringId.value = row.id;
	try {
		const res = await aiopsApi.discoverAgentTools(row.id);
		ElMessage.success(
			res.detail || t('message.bubu.aiops.tools.discoverSuccess', { count: res.tools?.length || 0 })
		);
		await fetchSources();
		if (res.source) {
			openWhitelist(res.source);
		}
	} finally {
		discoveringId.value = null;
	}
}

function openWhitelist(row: AgentToolSourceItem) {
	whitelistSource.value = row;
	selectedToolNames.value = [...(row.allowed_tool_names || [])];
	whitelistVisible.value = true;
}

async function saveWhitelist() {
	if (!whitelistSource.value) return;
	whitelistSaving.value = true;
	try {
		await aiopsApi.updateAgentTool(whitelistSource.value.id, {
			allowed_tool_names: [...selectedToolNames.value],
		});
		ElMessage.success(
			t('message.bubu.aiops.tools.whitelistSaved', { count: selectedToolNames.value.length })
		);
		whitelistVisible.value = false;
		await fetchSources();
	} finally {
		whitelistSaving.value = false;
	}
}

function openDryRun(row: AgentToolSourceItem, toolName?: string) {
	dryRunSource.value = row;
	dryRunToolName.value =
		toolName ||
		row.allowed_tool_names?.[0] ||
		row.discovered_tools?.[0]?.name ||
		row.config?.tool_name ||
		'';
	dryRunArgsJson.value = row.source_type === 'http_readonly' ? '{\n  "query": "up"\n}' : '{}';
	dryRunResult.value = null;
	dryRunVisible.value = true;
}

async function executeDryRun() {
	if (!dryRunSource.value) return;
	let parsedArgs: Record<string, any> = {};
	try {
		parsedArgs = JSON.parse(dryRunArgsJson.value || '{}');
	} catch {
		ElMessage.error(t('message.bubu.aiops.tools.invalidJsonArgs'));
		return;
	}
	dryRunRunning.value = true;
	dryRunResult.value = null;
	try {
		dryRunResult.value = await aiopsApi.testAgentTool(dryRunSource.value.id, {
			tool_name: dryRunToolName.value.trim(),
			arguments: parsedArgs,
		});
	} catch (err: any) {
		dryRunResult.value = {
			ok: false,
			duration_ms: 0,
			result: null,
			error: err?.response?.data?.error || err?.message || t('message.bubu.aiops.tools.dryRunFailed'),
		};
	} finally {
		dryRunRunning.value = false;
	}
}

watch(
	() => workspaceStore.activeWorkspaceId,
	() => {
		page.value = 1;
		fetchSources();
	}
);

onMounted(() => {
	fetchSources();
});
</script>

<template>
	<div class="agent-tools-tab">
		<div class="builtin-section">
			<div class="sec-head">
				<span class="sec-title">{{ t('message.bubu.aiops.tools.builtinTitle') }}</span>
				<span class="muted">{{ t('message.bubu.aiops.tools.builtinHint') }}</span>
			</div>
			<div class="builtin-grid">
				<div v-for="tool in props.builtinTools" :key="tool.name" class="builtin-card">
					<div class="builtin-top">
						<strong>{{ builtinAgentToolLabel(tool.name, tool.label) }}</strong>
						<code class="mono">{{ tool.name }}</code>
					</div>
					<p class="builtin-desc">{{ builtinAgentToolDesc(tool.name, tool.description) }}</p>
				</div>
			</div>
		</div>

		<CollapsibleCatalogSection
			:title="t('message.bubu.aiops.tools.extTitle')"
			:plugin-count="2"
			:configured-count="total"
			storage-key="aiops-agent-tools"
			:framed="false"
		>
			<div class="bubu-plugin-grid">
			<PluginCatalogCard
				:title="t('message.bubu.aiops.tools.mcpCardTitle')"
				:description="t('message.bubu.aiops.tools.mcpCardDesc')"
				plugin-key="mcp_http"
				accent-color="#7C3AED"
				:clickable="props.canConfigure"
				:action-text="t('message.bubu.aiops.tools.mcpCardAction')"
				@select="openCreate('mcp_http')"
			>
				<template #icon>
					<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
						<circle cx="12" cy="12" r="3" />
						<path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83" />
					</svg>
				</template>
				<template #tags>
					<el-tag size="small" type="primary" effect="plain">JSON-RPC 2.0</el-tag>
				</template>
			</PluginCatalogCard>

			<PluginCatalogCard
				:title="t('message.bubu.aiops.tools.httpCardTitle')"
				:description="t('message.bubu.aiops.tools.httpCardDesc')"
				plugin-key="http_readonly"
				accent-color="#059669"
				:clickable="props.canConfigure"
				:action-text="t('message.bubu.aiops.tools.httpCardAction')"
				@select="openCreate('http_readonly')"
			>
				<template #icon>
					<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
						<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
						<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
					</svg>
				</template>
				<template #tags>
					<el-tag size="small" type="success" effect="plain">{{ t('message.bubu.aiops.tools.httpReadonlyTag') }}</el-tag>
				</template>
			</PluginCatalogCard>
			</div>
		</CollapsibleCatalogSection>

		<div style="display: flex; justify-content: flex-end; margin-bottom: 10px">
			<TableSearchInput v-model="searchQuery" :placeholder="t('message.bubu.aiops.tools.searchPlaceholder')" @search="fetchSources(true)" />
		</div>

		<el-table
			:data="sources"
			v-loading="loading"
			border
			scrollbar-always-on
			style="width: 100%"
			:row-class-name="() => (props.canConfigure ? 'dblclick-row' : '')"
			@row-dblclick="(row: AgentToolSourceItem) => props.canConfigure && openEdit(row)"
		>
			<el-table-column :label="t('message.bubu.aiops.tools.colSourceName')" min-width="180">
				<template #default="{ row }">
					<div>
						<strong>{{ row.name }}</strong>
						<div v-if="row.description" class="muted">{{ row.description }}</div>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.tools.colProtocol')" width="175">
				<template #default="{ row }">
					<el-tag size="small" :type="row.source_type === 'mcp_http' ? 'primary' : 'success'" effect="plain">
						{{ row.source_type === 'mcp_http' ? t('message.bubu.aiops.tools.protocolMcp') : t('message.bubu.aiops.tools.protocolHttp') }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column prop="endpoint_url" :label="t('message.bubu.aiops.tools.colEndpointUrl')" min-width="220" show-overflow-tooltip />
			<el-table-column :label="t('message.bubu.aiops.tools.colWhitelist')" width="190">
				<template #default="{ row }">
					<template v-if="row.source_type === 'mcp_http'">
						<el-button link type="primary" size="small" @click.stop="openWhitelist(row)">
							{{ t('message.bubu.aiops.tools.whitelistProgress', { allowed: (row.allowed_tool_names || []).length, discovered: (row.discovered_tools || []).length }) }}
						</el-button>
					</template>
					<template v-else>
						<el-tag size="small" type="info" effect="plain">
							{{ row.config?.method || 'GET' }} · {{ row.config?.tool_name || `http_tool_${row.id}` }}
						</el-tag>
					</template>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.tools.colEnabled')" width="84" align="center">
				<template #default="{ row }">
					<el-switch
						v-model="row.is_active"
						:disabled="!props.canConfigure"
						@click.stop
						@change="toggleActive(row)"
					/>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.aiops.tools.colActions')" width="245" fixed="right">
				<template #default="{ row }">
					<el-button
						v-if="props.canConfigure"
						link
						type="primary"
						:loading="discoveringId === row.id"
						@click.stop="discover(row)"
					>
						{{ t('message.bubu.aiops.tools.discoverBtn') }}
					</el-button>
					<el-button link type="success" @click.stop="openDryRun(row)">{{ t('message.bubu.aiops.tools.dryRunBtn') }}</el-button>
					<el-button v-if="props.canConfigure" link type="primary" @click.stop="openEdit(row)">
						{{ t('message.bubu.domain.actions.edit') }}
					</el-button>
					<el-button v-if="props.canConfigure" link type="danger" @click.stop="deleteSource(row)">
						{{ t('message.bubu.domain.actions.delete') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>

		<PaginationBar v-model:page="page" v-model:page-size="pageSize" :total="total" @change="fetchSources()" />

		<!-- Create / Edit Dialog -->
		<el-dialog
			v-model="dialogVisible"
			:title="editingId ? t('message.bubu.aiops.tools.dialogEditTitle') : t('message.bubu.aiops.tools.dialogCreateTitle')"
			width="660px"
			destroy-on-close
		>
			<el-form label-width="156px" class="tool-form">
				<el-form-item :label="t('message.bubu.aiops.tools.fieldProtocol')" required>
					<el-radio-group v-model="form.source_type" :disabled="Boolean(editingId)">
						<el-radio value="mcp_http">{{ t('message.bubu.aiops.tools.radioMcp') }}</el-radio>
						<el-radio value="http_readonly">{{ t('message.bubu.aiops.tools.radioHttp') }}</el-radio>
					</el-radio-group>
				</el-form-item>
				<el-form-item :label="t('message.bubu.aiops.tools.fieldName')" required>
					<el-input v-model="form.name" :placeholder="t('message.bubu.aiops.tools.fieldNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.aiops.tools.fieldEndpointUrl')" required>
					<el-input
						v-model="form.endpoint_url"
						:placeholder="
							form.source_type === 'mcp_http'
								? t('message.bubu.aiops.tools.endpointPlaceholderMcp')
								: t('message.bubu.aiops.tools.endpointPlaceholderHttp')
						"
					/>
					<div class="field-help">
						{{
							form.source_type === 'mcp_http'
								? t('message.bubu.aiops.tools.endpointHelpMcp')
								: t('message.bubu.aiops.tools.endpointHelpHttp')
						}}
					</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.aiops.tools.fieldAuthorization')">
					<el-input
						v-model="form.authorization"
						type="password"
						show-password
						:placeholder="t('message.bubu.aiops.tools.authPlaceholder')"
					/>
					<div class="field-help">{{ t('message.bubu.aiops.tools.authHelp') }}</div>
				</el-form-item>

				<template v-if="form.source_type === 'http_readonly'">
					<el-form-item :label="t('message.bubu.aiops.tools.fieldHttpMethod')">
						<el-select v-model="form.http_method" style="width: 150px">
							<el-option label="GET" value="GET" />
							<el-option :label="t('message.bubu.aiops.tools.methodPostQuery')" value="POST" />
						</el-select>
						<div class="field-help">{{ t('message.bubu.aiops.tools.httpMethodHelp') }}</div>
					</el-form-item>
					<el-form-item :label="t('message.bubu.aiops.tools.fieldToolName')">
						<el-input v-model="form.tool_name" :placeholder="t('message.bubu.aiops.tools.toolNamePlaceholder')" />
						<div class="field-help">{{ t('message.bubu.aiops.tools.toolNameHelp') }}</div>
					</el-form-item>
					<el-form-item :label="t('message.bubu.aiops.tools.fieldToolDescription')">
						<el-input v-model="form.tool_description" :placeholder="t('message.bubu.aiops.tools.toolDescPlaceholder')" />
						<div class="field-help">{{ t('message.bubu.aiops.tools.toolDescHelp') }}</div>
					</el-form-item>
					<el-form-item :label="t('message.bubu.aiops.tools.fieldResponseJmespath')">
						<el-input v-model="form.response_jmespath" :placeholder="t('message.bubu.aiops.tools.jmespathPlaceholder')" />
						<div class="field-help">{{ t('message.bubu.aiops.tools.jmespathHelp') }}</div>
					</el-form-item>
				</template>

				<el-form-item :label="t('message.bubu.aiops.tools.fieldTimeout')">
					<el-input-number v-model="form.timeout_seconds" :min="3" :max="60" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.aiops.tools.fieldDescription')">
					<el-input v-model="form.description" :placeholder="t('message.bubu.aiops.tools.fieldDescriptionPlaceholder')" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="dialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="saving" @click="submitForm">{{ t('message.bubu.domain.actions.save') }}</el-button>
			</template>
		</el-dialog>

		<!-- MCP Tool Whitelist Drawer -->
		<el-drawer
			v-model="whitelistVisible"
			:title="t('message.bubu.aiops.tools.whitelistDrawerTitle', { name: whitelistSource?.name || '' })"
			size="min(640px, 95vw)"
		>
			<el-alert
				type="warning"
				:closable="false"
				style="margin-bottom: 12px"
				:title="t('message.bubu.aiops.tools.whitelistAlert')"
			/>
			<div v-if="!(whitelistSource?.discovered_tools || []).length" class="empty-tip">
				{{ t('message.bubu.aiops.tools.whitelistEmpty') }}
			</div>
			<el-checkbox-group v-else v-model="selectedToolNames" class="tool-check-list">
				<div v-for="tool in whitelistSource?.discovered_tools || []" :key="tool.name" class="tool-check-row">
					<el-checkbox :value="tool.name">
						<span class="mono"><b>{{ tool.name }}</b></span>
						<el-tag v-if="tool.risk_flag" size="small" type="danger" style="margin-left: 6px">{{ t('message.bubu.aiops.tools.riskHighWrite') }}</el-tag>
						<el-tag v-else size="small" type="success" effect="plain" style="margin-left: 6px">{{ t('message.bubu.aiops.tools.riskReadonlySuggested') }}</el-tag>
					</el-checkbox>
					<div class="tool-check-desc">{{ tool.description || t('message.bubu.aiops.tools.noDescription') }}</div>
				</div>
			</el-checkbox-group>
			<template #footer>
				<el-button @click="whitelistVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button
					v-if="props.canConfigure"
					type="primary"
					:loading="whitelistSaving"
					@click="saveWhitelist"
				>
					{{ t('message.bubu.aiops.tools.saveWhitelistBtn', { count: selectedToolNames.length }) }}
				</el-button>
			</template>
		</el-drawer>

		<!-- Single-Tool Dry-Run Dialog -->
		<el-dialog v-model="dryRunVisible" :title="t('message.bubu.aiops.tools.dryRunDialogTitle', { name: dryRunSource?.name || '' })" width="640px">
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.aiops.tools.fieldDryRunToolName')">
					<el-select
						v-if="dryRunSource?.source_type === 'mcp_http' && (dryRunSource?.discovered_tools || []).length"
						v-model="dryRunToolName"
						filterable
						allow-create
						style="width: 100%"
					>
						<el-option
							v-for="tool in dryRunSource.discovered_tools"
							:key="tool.name"
							:label="tool.name"
							:value="tool.name"
						/>
					</el-select>
					<el-input v-else v-model="dryRunToolName" :placeholder="t('message.bubu.aiops.tools.dryRunToolNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.aiops.tools.fieldDryRunArgs')">
					<el-input v-model="dryRunArgsJson" type="textarea" :rows="4" class="mono" />
				</el-form-item>
			</el-form>
			<div style="margin-bottom: 12px">
				<el-button type="primary" :loading="dryRunRunning" @click="executeDryRun">{{ t('message.bubu.aiops.tools.runDryRunBtn') }}</el-button>
			</div>
			<div v-if="dryRunResult" class="dryrun-out">
				<div class="dryrun-head">
					<el-tag size="small" :type="dryRunResult.ok ? 'success' : 'danger'">
						{{ dryRunResult.ok ? t('message.bubu.aiops.tools.dryRunOk') : t('message.bubu.aiops.tools.dryRunError') }}
					</el-tag>
					<span class="mono muted">{{ dryRunResult.duration_ms }} ms</span>
				</div>
				<pre class="json-pre">{{
					dryRunResult.ok
						? typeof dryRunResult.result === 'string'
							? dryRunResult.result
							: JSON.stringify(dryRunResult.result, null, 2)
						: dryRunResult.error
				}}</pre>
			</div>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.builtin-section {
	margin-bottom: 16px;
}
.sec-head,
.ext-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	margin-bottom: 10px;
	gap: 10px;
	flex-wrap: wrap;
}
.sec-title {
	font-size: 13.5px;
	font-weight: 600;
	color: var(--ah-ink-strong, #18181b);
}
.muted {
	font-size: 12px;
	color: #71717a;
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
}
.builtin-grid {
	display: grid;
	grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
	gap: 10px;
}
.tool-catalog-grid {
	display: grid;
	grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
	gap: 12px;
}
.builtin-card {
	border: 1px solid var(--ah-border, #e4e4e7);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #fafafa);
}
.builtin-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	font-size: 13px;
	margin-bottom: 4px;
	code {
		background: var(--ah-tint-indigo-bg, #eef2ff);
		color: var(--ah-tint-indigo-fg, #3730a3);
		padding: 1px 6px;
		border-radius: 4px;
		font-size: 11px;
	}
}
.builtin-desc {
	margin: 0;
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	line-height: 1.45;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
	width: 100%;
}
.empty-tip {
	padding: 20px;
	text-align: center;
	color: #71717a;
	font-size: 13px;
}
.tool-check-list {
	display: flex;
	flex-direction: column;
	gap: 10px;
}
.tool-check-row {
	border: 1px solid var(--ah-border, #e4e4e7);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #fafafa);
}
.tool-check-desc {
	margin-top: 4px;
	margin-left: 24px;
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.dryrun-out {
	border: 1px solid var(--ah-border, #e4e4e7);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #f8fafc);
}
.dryrun-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	margin-bottom: 8px;
}
.json-pre {
	margin: 0;
	max-height: 260px;
	overflow: auto;
	font-size: 12px;
	white-space: pre-wrap;
	word-break: break-word;
}
</style>
