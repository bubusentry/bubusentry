<script setup lang="ts">
import { computed, onActivated, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { Plus, StarFilled } from '@element-plus/icons-vue';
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

let fetchGen = 0;
let hasMountedOnce = false;
let recentPreApply: { viewId: number; at: number; filters: Record<string, any> } | null = null;
let editFiltersSnapshot: Record<string, any> | null = null;

const hasWorkspace = computed(() => Boolean(workspaceStore.activeWorkspaceId));

function resetWorkspaceState() {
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

function handleApply(view: SavedFilterViewItem) {
	const now = Date.now();
	// Preserve pre-click filters across the two click events that precede dblclick edit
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

function openCreate() {
	if (!hasWorkspace.value) return;
	editingView.value = null;
	editFiltersSnapshot = null;
	form.name = '';
	form.scope = 'personal';
	form.is_pinned = false;
	form.update_filters = false;
	dialogVisible.value = true;
}

function openEdit(view: SavedFilterViewItem) {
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
				payload.filters_json = { ...(editFiltersSnapshot || props.currentFilters) };
			}
			const updated = await savedViewApi.update(editingView.value.id, payload);
			if (myGen !== fetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
			if (form.update_filters && props.activeViewId === editingView.value.id && payload.filters_json) {
				emit('apply', payload.filters_json, updated || editingView.value);
			}
			editFiltersSnapshot = null;
			ElMessage.success(t('message.bubu.workbench.savedViews.savedUpdated'));
		} else {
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

async function handleDeleteEditing() {
	const target = editingView.value;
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
	}
	dialogVisible.value = false;
	ElMessage.success(t('message.bubu.workbench.savedViews.deleted'));
	await fetchViews();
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

defineExpose({ fetchViews, resetWorkspaceState, openCreate, openEdit, views });
</script>

<template>
	<div v-if="hasWorkspace" class="saved-views-bar">
		<span class="sv-label">{{ t('message.bubu.workbench.savedViews.barLabel') }}</span>
		<div class="sv-pills">
			<button
				v-for="view in views"
				:key="view.id"
				type="button"
				class="sv-pill"
				:class="{ active: activeViewId === view.id, editable: view.can_edit }"
				:title="view.can_edit ? t('message.bubu.workbench.savedViews.dblclickHint') : view.name"
				@click="handleApply(view)"
				@dblclick.stop="openEdit(view)"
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
			<el-button size="small" text type="primary" class="sv-add-btn" :loading="loading" @click="openCreate">
				<el-icon style="margin-right: 2px"><Plus /></el-icon>
				{{ t('message.bubu.workbench.savedViews.saveBtn') }}
			</el-button>
		</div>

		<el-dialog
			v-model="dialogVisible"
			:title="
				editingView
					? t('message.bubu.workbench.savedViews.editTitle')
					: t('message.bubu.workbench.savedViews.createTitle')
			"
			width="460px"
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
				<el-form-item>
					<el-checkbox v-model="form.is_pinned">
						{{ t('message.bubu.workbench.savedViews.fieldPinned') }}
					</el-checkbox>
				</el-form-item>
				<el-form-item v-if="editingView">
					<el-checkbox v-model="form.update_filters">
						{{ t('message.bubu.workbench.savedViews.fieldUpdateFilters') }}
					</el-checkbox>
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
	gap: 5px;
	padding: 3px 9px;
	border-radius: 999px;
	border: 1px solid var(--el-border-color-light);
	background: var(--el-fill-color-blank);
	color: var(--el-text-color-regular);
	font-size: 12px;
	cursor: pointer;
	transition: all 0.14s ease;
	&:hover {
		border-color: var(--el-color-primary-light-5);
		color: var(--el-color-primary);
	}
	&.active {
		border-color: var(--el-color-primary);
		background: var(--el-color-primary-light-9);
		color: var(--el-color-primary);
		font-weight: 600;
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
