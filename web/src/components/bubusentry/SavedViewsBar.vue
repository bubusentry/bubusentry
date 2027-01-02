<script setup lang="ts">
import { computed, onActivated, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { Close, Edit, Plus, StarFilled } from '@element-plus/icons-vue';
import {
	savedViewApi,
	type SavedFilterViewItem,
	type SavedViewPageType,
	type SavedViewScope,
} from '/@/api/bubusentry/workspace';
import { useWorkspaceStore } from '/@/stores/workspace';

const props = defineProps<{
	pageType: SavedViewPageType;
	canManageWorkspace: boolean;
	currentFilters: Record<string, any>;
	activeViewId: number | null;
}>();

const emit = defineEmits<{
	(e: 'apply', filters: Record<string, any>, view: SavedFilterViewItem): void;
	(e: 'clear'): void;
	(e: 'update:activeViewId', id: number | null): void;
}>();

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();

const loading = ref(false);
const views = ref<SavedFilterViewItem[]>([]);
const dialogVisible = ref(false);
const saving = ref(false);
const editingView = ref<SavedFilterViewItem | null>(null);

const form = reactive({
	name: '',
	scope: 'personal' as SavedViewScope,
	is_pinned: false,
	update_filters: false,
});

const CLICK_DBLCLICK_DELAY_MS = 220;

let fetchGen = 0;
let hasMountedOnce = false;
let pendingClickTimer: ReturnType<typeof setTimeout> | null = null;
let pendingClickViewId: number | null = null;
let recentPreApply: { viewId: number; at: number; filters: Record<string, any> } | null = null;
let editFiltersSnapshot: Record<string, any> | null = null;

const hasWorkspace = computed(() => Boolean(workspaceStore.activeWorkspaceId));

export interface SavedFilterChip {
	key: string;
	label: string;
}

function summarizeFilters(raw: Record<string, any> | null | undefined): SavedFilterChip[] {
	const f = raw && typeof raw === 'object' ? raw : {};
	const chips: SavedFilterChip[] = [];

	if (props.pageType === 'incidents') {
		const scope = String(f.scope || '').trim();
		if (scope && scope !== 'all') {
			const scopeMap: Record<string, string> = {
				mine: t('message.bubu.workbench.savedViews.scopeMine'),
				my_teams: t('message.bubu.workbench.savedViews.scopeMyTeams'),
				unclaimed: t('message.bubu.workbench.savedViews.scopeUnclaimed'),
			};
			chips.push({
				key: 'scope',
				label: `${t('message.bubu.workbench.savedViews.filterScope')}: ${scopeMap[scope] || scope}`,
			});
		}
		const st = String(f.status || '').trim();
		if (st && st !== 'triggered,acknowledged') {
			const statusMap: Record<string, string> = {
				all: t('message.bubu.workbench.savedViews.statusAll'),
				triggered: t('message.bubu.workbench.savedViews.statusTriggered'),
				acknowledged: t('message.bubu.workbench.savedViews.statusAcknowledged'),
				resolved: t('message.bubu.workbench.savedViews.statusResolved'),
			};
			chips.push({
				key: 'status',
				label: `${t('message.bubu.workbench.savedViews.filterStatus')}: ${statusMap[st] || st}`,
			});
		}
		if (String(f.severity || '').trim()) {
			chips.push({
				key: 'severity',
				label: `${t('message.bubu.workbench.savedViews.filterSeverity')}: ${String(f.severity).trim()}`,
			});
		}
		if (String(f.search || '').trim()) {
			chips.push({
				key: 'search',
				label: `${t('message.bubu.workbench.savedViews.filterSearch')}: ${String(f.search).trim()}`,
			});
		}
		if (f.only_warroom) {
			chips.push({ key: 'only_warroom', label: t('message.bubu.workbench.savedViews.filterWarroom') });
		}
		if (f.team) {
			chips.push({ key: 'team', label: `${t('message.bubu.workbench.savedViews.filterTeam')}: #${f.team}` });
		}
		if (f.assignee) {
			chips.push({ key: 'assignee', label: `${t('message.bubu.workbench.savedViews.filterAssignee')}: #${f.assignee}` });
		}
		return chips;
	}

	// alerts
	if (String(f.search || '').trim()) {
		chips.push({
			key: 'search',
			label: `${t('message.bubu.workbench.savedViews.filterSearch')}: ${String(f.search).trim()}`,
		});
	}
	if (String(f.host || '').trim()) {
		chips.push({
			key: 'host',
			label: `${t('message.bubu.workbench.savedViews.filterHost')}: ${String(f.host).trim()}`,
		});
	}
	if (Array.isArray(f.integration_ids) && f.integration_ids.length > 0) {
		chips.push({
			key: 'integration_ids',
			label: `${t('message.bubu.workbench.savedViews.filterSources')}: ${f.integration_ids.length}`,
		});
	}
	if (Array.isArray(f.severities) && f.severities.length > 0) {
		chips.push({
			key: 'severities',
			label: `${t('message.bubu.workbench.savedViews.filterSeverity')}: ${f.severities.join(', ')}`,
		});
	}
	if (Array.isArray(f.statuses) && f.statuses.length > 0) {
		const mapStatus = (s: string) => {
			if (s === 'firing') return t('message.bubu.workbench.savedViews.statusFiring');
			if (s === 'resolved') return t('message.bubu.workbench.savedViews.statusResolved');
			return s;
		};
		chips.push({
			key: 'statuses',
			label: `${t('message.bubu.workbench.savedViews.filterStatus')}: ${f.statuses.map(mapStatus).join(', ')}`,
		});
	}
	if (Array.isArray(f.handling_statuses) && f.handling_statuses.length > 0) {
		chips.push({
			key: 'handling_statuses',
			label: `${t('message.bubu.workbench.savedViews.filterHandling')}: ${f.handling_statuses.join(', ')}`,
		});
	}
	if (Array.isArray(f.labels) && f.labels.length > 0) {
		chips.push({
			key: 'labels',
			label: `${t('message.bubu.workbench.savedViews.filterLabels')}: ${f.labels.join(', ')}`,
		});
	}
	if (f.only_mine) chips.push({ key: 'only_mine', label: t('message.bubu.workbench.savedViews.filterOnlyMine') });
	if (f.show_silenced) chips.push({ key: 'show_silenced', label: t('message.bubu.workbench.savedViews.filterSilenced') });
	if (f.only_flapping) chips.push({ key: 'only_flapping', label: t('message.bubu.workbench.savedViews.filterFlapping') });
	if (f.show_closed) chips.push({ key: 'show_closed', label: t('message.bubu.workbench.savedViews.filterClosed') });
	if (f.starts_from || f.ends_at) {
		chips.push({ key: 'time_range', label: t('message.bubu.workbench.savedViews.filterTimeRange') });
	}
	return chips;
}

const currentFilterChips = computed(() => summarizeFilters(props.currentFilters));
const hasMeaningfulFilters = computed(() => currentFilterChips.value.length > 0);
const editingSavedChips = computed(() => summarizeFilters(editingView.value?.filters_json));
const editingReplacementChips = computed(() => summarizeFilters(editFiltersSnapshot || props.currentFilters));
const canOverwriteWithCurrent = computed(() => editingReplacementChips.value.length > 0);

function cancelPendingClick() {
	if (pendingClickTimer) {
		clearTimeout(pendingClickTimer);
		pendingClickTimer = null;
	}
	pendingClickViewId = null;
}

function resetWorkspaceState() {
	cancelPendingClick();
	fetchGen += 1;
	recentPreApply = null;
	editFiltersSnapshot = null;
	loading.value = false;
	views.value = [];
	dialogVisible.value = false;
	editingView.value = null;
	emit('update:activeViewId', null);
}

async function fetchViews() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) {
		resetWorkspaceState();
		return;
	}
	const myGen = ++fetchGen;
	loading.value = true;
	try {
		const list = await savedViewApi.list(props.pageType);
		if (myGen !== fetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
		views.value = Array.isArray(list) ? list : [];
	} catch {
		if (myGen !== fetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
		views.value = [];
	} finally {
		if (myGen === fetchGen && wsId === workspaceStore.activeWorkspaceId) {
			loading.value = false;
		}
	}
}

function applyOrToggleView(view: SavedFilterViewItem) {
	if (props.activeViewId === view.id) {
		recentPreApply = null;
		emit('update:activeViewId', null);
		emit('clear');
		return;
	}
	const now = Date.now();
	if (!recentPreApply || recentPreApply.viewId !== view.id || now - recentPreApply.at > 600) {
		recentPreApply = {
			viewId: view.id,
			at: now,
			filters: { ...(props.currentFilters || {}) },
		};
	}
	emit('update:activeViewId', view.id);
	emit('apply', view.filters_json || {}, view);
}

function handlePillClick(view: SavedFilterViewItem, ev?: MouseEvent) {
	// Second click of a native browser dblclick sequence should never trigger a duplicate apply
	if (ev && ev.detail >= 2) {
		cancelPendingClick();
		return;
	}
	if (!view.can_edit) {
		applyOrToggleView(view);
		return;
	}
	// Defer editable-pill single click briefly so double-click opens edit cleanly with zero wasted list requests
	cancelPendingClick();
	pendingClickViewId = view.id;
	pendingClickTimer = setTimeout(() => {
		const stillSame = pendingClickViewId === view.id;
		pendingClickTimer = null;
		pendingClickViewId = null;
		if (stillSame) applyOrToggleView(view);
	}, CLICK_DBLCLICK_DELAY_MS);
}

function handlePillDblClick(view: SavedFilterViewItem) {
	cancelPendingClick();
	openEdit(view);
}

function openCreate() {
	if (!hasWorkspace.value) return;
	if (!hasMeaningfulFilters.value) {
		ElMessage.warning(t('message.bubu.workbench.savedViews.emptyFilterHint'));
		return;
	}
	editingView.value = null;
	editFiltersSnapshot = null;
	form.name = '';
	form.scope = 'personal';
	form.is_pinned = false;
	form.update_filters = false;
	dialogVisible.value = true;
}

function openEdit(view: SavedFilterViewItem) {
	cancelPendingClick();
	if (!view.can_edit) return;
	if (recentPreApply && recentPreApply.viewId === view.id && Date.now() - recentPreApply.at <= 600) {
		editFiltersSnapshot = { ...recentPreApply.filters };
	} else {
		editFiltersSnapshot = { ...(props.currentFilters || {}) };
	}
	recentPreApply = null;
	editingView.value = view;
	form.name = view.name;
	form.scope = view.scope;
	form.is_pinned = Boolean(view.is_pinned);
	form.update_filters = false;
	dialogVisible.value = true;
}

async function submitDialog() {
	const name = form.name.trim();
	if (!name) {
		ElMessage.warning(t('message.bubu.workbench.savedViews.nameRequired'));
		return;
	}
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	const myGen = fetchGen;
	saving.value = true;
	try {
		if (editingView.value) {
			const payload: Record<string, any> = {
				name,
				is_pinned: form.is_pinned,
			};
			if (props.canManageWorkspace) {
				payload.scope = form.scope;
			}
			if (form.update_filters) {
				const replacement = { ...(editFiltersSnapshot || props.currentFilters) };
				if (summarizeFilters(replacement).length === 0) {
					ElMessage.warning(t('message.bubu.workbench.savedViews.updateFiltersEmptyHint'));
					return;
				}
				payload.filters_json = replacement;
			}
			const updated = await savedViewApi.update(editingView.value.id, payload);
			if (myGen !== fetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
			if (form.update_filters && props.activeViewId === editingView.value.id && payload.filters_json) {
				emit('apply', payload.filters_json, updated || editingView.value);
			}
			editFiltersSnapshot = null;
			ElMessage.success(t('message.bubu.workbench.savedViews.savedUpdated'));
		} else {
			if (!hasMeaningfulFilters.value) {
				ElMessage.warning(t('message.bubu.workbench.savedViews.emptyFilterHint'));
				return;
			}
			const targetScope: SavedViewScope = props.canManageWorkspace ? form.scope : 'personal';
			const created = await savedViewApi.create({
				page_type: props.pageType,
				scope: targetScope,
				name,
				filters_json: { ...props.currentFilters },
				is_pinned: form.is_pinned,
			});
			if (myGen !== fetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
			emit('update:activeViewId', created.id);
			ElMessage.success(t('message.bubu.workbench.savedViews.savedCreated'));
		}
		dialogVisible.value = false;
		await fetchViews();
	} finally {
		saving.value = false;
	}
}

async function handleDeleteView(target: SavedFilterViewItem) {
	cancelPendingClick();
	if (!target || !target.can_edit) return;
	await ElMessageBox.confirm(
		t('message.bubu.workbench.savedViews.deleteConfirm', { name: target.name }),
		t('message.bubu.workbench.savedViews.deleteTitle'),
		{ type: 'warning' }
	);
	const wsId = workspaceStore.activeWorkspaceId;
	const myGen = fetchGen;
	await savedViewApi.remove(target.id);
	if (myGen !== fetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
	if (props.activeViewId === target.id) {
		emit('update:activeViewId', null);
		emit('clear');
	}
	if (editingView.value?.id === target.id) {
		dialogVisible.value = false;
		editingView.value = null;
	}
	ElMessage.success(t('message.bubu.workbench.savedViews.deleted'));
	await fetchViews();
}

async function handleDeleteEditing() {
	if (!editingView.value) return;
	await handleDeleteView(editingView.value);
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		resetWorkspaceState();
		if (wsId) fetchViews();
	},
	{ flush: 'sync' }
);

onMounted(() => {
	hasMountedOnce = true;
	if (workspaceStore.activeWorkspaceId) {
		fetchViews();
	}
});

onActivated(() => {
	if (hasMountedOnce && workspaceStore.activeWorkspaceId) {
		fetchViews();
	}
});

onBeforeUnmount(() => {
	cancelPendingClick();
});

defineExpose({
	fetchViews,
	resetWorkspaceState,
	openCreate,
	openEdit,
	handlePillClick,
	handlePillDblClick,
	handleDeleteView,
	hasMeaningfulFilters,
	summarizeFilters,
	views,
});
</script>

<template>
	<div v-if="hasWorkspace" class="saved-views-bar">
		<span class="sv-label">{{ t('message.bubu.workbench.savedViews.barLabel') }}</span>
		<div class="sv-pills">
			<div
				v-for="view in views"
				:key="view.id"
				class="sv-pill"
				:class="{ active: activeViewId === view.id, editable: view.can_edit }"
			>
				<button
					type="button"
					class="sv-pill-main"
					:title="
						activeViewId === view.id
							? t('message.bubu.workbench.savedViews.activeClickHint')
							: view.can_edit
								? t('message.bubu.workbench.savedViews.dblclickHint')
								: view.name
					"
					@click="handlePillClick(view, $event)"
					@dblclick.stop="handlePillDblClick(view)"
				>
					<el-icon v-if="view.is_pinned" class="sv-pin"><StarFilled /></el-icon>
					<span class="sv-scope-tag" :class="view.scope === 'workspace' ? 'is-ws' : 'is-personal'">
						{{
							view.scope === 'workspace'
								? t('message.bubu.workbench.savedViews.workspaceBadge')
								: t('message.bubu.workbench.savedViews.personalBadge')
						}}
					</span>
					<span class="sv-name">{{ view.name }}</span>
				</button>
				<span v-if="view.can_edit" class="sv-pill-actions">
					<button
						type="button"
						class="sv-icon-btn"
						:title="t('message.bubu.domain.actions.edit')"
						:aria-label="t('message.bubu.domain.actions.edit')"
						@click.stop="openEdit(view)"
					>
						<el-icon><Edit /></el-icon>
					</button>
					<button
						type="button"
						class="sv-icon-btn is-danger"
						:title="t('message.bubu.domain.actions.delete')"
						:aria-label="t('message.bubu.domain.actions.delete')"
						@click.stop="handleDeleteView(view)"
					>
						<el-icon><Close /></el-icon>
					</button>
				</span>
			</div>
			<el-tooltip
				:disabled="hasMeaningfulFilters"
				:content="t('message.bubu.workbench.savedViews.emptyFilterHint')"
				placement="top"
			>
				<span>
					<el-button
						size="small"
						text
						type="primary"
						class="sv-add-btn"
						:loading="loading"
						:disabled="!hasMeaningfulFilters"
						@click="openCreate"
					>
						<el-icon style="margin-right: 2px"><Plus /></el-icon>
						{{ t('message.bubu.workbench.savedViews.saveBtn') }}
					</el-button>
				</span>
			</el-tooltip>
		</div>

		<el-dialog
			v-model="dialogVisible"
			:title="
				editingView
					? t('message.bubu.workbench.savedViews.editTitle')
					: t('message.bubu.workbench.savedViews.createTitle')
			"
			width="480px"
			destroy-on-close
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.workbench.savedViews.fieldName')" required>
					<el-input
						v-model="form.name"
						maxlength="64"
						show-word-limit
						:placeholder="t('message.bubu.workbench.savedViews.namePlaceholder')"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.workbench.savedViews.fieldScope')">
					<el-radio-group v-model="form.scope">
						<el-radio value="personal">
							{{ t('message.bubu.workbench.savedViews.scopePersonal') }}
						</el-radio>
						<el-radio v-if="canManageWorkspace" value="workspace">
							{{ t('message.bubu.workbench.savedViews.scopeWorkspace') }}
						</el-radio>
					</el-radio-group>
					<div class="sv-help">{{ t('message.bubu.workbench.savedViews.scopeHelpViewer') }}</div>
				</el-form-item>
				<el-form-item
					:label="
						editingView
							? t('message.bubu.workbench.savedViews.savedFiltersLabel')
							: t('message.bubu.workbench.savedViews.currentFiltersLabel')
					"
				>
					<div class="sv-filter-preview">
						<template v-if="(editingView ? editingSavedChips : currentFilterChips).length > 0">
							<el-tag
								v-for="chip in editingView ? editingSavedChips : currentFilterChips"
								:key="chip.key"
								size="small"
								type="info"
								effect="plain"
							>
								{{ chip.label }}
							</el-tag>
						</template>
						<span v-else class="sv-empty-chip">
							{{ t('message.bubu.workbench.savedViews.noCriteriaTag') }}
						</span>
					</div>
				</el-form-item>
				<el-form-item>
					<el-checkbox v-model="form.is_pinned">
						{{ t('message.bubu.workbench.savedViews.fieldPinned') }}
					</el-checkbox>
				</el-form-item>
				<el-form-item v-if="editingView">
					<el-checkbox v-model="form.update_filters" :disabled="!canOverwriteWithCurrent">
						{{ t('message.bubu.workbench.savedViews.fieldUpdateFilters') }}
					</el-checkbox>
					<div v-if="!canOverwriteWithCurrent" class="sv-help">
						{{ t('message.bubu.workbench.savedViews.updateFiltersEmptyHint') }}
					</div>
					<div v-else-if="form.update_filters" class="sv-filter-preview" style="margin-top: 6px">
						<el-tag
							v-for="chip in editingReplacementChips"
							:key="chip.key"
							size="small"
							type="primary"
							effect="plain"
						>
							{{ chip.label }}
						</el-tag>
					</div>
				</el-form-item>
			</el-form>
			<template #footer>
				<div class="sv-dialog-footer">
					<el-button v-if="editingView && editingView.can_edit" type="danger" plain @click="handleDeleteEditing">
						{{ t('message.bubu.workbench.savedViews.deleteBtn') }}
					</el-button>
					<div class="sv-footer-right">
						<el-button @click="dialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
						<el-button type="primary" :loading="saving" @click="submitDialog">
							{{ t('message.bubu.domain.actions.save') }}
						</el-button>
					</div>
				</div>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.saved-views-bar {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	padding: 4px 10px;
	border-radius: 8px;
	background: var(--ah-surface, var(--el-bg-color));
	border: 1px solid var(--ah-border, var(--el-border-color-lighter));
}
.sv-label {
	font-size: 12px;
	font-weight: 600;
	color: var(--el-text-color-secondary);
	flex-shrink: 0;
}
.sv-pills {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
	flex: 1;
	min-width: 0;
}
.sv-pill {
	display: inline-flex;
	align-items: center;
	gap: 2px;
	padding: 2px 6px 2px 8px;
	border-radius: 999px;
	border: 1px solid var(--el-border-color-light);
	background: var(--el-fill-color-blank);
	color: var(--el-text-color-regular);
	font-size: 12px;
	transition: all 0.14s ease;
	&:hover {
		border-color: var(--el-color-primary-light-5);
		.sv-pill-actions {
			opacity: 1;
		}
	}
	&.active {
		border-color: var(--el-color-primary);
		background: var(--el-color-primary-light-9);
		color: var(--el-color-primary);
		font-weight: 600;
		.sv-pill-actions {
			opacity: 1;
		}
	}
}
.sv-pill-main {
	display: inline-flex;
	align-items: center;
	gap: 5px;
	padding: 1px 2px;
	border: none;
	background: transparent;
	color: inherit;
	font: inherit;
	cursor: pointer;
}
.sv-pill-actions {
	display: inline-flex;
	align-items: center;
	gap: 1px;
	margin-left: 2px;
	padding-left: 4px;
	border-left: 1px solid var(--el-border-color-lighter);
	opacity: 0.68;
	transition: opacity 0.14s ease;
}
.sv-icon-btn {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	width: 18px;
	height: 18px;
	padding: 0;
	border: none;
	border-radius: 50%;
	background: transparent;
	color: var(--el-text-color-secondary);
	font-size: 11px;
	cursor: pointer;
	transition: background-color 0.14s ease, color 0.14s ease;
	&:hover {
		background: var(--el-fill-color);
		color: var(--el-color-primary);
	}
	&.is-danger:hover {
		background: var(--el-color-danger-light-9);
		color: var(--el-color-danger);
	}
}
.sv-pin {
	font-size: 12px;
	color: var(--el-color-warning);
}
.sv-scope-tag {
	font-size: 10.5px;
	padding: 0 5px;
	border-radius: 4px;
	line-height: 16px;
	&.is-ws {
		background: var(--el-color-primary-light-8);
		color: var(--el-color-primary);
	}
	&.is-personal {
		background: var(--el-fill-color);
		color: var(--el-text-color-secondary);
	}
}
.sv-name {
	max-width: 180px;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.sv-add-btn {
	padding: 2px 6px;
}
.sv-filter-preview {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
	width: 100%;
	padding: 8px 10px;
	border-radius: 6px;
	border: 1px solid var(--el-border-color-lighter);
	background: var(--el-fill-color-lighter);
}
.sv-empty-chip {
	font-size: 12px;
	color: var(--el-text-color-secondary);
}
.sv-help {
	font-size: 12px;
	color: var(--el-text-color-secondary);
	margin-top: 4px;
	line-height: 1.4;
}
.sv-dialog-footer {
	display: flex;
	align-items: center;
	justify-content: space-between;
	width: 100%;
}
.sv-footer-right {
	display: inline-flex;
	gap: 8px;
	margin-left: auto;
}
</style>
