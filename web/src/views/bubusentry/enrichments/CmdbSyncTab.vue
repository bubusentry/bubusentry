<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	enrichmentApi,
	type CmdbAssetItem,
	type CmdbPluginMeta,
	type CmdbSyncRunItem,
	type CmdbSyncSourceItem,
} from '/@/api/bubusentry/enrichment';
import CollapsibleCatalogSection from '/@/components/bubusentry/CollapsibleCatalogSection.vue';
import KeyValueEditor from '/@/components/bubusentry/KeyValueEditor.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import PluginCatalogCard from '/@/components/bubusentry/PluginCatalogCard.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { pluginDescription, pluginFieldLabel, pluginFieldOptionLabel, pluginFieldPlaceholder, pluginName } from '/@/utils/pluginI18n';

const props = defineProps<{ canConfigure: boolean }>();
const { t } = useI18n();
const workspaceStore = useWorkspaceStore();

const plugins = ref<CmdbPluginMeta[]>([]);
const sources = ref<CmdbSyncSourceItem[]>([]);
const sourcesTotal = ref(0);
const sourcesPage = ref(1);
const sourcesPageSize = ref(20);
const sourcesSearch = ref('');
const loading = ref(false);

const dialogVisible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);
const testingId = ref<number | null>(null);
const syncingId = ref<number | null>(null);

const form = reactive({
	name: '',
	description: '',
	plugin_type: 'generic_http_cmdb',
	config: {} as Record<string, any>,
	match_label_keys: ['host', 'host_ip', 'ip', 'instance', 'hostname'] as string[],
	field_mappings: {} as Record<string, string>,
	overwrite_existing_labels: false,
	sync_enabled: false,
	sync_interval_minutes: 60,
	missing_asset_policy: 'mark_stale' as 'mark_stale' | 'delete',
	priority: 100,
	is_active: true,
});

const selectedPlugin = computed(
	() => plugins.value.find((p) => p.plugin_type === form.plugin_type) ?? plugins.value[0] ?? null
);

const matchKeyPresets = ['host', 'host_ip', 'ip', 'instance', 'hostname', 'node', 'pod', 'service'];

// Dry-Run Preview Dialog
const dryRunVisible = ref(false);
const dryRunLoading = ref(false);
const dryRunResult = ref<CmdbSyncRunItem | null>(null);

// Synced Local Assets Drawer
const assetsDrawerVisible = ref(false);
const assetsSource = ref<CmdbSyncSourceItem | null>(null);
const assets = ref<CmdbAssetItem[]>([]);
const assetsTotal = ref(0);
const assetsPage = ref(1);
const assetsPageSize = ref(20);
const assetsSearch = ref('');
const assetsShowStale = ref(false);
const assetsLoading = ref(false);

// Sync Runs Drawer
const runsDrawerVisible = ref(false);
const runsSource = ref<CmdbSyncSourceItem | null>(null);
const runs = ref<CmdbSyncRunItem[]>([]);
const runsTotal = ref(0);
const runsPage = ref(1);
const runsPageSize = ref(15);
const runsLoading = ref(false);

function initPluginConfig(spec: CmdbPluginMeta | null, existing?: Record<string, any>): Record<string, any> {
	const out: Record<string, any> = {};
	for (const f of spec?.config_schema || []) {
		if (existing && existing[f.key] !== undefined) {
			out[f.key] = existing[f.key];
		} else {
			out[f.key] = f.default !== undefined ? f.default : '';
		}
	}
	return out;
}

async function fetchPlugins() {
	const res = await enrichmentApi.listCmdbPlugins();
	plugins.value = res.plugins || [];
}

async function fetchSources(resetPage = false) {
	if (resetPage) sourcesPage.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = {
			page: sourcesPage.value,
			page_size: sourcesPageSize.value,
		};
		if (sourcesSearch.value.trim()) params.search = sourcesSearch.value.trim();
		const res = await enrichmentApi.listCmdbSources(params);
		sources.value = res.results || [];
		sourcesTotal.value = res.count || 0;
	} finally {
		loading.value = false;
	}
}

function openCreate(presetType?: string) {
	editingId.value = null;
	const ptype = presetType || plugins.value[0]?.plugin_type || 'generic_http_cmdb';
	const spec = plugins.value.find((p) => p.plugin_type === ptype) ?? null;
	form.plugin_type = ptype;
	form.name = '';
	form.description = '';
	form.config = initPluginConfig(spec);
	form.match_label_keys = ['host', 'host_ip', 'ip', 'instance', 'hostname'];
	form.field_mappings = { ...(spec?.default_field_mappings || {}) };
	form.overwrite_existing_labels = false;
	form.sync_enabled = false;
	form.sync_interval_minutes = 60;
	form.missing_asset_policy = 'mark_stale';
	form.priority = 100;
	form.is_active = true;
	dialogVisible.value = true;
}

function openEdit(row: CmdbSyncSourceItem) {
	editingId.value = row.id;
	const spec = plugins.value.find((p) => p.plugin_type === row.plugin_type) ?? null;
	form.plugin_type = row.plugin_type;
	form.name = row.name;
	form.description = row.description || '';
	form.config = initPluginConfig(spec, row.config || {});
	form.match_label_keys = row.match_label_keys?.length
		? [...row.match_label_keys]
		: ['host', 'host_ip', 'ip', 'instance', 'hostname'];
	form.field_mappings = { ...(row.field_mappings || {}) };
	form.overwrite_existing_labels = Boolean(row.overwrite_existing_labels);
	form.sync_enabled = Boolean(row.sync_enabled);
	form.sync_interval_minutes = row.sync_interval_minutes || 60;
	form.missing_asset_policy = row.missing_asset_policy || 'mark_stale';
	form.priority = row.priority ?? 100;
	form.is_active = Boolean(row.is_active);
	dialogVisible.value = true;
}

function handlePluginChange(val: string) {
	const spec = plugins.value.find((p) => p.plugin_type === val) ?? null;
	form.config = initPluginConfig(spec);
	if (!editingId.value && spec) {
		form.field_mappings = { ...(spec.default_field_mappings || {}) };
	}
}

async function submitForm() {
	if (!form.name.trim()) {
		ElMessage.warning(t('message.bubu.enrichments.cmdbSync.nameRequired'));
		return;
	}
	saving.value = true;
	try {
		const payload: Partial<CmdbSyncSourceItem> = {
			name: form.name.trim(),
			description: form.description.trim(),
			plugin_type: form.plugin_type,
			config: { ...form.config },
			match_label_keys: form.match_label_keys.filter(Boolean),
			field_mappings: { ...form.field_mappings },
			overwrite_existing_labels: form.overwrite_existing_labels,
			sync_enabled: form.sync_enabled,
			sync_interval_minutes: form.sync_interval_minutes,
			missing_asset_policy: form.missing_asset_policy,
			priority: form.priority,
			is_active: form.is_active,
		};
		if (editingId.value) {
			await enrichmentApi.updateCmdbSource(editingId.value, payload);
			ElMessage.success(t('message.bubu.enrichments.cmdbSync.sourceUpdated'));
		} else {
			await enrichmentApi.createCmdbSource(payload);
			ElMessage.success(t('message.bubu.enrichments.cmdbSync.sourceCreated'));
		}
		dialogVisible.value = false;
		await fetchSources();
	} finally {
		saving.value = false;
	}
}

async function toggleActive(row: CmdbSyncSourceItem) {
	await enrichmentApi.updateCmdbSource(row.id, { is_active: row.is_active });
	ElMessage.success(row.is_active ? t('message.bubu.enrichments.cmdbSync.sourceEnabled') : t('message.bubu.enrichments.cmdbSync.sourceDisabled'));
}

async function deleteSource(row: CmdbSyncSourceItem) {
	await ElMessageBox.confirm(
		t('message.bubu.enrichments.cmdbSync.deleteConfirm', { name: row.name }),
		t('message.bubu.domain.feedback.confirmDeleteTitle'),
		{
			type: 'warning',
			confirmButtonText: t('message.bubu.domain.actions.delete'),
			cancelButtonText: t('message.bubu.domain.actions.cancel'),
		}
	);
	await enrichmentApi.removeCmdbSource(row.id);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchSources();
}

async function testConn(row: CmdbSyncSourceItem) {
	testingId.value = row.id;
	try {
		const res = await enrichmentApi.testCmdbSource(row.id);
		if (res.ok) ElMessage.success(res.detail || t('message.bubu.enrichments.cmdbSync.connSuccess'));
		else ElMessage.error(res.detail || t('message.bubu.enrichments.cmdbSync.connFailed'));
	} finally {
		testingId.value = null;
	}
}

async function runDryRun(row: CmdbSyncSourceItem) {
	dryRunResult.value = null;
	dryRunVisible.value = true;
	dryRunLoading.value = true;
	try {
		dryRunResult.value = await enrichmentApi.dryRunCmdbSource(row.id);
	} finally {
		dryRunLoading.value = false;
	}
}

async function runSyncNow(row: CmdbSyncSourceItem) {
	syncingId.value = row.id;
	try {
		const res = await enrichmentApi.syncNowCmdbSource(row.id);
		if (res.status === 'succeeded') {
			const s = res.stats_json || {};
			ElMessage.success(
				t('message.bubu.enrichments.cmdbSync.syncSuccessSummary', {
					pulled: s.pulled || 0,
					created: s.created || 0,
					updated: s.updated || 0,
				})
			);
		} else {
			ElMessage.error(res.error_message || t('message.bubu.enrichments.cmdbSync.syncFailed'));
		}
		await fetchSources();
	} finally {
		syncingId.value = null;
	}
}

async function openAssetsDrawer(row: CmdbSyncSourceItem) {
	assetsSource.value = row;
	assetsSearch.value = '';
	assetsShowStale.value = false;
	assetsPage.value = 1;
	assetsDrawerVisible.value = true;
	await fetchAssets();
}

async function fetchAssets() {
	if (!assetsSource.value) return;
	assetsLoading.value = true;
	try {
		const params: Record<string, any> = {
			source: assetsSource.value.id,
			page: assetsPage.value,
			page_size: assetsPageSize.value,
		};
		if (assetsSearch.value.trim()) params.search = assetsSearch.value.trim();
		if (!assetsShowStale.value) params.is_stale = false;
		const res = await enrichmentApi.listCmdbAssets(params);
		assets.value = res.results || [];
		assetsTotal.value = res.count || 0;
	} finally {
		assetsLoading.value = false;
	}
}

async function openRunsDrawer(row: CmdbSyncSourceItem) {
	runsSource.value = row;
	runsPage.value = 1;
	runsDrawerVisible.value = true;
	await fetchRuns();
}

async function fetchRuns() {
	if (!runsSource.value) return;
	runsLoading.value = true;
	try {
		const res = await enrichmentApi.listCmdbRuns({
			source: runsSource.value.id,
			page: runsPage.value,
			page_size: runsPageSize.value,
		});
		runs.value = res.results || [];
		runsTotal.value = res.count || 0;
	} finally {
		runsLoading.value = false;
	}
}

watch(
	() => workspaceStore.activeWorkspaceId,
	() => {
		sourcesPage.value = 1;
		fetchSources();
	}
);

onMounted(async () => {
	await Promise.all([fetchPlugins(), fetchSources()]);
});
</script>

<template>
	<div class="cmdb-tab">
		<CollapsibleCatalogSection
			:title="t('message.bubu.enrichments.cmdbSync.catalogTitle')"
			:subtitle="t('message.bubu.enrichments.cmdbSync.catalogSubtitle')"
			:plugin-count="plugins.length"
			:configured-count="sourcesTotal"
			storage-key="cmdb-sync"
			:framed="false"
		>
			<div class="bubu-plugin-grid">
			<PluginCatalogCard
				v-for="p in plugins"
				:key="p.plugin_type"
				:title="pluginName('cmdb', p.plugin_type, p.display_name)"
				:description="pluginDescription('cmdb', p.plugin_type, p.description)"
				:plugin-key="p.plugin_type"
				:accent-color="p.accent_color || '#0EA5E9'"
				:clickable="props.canConfigure"
				:action-text="t('message.bubu.enrichments.cmdbSync.connectPluginAction')"
				@select="openCreate(p.plugin_type)"
			>
				<template #icon>
					<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
						<ellipse cx="12" cy="5" rx="9" ry="3" />
						<path d="M3 5v14a9 3 0 0 0 18 0V5" />
						<path d="M3 12a9 3 0 0 0 18 0" />
					</svg>
				</template>
				<template #tags>
					<el-tag size="small" effect="plain">v{{ p.version }}</el-tag>
				</template>
			</PluginCatalogCard>
			</div>
		</CollapsibleCatalogSection>

		<div class="tab-actions" style="gap: 10px; align-items: center; flex-wrap: wrap">
			<TableSearchInput v-model="sourcesSearch" :placeholder="t('message.bubu.enrichments.cmdbSync.searchPlaceholder')" @search="fetchSources(true)" />
			<el-button v-if="props.canConfigure" type="primary" size="small" @click="openCreate()">{{ t('message.bubu.enrichments.cmdbSync.newSourceBtn') }}</el-button>
		</div>

		<el-table
			:data="sources"
			v-loading="loading"
			border
			scrollbar-always-on
			style="width: 100%"
			:row-class-name="() => (props.canConfigure ? 'dblclick-row' : '')"
			@row-dblclick="(row: CmdbSyncSourceItem) => props.canConfigure && openEdit(row)"
		>
			<el-table-column prop="priority" :label="t('message.bubu.enrichments.cmdbSync.colPriority')" width="76" align="center" />
			<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colSource')" min-width="200">
				<template #default="{ row }">
					<div class="name-col">
						<strong>{{ row.name }}</strong>
						<div class="muted">{{ pluginName('cmdb', row.plugin_type, row.plugin_display_name) }}</div>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colMatchKeys')" min-width="170">
				<template #default="{ row }">
					<el-tag v-for="k in row.match_label_keys || []" :key="k" size="small" effect="plain" style="margin: 2px">
						{{ k }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colFieldMappings')" min-width="210">
				<template #default="{ row }">
					<el-tag
						v-for="(expr, lk) in row.field_mappings || {}"
						:key="lk"
						size="small"
						type="success"
						effect="light"
						style="margin: 2px"
					>
						{{ lk }} ← {{ expr }}
					</el-tag>
					<span v-if="!Object.keys(row.field_mappings || {}).length" class="muted">{{ t('message.bubu.enrichments.cmdbSync.noMappingsText') }}</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colLocalCache')" width="120" align="center">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openAssetsDrawer(row)">
						{{ t('message.bubu.enrichments.cmdbSync.assetCountText', { count: row.asset_count || 0 }) }}
					</el-button>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colSchedule')" width="120" align="center">
				<template #default="{ row }">
					<el-tag v-if="row.sync_enabled" size="small" type="success" effect="plain">
						{{ t('message.bubu.enrichments.cmdbSync.intervalText', { minutes: row.sync_interval_minutes }) }}
					</el-tag>
					<span v-else class="muted">{{ t('message.bubu.enrichments.cmdbSync.manualTriggerText') }}</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colLastSync')" width="165">
				<template #default="{ row }">
					<div v-if="row.last_sync_at" class="muted">
						<el-tag
							size="small"
							:type="row.last_sync_status === 'succeeded' ? 'success' : 'danger'"
							effect="plain"
						>
							{{ row.last_sync_status === 'succeeded' ? t('message.bubu.enrichments.cmdbSync.statusSucceeded') : t('message.bubu.enrichments.cmdbSync.statusFailed') }}
						</el-tag>
						<div style="margin-top: 3px">{{ row.last_sync_at }}</div>
					</div>
					<span v-else class="muted">{{ t('message.bubu.enrichments.cmdbSync.neverSyncedText') }}</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colEnabled')" width="76" align="center">
				<template #default="{ row }">
					<el-switch
						v-model="row.is_active"
						:disabled="!props.canConfigure"
						@click.stop
						@change="toggleActive(row)"
					/>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colActions')" width="290" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" :loading="testingId === row.id" @click.stop="testConn(row)">
						{{ t('message.bubu.domain.actions.test') }}
					</el-button>
					<el-button v-if="props.canConfigure" link type="primary" @click.stop="runDryRun(row)">
						{{ t('message.bubu.enrichments.cmdbSync.dryRunBtn') }}
					</el-button>
					<el-button
						v-if="props.canConfigure"
						link
						type="success"
						:loading="syncingId === row.id"
						@click.stop="runSyncNow(row)"
					>
						{{ t('message.bubu.enrichments.cmdbSync.syncBtn') }}
					</el-button>
					<el-button link type="info" @click.stop="openRunsDrawer(row)">{{ t('message.bubu.enrichments.cmdbSync.logsBtn') }}</el-button>
					<el-button v-if="props.canConfigure" link type="primary" @click.stop="openEdit(row)">
						{{ t('message.bubu.domain.actions.edit') }}
					</el-button>
					<el-button v-if="props.canConfigure" link type="danger" @click.stop="deleteSource(row)">
						{{ t('message.bubu.domain.actions.delete') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>

		<PaginationBar
			v-model:page="sourcesPage"
			v-model:page-size="sourcesPageSize"
			:total="sourcesTotal"
			@change="fetchSources()"
		/>

		<!-- Create / Edit CMDB Source Dialog -->
		<el-dialog
			v-model="dialogVisible"
			:title="editingId ? t('message.bubu.enrichments.cmdbSync.editDialogTitle') : t('message.bubu.enrichments.cmdbSync.createDialogTitle')"
			width="720px"
			destroy-on-close
		>
			<el-form class="cmdb-config-form" label-width="168px" size="default">
				<el-form-item :label="t('message.bubu.enrichments.cmdbSync.fieldPluginType')" required>
					<el-select
						v-model="form.plugin_type"
						:disabled="Boolean(editingId)"
						style="width: 100%"
						@change="handlePluginChange"
					>
						<el-option
							v-for="p in plugins"
							:key="p.plugin_type"
							:label="pluginName('cmdb', p.plugin_type, p.display_name)"
							:value="p.plugin_type"
						/>
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.enrichments.cmdbSync.fieldSourceName')" required>
					<el-input v-model="form.name" :placeholder="t('message.bubu.enrichments.cmdbSync.sourceNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.enrichments.cmdbSync.fieldDescription')">
					<el-input v-model="form.description" :placeholder="t('message.bubu.enrichments.cmdbSync.descriptionPlaceholder')" />
				</el-form-item>

				<el-divider content-position="left">{{ t('message.bubu.enrichments.cmdbSync.dividerCredentials') }}</el-divider>
				<div class="divider-help">{{ t('message.bubu.enrichments.cmdbSync.credentialsHelp') }}</div>
				<template v-for="field in selectedPlugin?.config_schema || []" :key="field.key">
					<el-form-item :label="pluginFieldLabel('cmdb', selectedPlugin?.plugin_type, field.key, field.label)" :required="Boolean(field.required)">
						<el-select v-if="field.type === 'select'" v-model="form.config[field.key]" style="width: 100%">
							<el-option
								v-for="opt in field.options || []"
								:key="opt.value"
								:label="pluginFieldOptionLabel('cmdb', selectedPlugin?.plugin_type, field.key, opt.value, opt.label)"
								:value="opt.value"
							/>
						</el-select>
						<el-input
							v-else
							v-model="form.config[field.key]"
							:type="field.type === 'password' ? 'password' : 'text'"
							:show-password="field.type === 'password'"
							:placeholder="pluginFieldPlaceholder('cmdb', selectedPlugin?.plugin_type, field.key, field.placeholder || '')"
						/>
					</el-form-item>
				</template>

				<el-divider content-position="left">{{ t('message.bubu.enrichments.cmdbSync.dividerEnrichment') }}</el-divider>
				<div class="divider-help">{{ t('message.bubu.enrichments.cmdbSync.enrichmentHelp') }}</div>
				<el-form-item :label="t('message.bubu.enrichments.cmdbSync.fieldMatchKeys')">
					<el-select
						v-model="form.match_label_keys"
						multiple
						filterable
						allow-create
						default-first-option
						style="width: 100%"
						:placeholder="t('message.bubu.enrichments.cmdbSync.matchKeysPlaceholder')"
					>
						<el-option v-for="k in matchKeyPresets" :key="k" :label="k" :value="k" />
					</el-select>
					<div class="field-help">{{ t('message.bubu.enrichments.cmdbSync.matchKeysHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.enrichments.cmdbSync.fieldMappings')">
					<div style="width: 100%">
						<KeyValueEditor
							v-model="form.field_mappings"
							:key-placeholder="t('message.bubu.enrichments.cmdbSync.mappingKeyPlaceholder')"
							:value-placeholder="t('message.bubu.enrichments.cmdbSync.mappingValuePlaceholder')"
						/>
					</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.enrichments.cmdbSync.fieldOverwrite')">
					<el-switch v-model="form.overwrite_existing_labels" />
					<div class="field-help">{{ t('message.bubu.enrichments.cmdbSync.overwriteHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.enrichments.cmdbSync.fieldPriority')">
					<el-input-number v-model="form.priority" :min="1" :max="9999" />
				</el-form-item>

				<el-divider content-position="left">{{ t('message.bubu.enrichments.cmdbSync.dividerSchedule') }}</el-divider>
				<el-form-item :label="t('message.bubu.enrichments.cmdbSync.fieldSyncEnabled')">
					<el-switch v-model="form.sync_enabled" />
					<el-input-number
						v-if="form.sync_enabled"
						v-model="form.sync_interval_minutes"
						:min="5"
						:max="10080"
						size="small"
						style="margin-left: 12px; width: 130px"
					/>
					<span v-if="form.sync_enabled" class="field-hint">{{ t('message.bubu.enrichments.cmdbSync.syncIntervalHelp') }}</span>
				</el-form-item>
				<el-form-item :label="t('message.bubu.enrichments.cmdbSync.fieldMissingPolicy')">
					<el-radio-group v-model="form.missing_asset_policy">
						<el-radio value="mark_stale">{{ t('message.bubu.enrichments.cmdbSync.policyMarkStale') }}</el-radio>
						<el-radio value="delete">{{ t('message.bubu.enrichments.cmdbSync.policyDelete') }}</el-radio>
					</el-radio-group>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="dialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="saving" @click="submitForm">{{ t('message.bubu.enrichments.cmdbSync.saveConfigBtn') }}</el-button>
			</template>
		</el-dialog>

		<!-- Dry-Run Diff Preview Dialog -->
		<el-dialog v-model="dryRunVisible" :title="t('message.bubu.enrichments.cmdbSync.dryRunTitle')" width="760px">
			<div v-loading="dryRunLoading">
				<el-alert
					v-if="dryRunResult?.status === 'failed'"
					type="error"
					:closable="false"
					:title="dryRunResult.error_message || t('message.bubu.enrichments.cmdbSync.dryRunFailed')"
				/>
				<template v-else-if="dryRunResult">
					<div class="diff-kpis">
						<div class="kpi-item"><span>{{ t('message.bubu.enrichments.cmdbSync.kpiPulled') }}</span><strong>{{ dryRunResult.stats_json?.pulled || 0 }}</strong></div>
						<div class="kpi-item"><span>{{ t('message.bubu.enrichments.cmdbSync.kpiCreated') }}</span><strong>{{ dryRunResult.stats_json?.created || 0 }}</strong></div>
						<div class="kpi-item"><span>{{ t('message.bubu.enrichments.cmdbSync.kpiUpdated') }}</span><strong>{{ dryRunResult.stats_json?.updated || 0 }}</strong></div>
						<div class="kpi-item"><span>{{ t('message.bubu.enrichments.cmdbSync.kpiUnchanged') }}</span><strong>{{ dryRunResult.stats_json?.unchanged || 0 }}</strong></div>
						<div class="kpi-item warn">
							<span>{{ t('message.bubu.enrichments.cmdbSync.kpiRemoved') }}</span>
							<strong>{{ (dryRunResult.stats_json?.marked_stale || 0) + (dryRunResult.stats_json?.deleted || 0) }}</strong>
						</div>
					</div>
					<el-table
						v-if="(dryRunResult.diff_preview_json?.to_create || []).length"
						:data="dryRunResult.diff_preview_json?.to_create"
						size="small"
						border
						max-height="240"
					>
						<el-table-column prop="name" :label="t('message.bubu.enrichments.cmdbSync.colAssetName')" width="150" />
						<el-table-column prop="primary_ip" :label="t('message.bubu.enrichments.cmdbSync.colPrimaryIp')" width="130" />
						<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colMappedLabels')">
							<template #default="{ row }">
								<el-tag
									v-for="(v, k) in row.mapped_labels || {}"
									:key="k"
									size="small"
									effect="plain"
									style="margin: 2px"
								>
									{{ k }}={{ v }}
								</el-tag>
							</template>
						</el-table-column>
					</el-table>
				</template>
			</div>
		</el-dialog>

		<!-- Synced Assets Drawer -->
		<el-drawer
			v-model="assetsDrawerVisible"
			:title="t('message.bubu.enrichments.cmdbSync.assetsDrawerTitle', { name: assetsSource?.name || '' })"
			size="min(820px, 95vw)"
		>
			<div class="drawer-bar">
				<TableSearchInput
					v-model="assetsSearch"
					:placeholder="t('message.bubu.enrichments.cmdbSync.assetsSearchPlaceholder')"
					width="280px"
					@search="assetsPage = 1; fetchAssets()"
				/>
				<el-checkbox v-model="assetsShowStale" @change="assetsPage = 1; fetchAssets()">{{ t('message.bubu.enrichments.cmdbSync.showStaleCheckbox') }}</el-checkbox>
				<el-button size="small" type="primary" @click="assetsPage = 1; fetchAssets()">{{ t('message.bubu.domain.actions.search') }}</el-button>
			</div>
			<el-table :data="assets" v-loading="assetsLoading" size="small" border>
				<el-table-column prop="name" :label="t('message.bubu.enrichments.cmdbSync.colName')" min-width="140" show-overflow-tooltip />
				<el-table-column prop="primary_ip" :label="t('message.bubu.enrichments.cmdbSync.colPrimaryIp')" width="128" />
				<el-table-column prop="asset_type" :label="t('message.bubu.enrichments.cmdbSync.colAssetType')" width="84" align="center" />
				<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colEnrichedLabels')" min-width="240">
					<template #default="{ row }">
						<el-tag
							v-for="(v, k) in row.mapped_labels || {}"
							:key="k"
							size="small"
							type="success"
							effect="light"
							style="margin: 2px"
						>
							{{ k }}={{ v }}
						</el-tag>
						<span v-if="!Object.keys(row.mapped_labels || {}).length" class="muted">—</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colStatus')" width="80" align="center">
					<template #default="{ row }">
						<el-tag size="small" :type="row.is_stale ? 'info' : 'success'" effect="plain">
							{{ row.is_stale ? t('message.bubu.enrichments.cmdbSync.assetStale') : t('message.bubu.enrichments.cmdbSync.assetOnline') }}
						</el-tag>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				v-model:page="assetsPage"
				v-model:page-size="assetsPageSize"
				:total="assetsTotal"
				@change="fetchAssets()"
			/>
		</el-drawer>

		<!-- Sync Runs Drawer -->
		<el-drawer
			v-model="runsDrawerVisible"
			:title="t('message.bubu.enrichments.cmdbSync.runsDrawerTitle', { name: runsSource?.name || '' })"
			size="min(760px, 95vw)"
		>
			<el-table :data="runs" v-loading="runsLoading" size="small" border>
				<el-table-column prop="started_at" :label="t('message.bubu.enrichments.cmdbSync.colStartedAt')" width="160" />
				<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colMode')" width="96" align="center">
					<template #default="{ row }">
						<el-tag size="small" :type="row.mode === 'dry_run' ? 'info' : 'primary'" effect="plain">
							{{ row.mode === 'dry_run' ? t('message.bubu.enrichments.cmdbSync.modeDryRun') : t('message.bubu.enrichments.cmdbSync.modeSync') }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colStatus')" width="88" align="center">
					<template #default="{ row }">
						<el-tag size="small" :type="row.status === 'succeeded' ? 'success' : 'danger'">
							{{ row.status === 'succeeded' ? t('message.bubu.enrichments.cmdbSync.statusSucceeded') : t('message.bubu.enrichments.cmdbSync.statusFailed') }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.enrichments.cmdbSync.colStatsOrError')" min-width="220">
					<template #default="{ row }">
						<span v-if="row.status === 'failed'" style="color: #dc2626">{{ row.error_message }}</span>
						<span v-else class="muted">
							{{
								t('message.bubu.enrichments.cmdbSync.runStatsText', {
									pulled: row.stats_json?.pulled || 0,
									created: row.stats_json?.created || 0,
									updated: row.stats_json?.updated || 0,
									removed: (row.stats_json?.marked_stale || 0) + (row.stats_json?.deleted || 0),
								})
							}}
						</span>
					</template>
				</el-table-column>
				<el-table-column prop="duration_ms" :label="t('message.bubu.enrichments.cmdbSync.colDurationMs')" width="96" align="right" />
				<el-table-column prop="triggered_by_name" :label="t('message.bubu.enrichments.cmdbSync.colTriggeredBy')" width="96" />
			</el-table>
			<PaginationBar
				v-model:page="runsPage"
				v-model:page-size="runsPageSize"
				:total="runsTotal"
				@change="fetchRuns()"
			/>
		</el-drawer>
	</div>
</template>

<style scoped lang="scss">
.cmdb-tab {
	min-width: 0;
	width: 100%;
}
.tab-actions {
	display: flex;
	justify-content: flex-end;
	margin-bottom: 10px;
}
.name-col strong {
	font-size: 13px;
	color: var(--ah-ink-strong, #18181b);
}
.muted {
	font-size: 12px;
	color: #71717a;
}
.field-hint {
	margin-left: 10px;
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.field-help {
	width: 100%;
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
.divider-help {
	margin: -8px 0 14px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
.diff-kpis {
	display: grid;
	grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
	gap: 8px;
	margin-bottom: 12px;
}
.kpi-item {
	border: 1px solid var(--ah-border, #e4e4e7);
	border-radius: 6px;
	padding: 8px 10px;
	text-align: center;
	background: var(--ah-surface-subtle, #f8fafc);
	span {
		display: block;
		font-size: 11.5px;
		color: var(--ah-ink-muted, #64748b);
	}
	strong {
		font-size: 18px;
		color: var(--ah-ink-strong, #0f172a);
	}
	&.warn strong {
		color: #dc2626;
	}
}
.drawer-bar {
	display: flex;
	align-items: center;
	gap: 10px;
	margin-bottom: 12px;
	flex-wrap: wrap;
}
.cmdb-config-form {
	:deep(.el-form-item__label) {
		height: auto !important;
		min-height: 32px;
		line-height: 1.45 !important;
		padding-top: 6px;
		padding-bottom: 6px;
		display: inline-flex;
		align-items: center;
		justify-content: flex-end;
		text-align: right;
	}
}
</style>
