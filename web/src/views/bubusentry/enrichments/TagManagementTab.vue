<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { enrichmentApi, type TagCatalogItem } from '/@/api/bubusentry/enrichment';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import TagRenameDialog from './TagRenameDialog.vue';
import TagBindAlertsDrawer from './TagBindAlertsDrawer.vue';

const props = defineProps<{
	getWorkspaceScopeGen?: () => number;
}>();

const emit = defineEmits<{
	(e: 'rule-created'): void;
	(e: 'jump-create-rule', payload: { key: string; value: string }): void;
}>();

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const loading = ref(false);
const items = ref<TagCatalogItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const categories = ref<string[]>([]);
const summary = ref({ total: 0, managed: 0, discovered: 0 });

const sourceFilter = ref<'all' | 'managed' | 'discovered'>('all');
const categoryFilter = ref('');
const searchText = ref('');

const predefineColors = [
	'#4F46E5',
	'#0EA5E9',
	'#10B981',
	'#F59E0B',
	'#EF4444',
	'#EC4899',
	'#8B5CF6',
	'#64748B',
];

// Create / Edit Tag Definition Dialog
const editDialogVisible = ref(false);
const editingTagId = ref<number | null>(null);
const editSubmitting = ref(false);
const editForm = reactive({
	label_key: '',
	label_value: '',
	display_name: '',
	color: '',
	category: '',
	description: '',
	is_active: true,
});

const renameDialogRef = ref<InstanceType<typeof TagRenameDialog> | null>(null);
const bindDrawerRef = ref<InstanceType<typeof TagBindAlertsDrawer> | null>(null);

let localScopeGen = 0;
let catalogSeq = 0;
let editSessionSeq = 0;

function currentScopeGen(): number {
	return localScopeGen + (props.getWorkspaceScopeGen ? props.getWorkspaceScopeGen() : 0);
}

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === workspaceStore.activeWorkspaceId && reqScopeGen === currentScopeGen();
}

watch(
	editDialogVisible,
	(val) => {
		if (!val) {
			editSessionSeq += 1;
			editSubmitting.value = false;
			editingTagId.value = null;
		}
	},
	{ flush: 'sync' }
);

function closeDialogs() {
	editSessionSeq += 1;
	editSubmitting.value = false;
	editDialogVisible.value = false;
	editingTagId.value = null;
	renameDialogRef.value?.close?.();
	bindDrawerRef.value?.close?.();
}

function resetWorkspaceState() {
	localScopeGen += 1;
	catalogSeq += 1;
	loading.value = false;
	items.value = [];
	total.value = 0;
	page.value = 1;
	categories.value = [];
	summary.value = { total: 0, managed: 0, discovered: 0 };
	editSessionSeq += 1;
	editSubmitting.value = false;
	editDialogVisible.value = false;
	editingTagId.value = null;
	renameDialogRef.value?.resetWorkspaceState?.();
	bindDrawerRef.value?.resetWorkspaceState?.();
}

async function fetchCatalog(resetPage = false) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) {
		loading.value = false;
		return;
	}
	const reqScopeGen = currentScopeGen();
	if (resetPage) page.value = 1;
	const seq = ++catalogSeq;
	loading.value = true;
	try {
		const res = await enrichmentApi.listTagCatalog({
			source: sourceFilter.value,
			category: categoryFilter.value || undefined,
			search: searchText.value.trim() || undefined,
			page: page.value,
			page_size: pageSize.value,
		});
		if (!isScopeValid(reqWsId, reqScopeGen) || seq !== catalogSeq) return;
		items.value = res.results || [];
		total.value = res.count ?? items.value.length;
		categories.value = res.categories || [];
		summary.value = res.summary || { total: 0, managed: 0, discovered: 0 };
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && seq === catalogSeq) {
			loading.value = false;
		}
	}
}

function tagBadgeStyle(color?: string) {
	if (!color) return {};
	return {
		borderColor: color,
		color,
		backgroundColor: `${color}14`,
	};
}

function openCreateTag() {
	if (!canHandle.value || !workspaceStore.activeWorkspaceId) return;
	editSessionSeq += 1;
	editSubmitting.value = false;
	editingTagId.value = null;
	editForm.label_key = '';
	editForm.label_value = '';
	editForm.display_name = '';
	editForm.color = '';
	editForm.category = '';
	editForm.description = '';
	editForm.is_active = true;
	editDialogVisible.value = true;
}

function openEditTag(row: TagCatalogItem) {
	if (!canHandle.value || !workspaceStore.activeWorkspaceId) return;
	editSessionSeq += 1;
	editSubmitting.value = false;
	editingTagId.value = row.id;
	editForm.label_key = row.label_key;
	editForm.label_value = row.label_value;
	editForm.display_name = row.display_name || '';
	editForm.color = row.color || '';
	editForm.category = row.category || '';
	editForm.description = row.description || '';
	editForm.is_active = row.is_active;
	editDialogVisible.value = true;
}

function openEditByKV(key: string, value: string) {
	if (!canHandle.value || !workspaceStore.activeWorkspaceId) return;
	const existing = items.value.find((it) => it.label_key === key && it.label_value === value);
	if (existing) {
		openEditTag(existing);
		return;
	}
	editSessionSeq += 1;
	editSubmitting.value = false;
	editingTagId.value = null;
	editForm.label_key = key;
	editForm.label_value = value;
	editForm.display_name = '';
	editForm.color = '';
	editForm.category = '';
	editForm.description = '';
	editForm.is_active = true;
	editDialogVisible.value = true;
}

async function submitEditTag() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	if (!editForm.label_key.trim()) {
		ElMessage.warning(t('message.bubu.tagDialog.keyRequired'));
		return;
	}
	const reqScopeGen = currentScopeGen();
	const mySession = editSessionSeq;
	const targetTagId = editingTagId.value;
	editSubmitting.value = true;
	try {
		const payload = {
			label_key: editForm.label_key.trim(),
			label_value: editForm.label_value.trim(),
			display_name: editForm.display_name.trim(),
			color: (editForm.color || '').trim(),
			category: editForm.category.trim(),
			description: editForm.description.trim(),
			is_active: editForm.is_active,
		};
		if (targetTagId) {
			await enrichmentApi.updateTag(targetTagId, payload);
		} else {
			await enrichmentApi.createTag(payload);
		}
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === editSessionSeq) {
			ElMessage.success(
				targetTagId ? t('message.bubu.tagDialog.updatedMsg') : t('message.bubu.tagDialog.createdMsg')
			);
			editDialogVisible.value = false;
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			await fetchCatalog();
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === editSessionSeq) {
			editSubmitting.value = false;
		}
	}
}

async function toggleTagActive(row: TagCatalogItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !row.id) return;
	const reqScopeGen = currentScopeGen();
	const nextActive = row.is_active;
	await enrichmentApi.updateTag(row.id, { is_active: nextActive });
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	ElMessage.success(nextActive ? t('message.bubu.tagDialog.enabledMsg') : t('message.bubu.tagDialog.disabledMsg'));
}

async function handleDeleteOrPurge(row: TagCatalogItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScopeGen = currentScopeGen();
	if (row.id) {
		try {
			await ElMessageBox.confirm(
				t('message.bubu.tagDialog.deleteConfirm', { label: row.label }),
				t('message.bubu.tagDialog.deleteTitle'),
				{
					distinguishCancelAndClose: true,
					confirmButtonText: t('message.bubu.tagDialog.deleteDefOnlyBtn'),
					cancelButtonText: t('message.bubu.tagDialog.deleteAndPurgeBtn'),
					type: 'warning',
				}
			);
			if (!isScopeValid(reqWsId, reqScopeGen)) return;
			await enrichmentApi.removeTag(row.id, false);
			if (!isScopeValid(reqWsId, reqScopeGen)) return;
			ElMessage.success(t('message.bubu.tagDialog.deletedDefMsg'));
			await fetchCatalog();
		} catch (action) {
			if (action === 'cancel') {
				if (!isScopeValid(reqWsId, reqScopeGen)) return;
				const res = await enrichmentApi.removeTag(row.id, true);
				if (!isScopeValid(reqWsId, reqScopeGen)) return;
				ElMessage.success(t('message.bubu.tagDialog.deletedPurgedMsg', { count: res.purged_alert_count }));
				await fetchCatalog();
			}
		}
	} else {
		await ElMessageBox.confirm(
			t('message.bubu.tagDialog.purgeConfirm', { label: row.label }),
			t('message.bubu.tagDialog.purgeTitle'),
			{
				type: 'warning',
				confirmButtonText: t('message.bubu.tagDialog.purgeConfirmBtn'),
				cancelButtonText: t('message.bubu.common.cancel'),
			}
		);
		if (!isScopeValid(reqWsId, reqScopeGen)) return;
		const res = await enrichmentApi.unbindAlerts({
			label_key: row.label_key,
			label_value: row.label_value,
			apply_all_active: true,
		});
		if (!isScopeValid(reqWsId, reqScopeGen)) return;
		ElMessage.success(t('message.bubu.tagDialog.purgedMsg', { count: res.updated_count }));
		await fetchCatalog();
	}
}

function openRenameTag(row: { label_key: string; label_value: string }) {
	renameDialogRef.value?.open(row);
}

async function handleRenamed(createdRule: boolean) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScopeGen = currentScopeGen();
	await fetchCatalog();
	if (createdRule && isScopeValid(reqWsId, reqScopeGen)) {
		emit('rule-created');
	}
}

async function openBindDrawer(row: { label_key: string; label_value: string; color?: string; managed?: boolean }) {
	await bindDrawerRef.value?.open(row);
}

function triggerCreateRule(row: TagCatalogItem) {
	emit('jump-create-rule', { key: row.label_key, value: row.label_value });
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		resetWorkspaceState();
		if (wsId) {
			fetchCatalog(true);
		}
	}
);

watch([sourceFilter, categoryFilter], () => fetchCatalog(true));

onMounted(() => {
	fetchCatalog();
});

async function focusByKV(key: string, value: string) {
	sourceFilter.value = 'all';
	categoryFilter.value = '';
	searchText.value = value ? `${key}:${value}` : key;
	await fetchCatalog(true);
}

defineExpose({
	fetchCatalog,
	focusByKV,
	openEditByKV,
	openRenameTag,
	openBindDrawer,
	closeDialogs,
	resetWorkspaceState,
});
</script>

<template>
	<div class="tag-mgmt-wrap">
		<!-- Summary & Filter Bar -->
		<div class="tag-toolbar">
			<div class="source-pills">
				<button
					type="button"
					class="pill-btn"
					:class="{ active: sourceFilter === 'all' }"
					@click="sourceFilter = 'all'"
				>
					{{ t('message.bubu.tagDialog.filterAll') }} <span>{{ summary.total }}</span>
				</button>
				<button
					type="button"
					class="pill-btn"
					:class="{ active: sourceFilter === 'managed' }"
					@click="sourceFilter = 'managed'"
				>
					{{ t('message.bubu.tagDialog.filterManaged') }} <span>{{ summary.managed }}</span>
				</button>
				<button
					type="button"
					class="pill-btn"
					:class="{ active: sourceFilter === 'discovered' }"
					@click="sourceFilter = 'discovered'"
				>
					{{ t('message.bubu.tagDialog.filterObserved') }} <span>{{ summary.discovered }}</span>
				</button>
			</div>

			<div class="toolbar-right">
				<el-select
					v-model="categoryFilter"
					:placeholder="t('message.bubu.tagDialog.categoryLabel')"
					clearable
					size="small"
					style="width: 130px"
				>
					<el-option v-for="c in categories" :key="c" :label="c" :value="c" />
				</el-select>
				<TableSearchInput
					v-model="searchText"
					:placeholder="t('message.bubu.tagDialog.searchPlaceholder')"
					size="small"
					width="210px"
					@search="fetchCatalog(true)"
				/>
				<el-button size="small" @click="fetchCatalog()">{{ t('message.bubu.common.refresh') }}</el-button>
				<el-button v-if="canHandle" type="primary" size="small" @click="openCreateTag">
					{{ t('message.bubu.tagDialog.newTagBtn') }}
				</el-button>
			</div>
		</div>

		<!-- Unified Tag Catalog Table -->
		<el-table
			:data="items"
			v-loading="loading"
			border
			:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
			@row-dblclick="(row: TagCatalogItem) => canHandle && openEditTag(row)"
		>
			<el-table-column :label="t('message.bubu.enrichments.tagTab.colTag')" min-width="250">
				<template #default="{ row }">
					<div class="tag-cell">
						<span class="tag-chip" :class="{ mono: !row.display_name }" :style="tagBadgeStyle(row.color)">
							<span v-if="row.color" class="color-dot" :style="{ backgroundColor: row.color }" />
							{{ row.display_name || row.label }}
						</span>
						<span v-if="row.display_name" class="tag-alias mono">{{ row.label }}</span>
						<el-tag v-if="row.is_key_only" size="small" type="info" effect="plain">
							{{ t('message.bubu.tagDialog.keyOnlyBadge') }}
						</el-tag>
					</div>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.enrichments.tagTab.colSource')" width="132" align="center">
				<template #default="{ row }">
					<el-tag size="small" :type="row.managed ? 'success' : 'warning'" effect="plain">
						{{ row.managed ? t('message.bubu.tagDialog.filterManaged') : t('message.bubu.tagDialog.filterObserved') }}
					</el-tag>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.enrichments.tagTab.colCategory')" width="120">
				<template #default="{ row }">
					<el-tag v-if="row.category" size="small" effect="plain">{{ row.category }}</el-tag>
					<span v-else class="muted">-</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.enrichments.tagTab.colRelatedAlerts')" width="175" align="center">
				<template #default="{ row }">
					<el-button link type="primary" class="mono" @click.stop="openBindDrawer(row)">
						{{ row.active_alert_count }} / {{ row.total_alert_count }}
					</el-button>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.enrichments.tagTab.colDescription')" min-width="180" show-overflow-tooltip>
				<template #default="{ row }">
					<span v-if="row.description">{{ row.description }}</span>
					<span v-else class="muted">-</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.enrichments.tagTab.colEnabled')" width="76" align="center">
				<template #default="{ row }">
					<el-switch v-if="row.id" v-model="row.is_active" :disabled="!canHandle" @click.stop @change="toggleTagActive(row)" />
					<span v-else class="muted">-</span>
				</template>
			</el-table-column>

			<el-table-column :label="t('message.bubu.enrichments.tagTab.colActions')" width="330" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openBindDrawer(row)">
						{{ canHandle ? t('message.bubu.tagDialog.bindAlertsBtn') : t('message.bubu.tagDialog.viewAlertsBtn') }}
					</el-button>
					<el-button v-if="canHandle" link type="primary" @click.stop="openRenameTag(row)">
						{{ t('message.bubu.tagDialog.renameBtn') }}
					</el-button>
					<el-button v-if="canHandle" link type="primary" @click.stop="openEditTag(row)">
						{{ t('message.bubu.common.edit') }}
					</el-button>
					<el-button v-if="canConfigure" link type="warning" @click.stop="triggerCreateRule(row)">
						{{ t('message.bubu.tagDialog.toRuleBtn') }}
					</el-button>
					<el-button v-if="canHandle" link type="danger" @click.stop="handleDeleteOrPurge(row)">
						{{ row.managed ? t('message.bubu.common.delete') : t('message.bubu.domain.actions.remove') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>

		<PaginationBar v-model:page="page" v-model:page-size="pageSize" :total="total" @change="fetchCatalog()" />

		<!-- Create / Edit Tag Definition Dialog -->
		<el-dialog
			v-model="editDialogVisible"
			:title="editingTagId ? t('message.bubu.tagDialog.editTitle') : t('message.bubu.tagDialog.createTitle')"
			width="540px"
		>
			<el-form label-width="112px" size="default">
				<el-form-item :label="t('message.bubu.tagDialog.keyLabel')" required>
					<el-input v-model="editForm.label_key" :placeholder="t('message.bubu.tagDialog.keyPlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.tagDialog.valueLabel')">
					<el-input v-model="editForm.label_value" :placeholder="t('message.bubu.tagDialog.valuePlaceholder')" />
					<div class="field-help">{{ t('message.bubu.tagDialog.valueHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.tagDialog.displayNameLabel')">
					<el-input v-model="editForm.display_name" :placeholder="t('message.bubu.tagDialog.displayNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.tagDialog.categoryLabel')">
					<el-select
						v-model="editForm.category"
						filterable
						allow-create
						default-first-option
						clearable
						:placeholder="t('message.bubu.tagDialog.categoryPlaceholder')"
						style="width: 100%"
					>
						<el-option v-for="c in categories" :key="c" :label="c" :value="c" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.tagDialog.colorLabel')">
					<div class="color-picker-block">
						<div class="swatch-row">
							<button
								v-for="c in predefineColors"
								:key="c"
								type="button"
								class="color-swatch"
								:class="{ active: editForm.color?.toUpperCase() === c.toUpperCase() }"
								:style="{ backgroundColor: c }"
								:title="c"
								@click="editForm.color = c"
							/>
							<el-button v-if="editForm.color" link size="small" type="info" @click="editForm.color = ''">
								{{ t('message.bubu.common.reset') }}
							</el-button>
						</div>
						<div class="color-row">
							<el-color-picker
								v-model="editForm.color"
								:predefine="predefineColors"
								@active-change="(val: string | null) => { if (val) editForm.color = val; }"
							/>
							<el-input
								v-model="editForm.color"
								:placeholder="t('message.bubu.tagDialog.colorPlaceholder')"
								clearable
								style="width: 140px"
							/>
							<span
								v-if="editForm.label_key || editForm.display_name"
								class="tag-chip"
								:class="{ mono: !editForm.display_name }"
								:style="tagBadgeStyle(editForm.color)"
							>
								<span v-if="editForm.color" class="color-dot" :style="{ backgroundColor: editForm.color }" />
								{{
									editForm.display_name ||
									(editForm.label_value ? `${editForm.label_key}:${editForm.label_value}` : editForm.label_key)
								}}
							</span>
						</div>
						<div class="field-help">{{ t('message.bubu.tagDialog.colorHelp') }}</div>
					</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.tagDialog.descriptionLabel')">
					<el-input v-model="editForm.description" type="textarea" :rows="2" :placeholder="t('message.bubu.tagDialog.descriptionPlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.tagDialog.activeLabel')">
					<el-switch v-model="editForm.is_active" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="editDialogVisible = false">{{ t('message.bubu.common.cancel') }}</el-button>
				<el-button type="primary" :loading="editSubmitting" @click="submitEditTag">
					{{ t('message.bubu.tagDialog.saveBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<TagRenameDialog
			ref="renameDialogRef"
			:can-configure="canConfigure"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="currentScopeGen"
			@renamed="handleRenamed"
		/>

		<TagBindAlertsDrawer
			ref="bindDrawerRef"
			:can-handle="canHandle"
			:tag-badge-style="tagBadgeStyle"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="currentScopeGen"
			@changed="fetchCatalog()"
		/>
	</div>
</template>

<style scoped lang="scss">
.tag-toolbar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.source-pills {
	display: inline-flex;
	gap: 6px;
	background: var(--ah-surface-subtle, #f1f5f9);
	padding: 3px;
	border-radius: 8px;
}
.pill-btn {
	border: none;
	background: transparent;
	padding: 5px 10px;
	border-radius: 6px;
	font-size: 12px;
	color: var(--ah-ink-secondary, #475569);
	cursor: pointer;
	display: inline-flex;
	align-items: center;
	gap: 5px;
	transition: all 0.15s ease;
	span {
		font-weight: 600;
		font-size: 11px;
		opacity: 0.8;
	}
	&.active {
		background: var(--ah-surface, #ffffff);
		color: var(--ah-ink-strong, #0f172a);
		font-weight: 600;
		box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
	}
}
.toolbar-right {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.tag-cell {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.tag-chip {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 2px 8px;
	border-radius: 6px;
	border: 1px solid var(--ah-border-strong, #cbd5e1);
	background: var(--ah-surface-subtle, #f8fafc);
	color: var(--ah-ink, #1e293b);
	font-size: 12px;
	font-weight: 500;
}
.color-dot {
	width: 7px;
	height: 7px;
	border-radius: 50%;
	flex-shrink: 0;
}
.tag-alias {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.color-picker-block {
	display: flex;
	flex-direction: column;
	gap: 8px;
	width: 100%;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
.swatch-row {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.color-swatch {
	width: 22px;
	height: 22px;
	border-radius: 50%;
	border: 2px solid transparent;
	cursor: pointer;
	transition: transform 0.12s ease, box-shadow 0.12s ease;
	&:hover {
		transform: scale(1.12);
	}
	&.active {
		border-color: #0f172a;
		box-shadow: 0 0 0 2px #ffffff inset;
		transform: scale(1.1);
	}
}
.color-row {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
}
.muted {
	color: #94a3b8;
	font-size: 12px;
}
.mono {
	font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
}
</style>
