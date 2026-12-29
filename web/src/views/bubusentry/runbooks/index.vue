<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { aiopsApi, type RunbookItem } from '/@/api/bubusentry/aiops';
import type { MatcherItem } from '/@/api/bubusentry/alert';
import MatcherEditor from '/@/components/bubusentry/MatcherEditor.vue';
import MarkdownEditor from '/@/components/bubusentry/MarkdownEditor.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { formatDateTime } from '/@/utils/bubusentryFormat';

const { t } = useI18n();

const workspaceStore = useWorkspaceStore();
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);

const loading = ref(false);
const rows = ref<RunbookItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const filters = reactive({
	category: '',
	search: '',
});

const dialogVisible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);

const form = reactive({
	title: '',
	description: '',
	category: '',
	priority: 100,
	is_active: true,
	external_url: '',
	matchers: [] as MatcherItem[],
	content_markdown: '',
});

const categories = computed(() => [
	t('message.bubu.runbooks.categories.app'),
	t('message.bubu.runbooks.categories.dbCache'),
	t('message.bubu.runbooks.categories.k8s'),
	t('message.bubu.runbooks.categories.network'),
	t('message.bubu.runbooks.categories.hostDisk'),
	t('message.bubu.runbooks.categories.securityMiddleware'),
	t('message.bubu.runbooks.categories.generalSop'),
]);

const formatTime = (val?: string | null) => formatDateTime(val);

async function fetchList(resetPage = false) {
	if (resetPage) page.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: page.value, page_size: pageSize.value };
		if (filters.category) params.category = filters.category;
		if (filters.search.trim()) params.search = filters.search.trim();
		const res = await aiopsApi.listRunbooks(params);
		rows.value = res.results || [];
		total.value = res.count || 0;
	} finally {
		loading.value = false;
	}
}

function openCreate() {
	editingId.value = null;
	form.title = '';
	form.description = '';
	form.category = '';
	form.priority = 100;
	form.is_active = true;
	form.external_url = '';
	form.matchers = [];
	form.content_markdown = '';
	dialogVisible.value = true;
}

function openEdit(row: RunbookItem) {
	if (!canHandle.value) return;
	editingId.value = row.id;
	form.title = row.title;
	form.description = row.description || '';
	form.category = row.category || '';
	form.priority = row.priority ?? 100;
	form.is_active = row.is_active;
	form.external_url = row.external_url || '';
	form.matchers = (row.matchers || []).map((m) => ({ ...m }));
	form.content_markdown = row.content_markdown || '';
	dialogVisible.value = true;
}

async function submitForm() {
	if (!form.title.trim()) {
		ElMessage.warning(t('message.bubu.runbooks.titleRequired'));
		return;
	}
	saving.value = true;
	try {
		const cleanMatchers = (form.matchers || []).filter((m) => m.key && (m.value !== undefined && String(m.value).trim() !== ''));
		const payload: Partial<RunbookItem> = {
			title: form.title.trim(),
			description: form.description.trim(),
			category: form.category.trim(),
			priority: form.priority,
			is_active: form.is_active,
			external_url: form.external_url.trim(),
			matchers: cleanMatchers,
			content_markdown: form.content_markdown,
		};
		if (editingId.value) {
			await aiopsApi.updateRunbook(editingId.value, payload);
			ElMessage.success(t('message.bubu.runbooks.updateSuccess'));
		} else {
			await aiopsApi.createRunbook(payload);
			ElMessage.success(t('message.bubu.runbooks.createSuccess'));
		}
		dialogVisible.value = false;
		await fetchList();
	} finally {
		saving.value = false;
	}
}

async function toggleActive(row: RunbookItem) {
	await aiopsApi.updateRunbook(row.id, { is_active: row.is_active });
	ElMessage.success(
		row.is_active ? t('message.bubu.runbooks.enabledSuccess') : t('message.bubu.runbooks.disabledSuccess')
	);
}

async function handleDelete(row: RunbookItem) {
	await ElMessageBox.confirm(
		t('message.bubu.runbooks.deleteConfirm', { title: row.title }),
		t('message.bubu.domain.feedback.confirmDeleteTitle'),
		{ type: 'warning' }
	);
	await aiopsApi.removeRunbook(row.id);
	ElMessage.success(t('message.bubu.runbooks.deleteSuccess'));
	await fetchList();
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		if (wsId) fetchList(true);
	}
);

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	if (workspaceStore.activeWorkspaceId) await fetchList();
});
</script>

<template>
	<div class="rb-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.runbooks.pageTitle') }}</h2>
				<p class="page-sub">
					{{ t('message.bubu.runbooks.pageDesc') }}
				</p>
			</div>
			<div class="head-actions">
				<el-button v-if="canHandle" type="primary" @click="openCreate">{{ t('message.bubu.runbooks.createBtn') }}</el-button>
			</div>
		</header>

		<section class="panel">
			<div class="filter-bar">
				<el-select v-model="filters.category" clearable :placeholder="t('message.bubu.runbooks.filterCategoryPlaceholder')" style="width: 150px" @change="fetchList(true)">
					<el-option v-for="c in categories" :key="c" :label="c" :value="c" />
				</el-select>
				<TableSearchInput
					v-model="filters.search"
					:placeholder="t('message.bubu.runbooks.searchPlaceholder')"
					width="280px"
					@search="fetchList(true)"
				/>
				<el-button @click="fetchList()">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
				<span class="hint-tip">{{ t('message.bubu.runbooks.dblclickTip') }}</span>
			</div>

			<el-table
				v-loading="loading"
				:data="rows"
				stripe
				style="width: 100%"
				:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
				@row-dblclick="(row: RunbookItem) => openEdit(row)"
			>
				<el-table-column prop="priority" :label="t('message.bubu.runbooks.colPriority')" width="84" align="center" />
				<el-table-column :label="t('message.bubu.runbooks.colTitle')" min-width="240">
					<template #default="{ row }">
						<div class="rb-title-row">
							<span class="rb-title">{{ row.title }}</span>
							<a v-if="row.external_url" :href="row.external_url" target="_blank" rel="noreferrer" class="ext-link" @click.stop>
								{{ t('message.bubu.runbooks.externalDocLink') }}
							</a>
						</div>
						<div v-if="row.description" class="rb-desc">{{ row.description }}</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.runbooks.colCategory')" width="125">
					<template #default="{ row }">
						<el-tag v-if="row.category" size="small" effect="plain">{{ row.category }}</el-tag>
						<span v-else class="muted">—</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.runbooks.colMatchers')" min-width="220">
					<template #default="{ row }">
						<div class="matcher-chips">
							<el-tag v-if="!row.matchers || row.matchers.length === 0" size="small" type="info" effect="plain">
								{{ t('message.bubu.runbooks.globalUniversalTag') }}
							</el-tag>
							<el-tag v-for="(m, idx) in (row.matchers || []).slice(0, 4)" :key="idx" size="small" effect="light" class="mono">
								{{ m.key }} {{ m.op }} {{ m.value }}
							</el-tag>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.runbooks.colEnabled')" width="84" align="center">
					<template #default="{ row }">
						<el-switch v-model="row.is_active" :disabled="!canHandle" @click.stop @change="toggleActive(row)" />
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.runbooks.colUpdatedAt')" width="172">
					<template #default="{ row }">
						<span class="mono">{{ formatTime(row.updated_at) }}</span>
					</template>
				</el-table-column>
				<el-table-column v-if="canHandle" :label="t('message.bubu.runbooks.colActions')" width="130" fixed="right">
					<template #default="{ row }">
						<el-button link type="primary" @click.stop="openEdit(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
						<el-button link type="danger" @click.stop="handleDelete(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
					</template>
				</el-table-column>
			</el-table>

			<PaginationBar v-model:page="page" v-model:page-size="pageSize" :total="total" @change="fetchList()" />
		</section>

		<el-dialog
			v-model="dialogVisible"
			:title="editingId ? t('message.bubu.runbooks.dialogEditTitle') : t('message.bubu.runbooks.dialogCreateTitle')"
			width="740px"
			destroy-on-close
		>
			<el-form label-position="top">
				<el-row :gutter="12">
					<el-col :span="14">
						<el-form-item :label="t('message.bubu.runbooks.fieldTitle')" required>
							<el-input v-model="form.title" :placeholder="t('message.bubu.runbooks.fieldTitlePlaceholder')" />
						</el-form-item>
					</el-col>
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.runbooks.fieldCategory')">
							<el-select
								v-model="form.category"
								filterable
								allow-create
								clearable
								:placeholder="t('message.bubu.runbooks.fieldCategoryPlaceholder')"
								style="width: 100%"
							>
								<el-option v-for="c in categories" :key="c" :label="c" :value="c" />
							</el-select>
						</el-form-item>
					</el-col>
					<el-col :span="4">
						<el-form-item :label="t('message.bubu.runbooks.fieldPriority')">
							<el-input-number v-model="form.priority" :min="1" :max="999" style="width: 100%" />
						</el-form-item>
					</el-col>
				</el-row>
				<el-row :gutter="12">
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.runbooks.fieldDescription')">
							<el-input v-model="form.description" :placeholder="t('message.bubu.runbooks.fieldDescriptionPlaceholder')" />
						</el-form-item>
					</el-col>
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.runbooks.fieldExternalUrl')">
							<el-input v-model="form.external_url" :placeholder="t('message.bubu.runbooks.fieldExternalUrlPlaceholder')" />
							<div class="field-help">{{ t('message.bubu.runbooks.fieldExternalUrlHelp') }}</div>
						</el-form-item>
					</el-col>
				</el-row>
				<el-form-item :label="t('message.bubu.runbooks.fieldMatchers')">
					<MatcherEditor v-model="form.matchers" />
					<div class="field-help">{{ t('message.bubu.runbooks.fieldMatchersHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.runbooks.fieldContent')">
					<MarkdownEditor
						v-model="form.content_markdown"
						mode="full"
						:rows="10"
						:placeholder="t('message.bubu.runbooks.fieldContentPlaceholder')"
					/>
					<div class="field-help">{{ t('message.bubu.runbooks.fieldContentHelp') }}</div>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="dialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="saving" @click="submitForm">{{ t('message.bubu.domain.actions.save') }}</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped>
.rb-page {
	padding: 16px 20px;
	display: flex;
	flex-direction: column;
	gap: 14px;
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	gap: 16px;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.page-sub {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #64748b);
}
.panel {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	padding: 14px 16px;
}
.filter-bar {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.hint-tip {
	margin-left: auto;
	font-size: 12px;
	color: #94a3b8;
}
.rb-title-row {
	display: flex;
	align-items: center;
	gap: 8px;
}
.rb-title {
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.rb-desc {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 2px;
}
.ext-link {
	font-size: 12px;
	color: #2563eb;
	text-decoration: none;
}
.matcher-chips {
	display: flex;
	gap: 6px;
	flex-wrap: wrap;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.muted {
	color: #94a3b8;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
