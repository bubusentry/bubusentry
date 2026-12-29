<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	enrichmentApi,
	type EnrichmentSourceItem,
	type StaticEnrichmentEntryItem,
} from '/@/api/bubusentry/enrichment';
import KeyValueEditor from '/@/components/bubusentry/KeyValueEditor.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
	canConfigure: boolean;
	tagRuleLabelKeys: string[];
}>();

const emit = defineEmits<{
	(e: 'label-keys-change', keys: string[]): void;
}>();

const { t } = useI18n();

// Sources table + dialog
const sources = ref<EnrichmentSourceItem[]>([]);
const sourcesTotal = ref(0);
const sourcesPage = ref(1);
const sourcesPageSize = ref(20);
const sourcesLoading = ref(false);
const sourcesSearch = ref('');

const sourceDialogVisible = ref(false);
const editingSourceId = ref<number | null>(null);
const sourceSaving = ref(false);
const sourceForm = reactive({
	name: '',
	description: '',
	source_type: 'static_table' as 'static_table' | 'http_api',
	match_label_key: 'host',
	priority: 100,
	is_active: true,
	httpUrl: '',
	httpMethod: 'GET',
	httpCacheTtl: 600,
	httpMappings: {} as Record<string, string>,
});

// Cohesive static entries drawer + single-entry create/edit dialog
const entriesDrawerVisible = ref(false);
const currentSource = ref<EnrichmentSourceItem | null>(null);
const entries = ref<StaticEnrichmentEntryItem[]>([]);
const entriesTotal = ref(0);
const entriesPage = ref(1);
const entriesPageSize = ref(20);
const entriesSearch = ref('');
const entriesLoading = ref(false);
const csvText = ref('');
const csvImporting = ref(false);

const entryDialogVisible = ref(false);
const editingEntryId = ref<number | null>(null);
const entrySaving = ref(false);
const entryForm = reactive({
	lookup_key: '',
	extraLabels: {} as Record<string, string>,
});

let sourcesFetchGen = 0;
let sourceDialogSessionSeq = 0;
let entriesDrawerGen = 0;
let entriesFetchGen = 0;
let entryDialogSessionSeq = 0;

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === props.getWorkspaceId() && reqScopeGen === props.getWorkspaceScopeGen();
}

function invalidateSourceDialog() {
	sourceDialogSessionSeq += 1;
	sourceSaving.value = false;
}

function invalidateEntryDialog() {
	entryDialogSessionSeq += 1;
	entrySaving.value = false;
}

function invalidateEntriesDrawer() {
	entriesDrawerGen += 1;
	entriesFetchGen += 1;
	entriesLoading.value = false;
	csvImporting.value = false;
	entries.value = [];
	entriesTotal.value = 0;
	entryDialogVisible.value = false;
	invalidateEntryDialog();
}

watch(
	sourceDialogVisible,
	(val) => {
		if (!val) invalidateSourceDialog();
	},
	{ flush: 'sync' }
);

watch(
	entriesDrawerVisible,
	(val) => {
		if (!val) {
			invalidateEntriesDrawer();
			currentSource.value = null;
			emitLabelKeys();
		}
	},
	{ flush: 'sync' }
);

watch(
	entryDialogVisible,
	(val) => {
		if (!val) invalidateEntryDialog();
	},
	{ flush: 'sync' }
);

function emitLabelKeys() {
	const set = new Set<string>();
	for (const s of sources.value) {
		for (const k of Object.keys(s.config?.response_mappings || {})) {
			if (k.trim()) set.add(k.trim());
		}
	}
	for (const e of entries.value) {
		for (const k of Object.keys(e.extra_labels || {})) {
			if (k.trim()) set.add(k.trim());
		}
	}
	emit('label-keys-change', Array.from(set));
}

const tagRuleLabelKeySet = computed(() => new Set(props.tagRuleLabelKeys));
const entryCrossSourceConflicts = computed(() => {
	return Object.keys(entryForm.extraLabels || {})
		.map((k) => k.trim())
		.filter((k) => k && tagRuleLabelKeySet.value.has(k));
});

function resetWorkspaceState() {
	sourcesFetchGen += 1;
	sourceDialogVisible.value = false;
	invalidateSourceDialog();
	entriesDrawerVisible.value = false;
	invalidateEntriesDrawer();
	currentSource.value = null;
	sourcesLoading.value = false;
	sources.value = [];
	sourcesTotal.value = 0;
	sourcesPage.value = 1;
	editingSourceId.value = null;
	emit('label-keys-change', []);
}

function closeDialogs() {
	sourceDialogVisible.value = false;
	entriesDrawerVisible.value = false;
	entryDialogVisible.value = false;
}

async function fetchSources(resetPage = false) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	if (resetPage) sourcesPage.value = 1;
	sourcesFetchGen += 1;
	const myFetch = sourcesFetchGen;
	sourcesLoading.value = true;
	try {
		const params: Record<string, any> = { page: sourcesPage.value, page_size: sourcesPageSize.value };
		if (sourcesSearch.value.trim()) params.search = sourcesSearch.value.trim();
		const res = await enrichmentApi.listSources(params);
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== sourcesFetchGen) return;
		sources.value = res.results || [];
		sourcesTotal.value = res.count || 0;
		emitLabelKeys();
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === sourcesFetchGen) {
			sourcesLoading.value = false;
		}
	}
}

async function fetchEntries(resetPage = false) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !currentSource.value) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const myDrawerGen = entriesDrawerGen;
	const sourceId = currentSource.value.id;
	if (resetPage) entriesPage.value = 1;
	entriesFetchGen += 1;
	const myFetch = entriesFetchGen;
	entriesLoading.value = true;
	try {
		const params: Record<string, any> = {
			page: entriesPage.value,
			page_size: entriesPageSize.value,
		};
		if (entriesSearch.value.trim()) params.search = entriesSearch.value.trim();
		const res = await enrichmentApi.listEntries(sourceId, params);
		if (!isScopeValid(reqWsId, reqScopeGen) || myDrawerGen !== entriesDrawerGen || myFetch !== entriesFetchGen) {
			return;
		}
		entries.value = res.results || [];
		entriesTotal.value = res.count || 0;
		emitLabelKeys();
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myDrawerGen === entriesDrawerGen && myFetch === entriesFetchGen) {
			entriesLoading.value = false;
		}
	}
}

function openCreateSource() {
	if (!props.canConfigure) return;
	invalidateSourceDialog();
	editingSourceId.value = null;
	sourceForm.name = '';
	sourceForm.description = '';
	sourceForm.source_type = 'static_table';
	sourceForm.match_label_key = 'host';
	sourceForm.priority = 100;
	sourceForm.is_active = true;
	sourceForm.httpUrl = '';
	sourceForm.httpMethod = 'GET';
	sourceForm.httpCacheTtl = 600;
	sourceForm.httpMappings = {};
	sourceDialogVisible.value = true;
}

function openEditSource(row: EnrichmentSourceItem) {
	if (!props.canConfigure) return;
	invalidateSourceDialog();
	editingSourceId.value = row.id;
	sourceForm.name = row.name;
	sourceForm.description = row.description || '';
	sourceForm.source_type = row.source_type;
	sourceForm.match_label_key = row.match_label_key || 'host';
	sourceForm.priority = row.priority;
	sourceForm.is_active = row.is_active;
	sourceForm.httpUrl = row.config?.url_template || '';
	sourceForm.httpMethod = row.config?.method || 'GET';
	sourceForm.httpCacheTtl = row.config?.cache_ttl ?? 600;
	sourceForm.httpMappings = { ...(row.config?.response_mappings || {}) };
	sourceDialogVisible.value = true;
}

async function submitSource() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	if (!sourceForm.name.trim()) {
		ElMessage.warning(t('message.bubu.enrichments.sourceNameRequired'));
		return;
	}
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = sourceDialogSessionSeq;
	const targetEditId = editingSourceId.value;
	let config: Record<string, any> = {};
	if (sourceForm.source_type === 'http_api') {
		config = {
			url_template: sourceForm.httpUrl.trim(),
			method: sourceForm.httpMethod || 'GET',
			timeout_connect: 1,
			timeout_read: 2,
			cache_ttl: sourceForm.httpCacheTtl,
			response_mappings: { ...sourceForm.httpMappings },
		};
	}
	const payload = {
		name: sourceForm.name.trim(),
		description: sourceForm.description,
		source_type: sourceForm.source_type,
		match_label_key: sourceForm.match_label_key.trim() || 'host',
		priority: sourceForm.priority,
		is_active: sourceForm.is_active,
		config,
	};
	sourceSaving.value = true;
	try {
		if (targetEditId) {
			await enrichmentApi.updateSource(targetEditId, payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === sourceDialogSessionSeq) {
				ElMessage.success(t('message.bubu.enrichments.sourceUpdated'));
			}
		} else {
			await enrichmentApi.createSource(payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === sourceDialogSessionSeq) {
				ElMessage.success(t('message.bubu.enrichments.sourceCreated'));
			}
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			if (mySession === sourceDialogSessionSeq) {
				sourceDialogVisible.value = false;
			}
			await fetchSources();
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sourceDialogSessionSeq) {
			sourceSaving.value = false;
		}
	}
}

async function toggleSourceActive(row: EnrichmentSourceItem) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const nextActive = row.is_active;
	try {
		await enrichmentApi.updateSource(row.id, { is_active: nextActive });
		if (isScopeValid(reqWsId, reqScopeGen)) {
			ElMessage.success(
				nextActive ? t('message.bubu.enrichments.sourceEnabled') : t('message.bubu.enrichments.sourceDisabled')
			);
		}
	} catch {
		if (isScopeValid(reqWsId, reqScopeGen)) {
			row.is_active = !nextActive;
		}
	}
}

async function deleteSource(row: EnrichmentSourceItem) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	await ElMessageBox.confirm(
		t('message.bubu.enrichments.deleteSourceConfirm', { name: row.name }),
		t('message.bubu.enrichments.deleteSourceTitle'),
		{ type: 'warning' }
	);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await enrichmentApi.removeSource(row.id);
	if (isScopeValid(reqWsId, reqScopeGen)) {
		ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
		if (currentSource.value?.id === row.id) {
			entriesDrawerVisible.value = false;
		}
		await fetchSources();
	}
}

async function openEntries(row: EnrichmentSourceItem) {
	invalidateEntriesDrawer();
	currentSource.value = { ...row };
	entriesSearch.value = '';
	csvText.value = '';
	entriesDrawerVisible.value = true;
	await fetchEntries(true);
}

function openCreateEntry() {
	if (!props.canConfigure || !currentSource.value) return;
	invalidateEntryDialog();
	editingEntryId.value = null;
	entryForm.lookup_key = '';
	entryForm.extraLabels = {};
	entryDialogVisible.value = true;
}

function openEditEntry(entry: StaticEnrichmentEntryItem) {
	if (!props.canConfigure || !currentSource.value) return;
	invalidateEntryDialog();
	editingEntryId.value = entry.id;
	entryForm.lookup_key = entry.lookup_key;
	entryForm.extraLabels = { ...(entry.extra_labels || {}) };
	entryDialogVisible.value = true;
}

async function submitEntry() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !currentSource.value || !props.canConfigure) return;
	if (!entryForm.lookup_key.trim()) {
		ElMessage.warning(t('message.bubu.enrichments.lookupKeyRequired'));
		return;
	}
	const reqScopeGen = props.getWorkspaceScopeGen();
	const myDrawerGen = entriesDrawerGen;
	const mySession = entryDialogSessionSeq;
	const sourceId = currentSource.value.id;
	const targetEditId = editingEntryId.value;
	const payload = {
		lookup_key: entryForm.lookup_key.trim(),
		extra_labels: { ...entryForm.extraLabels },
	};
	entrySaving.value = true;
	try {
		if (targetEditId) {
			await enrichmentApi.updateEntry(sourceId, targetEditId, payload);
			if (isScopeValid(reqWsId, reqScopeGen) && myDrawerGen === entriesDrawerGen && mySession === entryDialogSessionSeq) {
				ElMessage.success(t('message.bubu.enrichments.entryUpdated'));
			}
		} else {
			await enrichmentApi.createEntry(sourceId, payload);
			if (isScopeValid(reqWsId, reqScopeGen) && myDrawerGen === entriesDrawerGen && mySession === entryDialogSessionSeq) {
				ElMessage.success(t('message.bubu.enrichments.entryCreated'));
			}
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			if (myDrawerGen === entriesDrawerGen) {
				if (mySession === entryDialogSessionSeq) {
					entryDialogVisible.value = false;
				}
				await fetchEntries();
			}
			await fetchSources();
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myDrawerGen === entriesDrawerGen && mySession === entryDialogSessionSeq) {
			entrySaving.value = false;
		}
	}
}

async function handleImportCsv() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !currentSource.value || !csvText.value.trim() || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const myDrawerGen = entriesDrawerGen;
	const sourceId = currentSource.value.id;
	const rawCsv = csvText.value;
	csvImporting.value = true;
	try {
		const res = await enrichmentApi.importCsv(sourceId, rawCsv);
		if (isScopeValid(reqWsId, reqScopeGen)) {
			if (myDrawerGen === entriesDrawerGen) {
				ElMessage.success(
					t('message.bubu.enrichments.csvImportSuccess', { created: res.created, updated: res.updated })
				);
				await fetchEntries(true);
			}
			await fetchSources();
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myDrawerGen === entriesDrawerGen) {
			csvImporting.value = false;
		}
	}
}

async function deleteEntry(entry: StaticEnrichmentEntryItem) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !currentSource.value || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const myDrawerGen = entriesDrawerGen;
	const sourceId = currentSource.value.id;
	await ElMessageBox.confirm(
		t('message.bubu.enrichments.deleteEntryConfirm', { key: entry.lookup_key }),
		t('message.bubu.enrichments.deleteEntryTitle'),
		{ type: 'warning' }
	);
	if (!isScopeValid(reqWsId, reqScopeGen) || myDrawerGen !== entriesDrawerGen) return;
	await enrichmentApi.removeEntry(sourceId, entry.id);
	if (isScopeValid(reqWsId, reqScopeGen)) {
		if (myDrawerGen === entriesDrawerGen) {
			await fetchEntries();
		}
		await fetchSources();
	}
}

defineExpose({ fetchSources, resetWorkspaceState, closeDialogs });
</script>

<template>
	<div class="tab-actions" style="gap: 10px; align-items: center; flex-wrap: wrap">
		<TableSearchInput
			v-model="sourcesSearch"
			:placeholder="t('message.bubu.enrichments.searchSourcesPlaceholder')"
			@search="fetchSources(true)"
		/>
		<el-button v-if="canConfigure" type="primary" size="small" @click="openCreateSource">
			{{ t('message.bubu.enrichments.newSourceBtn') }}
		</el-button>
	</div>

	<el-table
		:data="sources"
		v-loading="sourcesLoading"
		border
		:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
		@row-dblclick="(row: EnrichmentSourceItem) => canConfigure && openEditSource(row)"
	>
		<el-table-column prop="priority" :label="t('message.bubu.enrichments.colPriority')" width="80" align="center" />
		<el-table-column prop="name" :label="t('message.bubu.enrichments.colName')" min-width="180" />
		<el-table-column :label="t('message.bubu.enrichments.colType')" width="160">
			<template #default="{ row }">
				<el-tag size="small" :type="row.source_type === 'http_api' ? 'warning' : 'primary'">
					{{ row.source_type === 'http_api' ? t('message.bubu.enrichments.sourceTypeHttp') : t('message.bubu.enrichments.sourceTypeStatic') }}
				</el-tag>
			</template>
		</el-table-column>
		<el-table-column prop="match_label_key" :label="t('message.bubu.enrichments.colMatchKey')" width="130" />
		<el-table-column :label="t('message.bubu.enrichments.colEntriesOrConfig')" min-width="220">
			<template #default="{ row }">
				<span v-if="row.source_type === 'static_table'">{{ t('message.bubu.enrichments.entryCountText', { count: row.entry_count }) }}</span>
				<code v-else class="mono" style="font-size: 12px">{{ row.config?.url_template || '-' }}</code>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.enrichments.colEnabled')" width="76" align="center">
			<template #default="{ row }">
				<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleSourceActive(row)" />
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.enrichments.colActions')" width="220" fixed="right">
			<template #default="{ row }">
				<el-button v-if="canConfigure" link type="primary" @click.stop="openEditSource(row)">
					{{ t('message.bubu.domain.actions.edit') }}
				</el-button>
				<el-button
					v-if="row.source_type === 'static_table'"
					link
					type="primary"
					@click.stop="openEntries(row)"
				>
					{{ canConfigure ? t('message.bubu.enrichments.manageEntriesBtn') : t('message.bubu.enrichments.viewEntriesBtn') }}
				</el-button>
				<el-button v-if="canConfigure" link type="danger" @click.stop="deleteSource(row)">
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

	<!-- Create / Edit Enrichment Source Dialog -->
	<el-dialog
		v-model="sourceDialogVisible"
		:title="editingSourceId ? t('message.bubu.enrichments.sourceEditTitle') : t('message.bubu.enrichments.sourceCreateTitle')"
		width="560px"
	>
		<el-form label-width="110px">
			<el-form-item :label="t('message.bubu.enrichments.fieldName')" required>
				<el-input v-model="sourceForm.name" :placeholder="t('message.bubu.enrichments.sourceNamePlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.enrichments.fieldType')">
				<el-radio-group v-model="sourceForm.source_type" :disabled="Boolean(editingSourceId)">
					<el-radio value="static_table">{{ t('message.bubu.enrichments.sourceTypeStaticRadio') }}</el-radio>
					<el-radio value="http_api">{{ t('message.bubu.enrichments.sourceTypeHttpRadio') }}</el-radio>
				</el-radio-group>
			</el-form-item>
			<el-form-item :label="t('message.bubu.enrichments.fieldMatchKey')">
				<el-input v-model="sourceForm.match_label_key" :placeholder="t('message.bubu.enrichments.matchKeyPlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.enrichments.fieldPriority')">
				<el-input-number v-model="sourceForm.priority" :min="1" :max="9999" />
				<el-switch v-model="sourceForm.is_active" :active-text="t('message.bubu.domain.actions.enable')" style="margin-left: 16px" />
			</el-form-item>
			<template v-if="sourceForm.source_type === 'http_api'">
				<el-form-item :label="t('message.bubu.enrichments.fieldUrlTemplate')" required>
					<el-input v-model="sourceForm.httpUrl" :placeholder="t('message.bubu.enrichments.urlTemplatePlaceholder')" />
				</el-form-item>
				<el-row :gutter="12">
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.enrichments.fieldHttpMethod')">
							<el-select v-model="sourceForm.httpMethod" style="width: 100%">
								<el-option label="GET" value="GET" />
								<el-option label="POST" value="POST" />
							</el-select>
						</el-form-item>
					</el-col>
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.enrichments.fieldCacheTtl')">
							<el-input-number v-model="sourceForm.httpCacheTtl" :min="0" :max="86400" style="width: 100%" />
						</el-form-item>
					</el-col>
				</el-row>
				<el-form-item :label="t('message.bubu.enrichments.fieldResponseMappings')">
					<KeyValueEditor
						v-model="sourceForm.httpMappings"
						:key-placeholder="t('message.bubu.enrichments.mappingKeyPlaceholder')"
						:value-placeholder="t('message.bubu.enrichments.mappingValuePlaceholder')"
						:add-label="t('message.bubu.enrichments.addMappingFieldBtn')"
					/>
				</el-form-item>
			</template>
			<el-form-item :label="t('message.bubu.enrichments.fieldDescription')">
				<el-input v-model="sourceForm.description" type="textarea" :rows="2" />
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="sourceDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="sourceSaving" @click="submitSource">
				{{ editingSourceId ? t('message.bubu.enrichments.saveChangesBtn') : t('message.bubu.enrichments.createBtn') }}
			</el-button>
		</template>
	</el-dialog>

	<!-- Static Entries & CSV Import Drawer -->
	<el-drawer
		v-model="entriesDrawerVisible"
		:title="t('message.bubu.enrichments.entriesDrawerTitle', { name: currentSource?.name || '' })"
		size="58%"
	>
		<div v-if="canConfigure" style="margin-bottom: 14px">
			<div style="font-size: 12px; font-weight: 600; margin-bottom: 6px">{{ t('message.bubu.enrichments.csvImportLabel') }}</div>
			<el-input v-model="csvText" type="textarea" :rows="4" :placeholder="t('message.bubu.enrichments.csvPlaceholder')" />
			<div class="field-help">{{ t('message.bubu.enrichments.csvHelp') }}</div>
			<div style="margin-top: 8px; display: flex; gap: 8px">
				<el-button type="primary" size="small" :loading="csvImporting" @click="handleImportCsv">
					{{ t('message.bubu.enrichments.csvImportBtn') }}
				</el-button>
				<el-button size="small" @click="openCreateEntry">{{ t('message.bubu.enrichments.addEntryBtn') }}</el-button>
			</div>
		</div>
		<div class="field-help" style="margin-bottom: 10px">{{ t('message.bubu.enrichments.entriesDrawerTip') }}</div>
		<div style="margin-bottom: 10px; display: flex; align-items: center; justify-content: space-between; gap: 8px">
			<TableSearchInput
				v-model="entriesSearch"
				size="small"
				:placeholder="t('message.bubu.enrichments.searchEntriesPlaceholder')"
				width="230px"
				@search="fetchEntries(true)"
			/>
			<el-button size="small" @click="fetchEntries()">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
		</div>
		<el-table
			v-loading="entriesLoading"
			:data="entries"
			border
			size="small"
			:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
			@row-dblclick="(row: StaticEnrichmentEntryItem) => canConfigure && openEditEntry(row)"
		>
			<el-table-column prop="lookup_key" :label="t('message.bubu.enrichments.colLookupKey')" width="180" />
			<el-table-column :label="t('message.bubu.enrichments.colExtraLabels')">
				<template #default="{ row }">
					<el-tag v-for="(v, k) in row.extra_labels" :key="k" size="small" style="margin-right: 4px">
						{{ k }}={{ v }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column v-if="canConfigure" :label="t('message.bubu.enrichments.colActions')" width="120">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openEditEntry(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
					<el-button link type="danger" @click.stop="deleteEntry(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
				</template>
			</el-table-column>
		</el-table>
		<PaginationBar
			v-model:page="entriesPage"
			v-model:page-size="entriesPageSize"
			:total="entriesTotal"
			small
			@change="fetchEntries()"
		/>
	</el-drawer>

	<!-- Create / Edit Static Entry Dialog -->
	<el-dialog
		v-model="entryDialogVisible"
		:title="editingEntryId ? t('message.bubu.enrichments.entryEditTitle') : t('message.bubu.enrichments.entryCreateTitle')"
		width="500px"
	>
		<el-form label-width="110px">
			<el-form-item :label="t('message.bubu.enrichments.fieldLookupKey')" required>
				<el-input v-model="entryForm.lookup_key" :placeholder="t('message.bubu.enrichments.lookupKeyPlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.enrichments.fieldExtraLabels')" required>
				<KeyValueEditor v-model="entryForm.extraLabels" :add-label="t('message.bubu.enrichments.addExtraLabelBtn')" />
			</el-form-item>
			<el-alert
				v-if="entryCrossSourceConflicts.length > 0"
				type="warning"
				:closable="false"
				show-icon
				style="margin-top: 8px"
				:title="
					t('message.bubu.enrichments.entryConflictAlert', {
						keys: entryCrossSourceConflicts.join(t('message.bubu.enrichments.listSeparator')),
					})
				"
			/>
		</el-form>
		<template #footer>
			<el-button @click="entryDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="entrySaving" @click="submitEntry">
				{{ editingEntryId ? t('message.bubu.enrichments.saveChangesBtn') : t('message.bubu.enrichments.addBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.tab-actions {
	display: flex;
	justify-content: flex-end;
	margin-bottom: 12px;
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
