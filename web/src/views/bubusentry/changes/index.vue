<script setup lang="ts">
import { computed, onDeactivated, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	changeEventApi,
	type ChangeEventItem,
	type ChangeEventStatus,
	type ChangeEventType,
} from '/@/api/bubusentry/insights';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { formatDateTime } from '/@/utils/bubusentryFormat';
import ChangeFormDialog from './ChangeFormDialog.vue';
import ChangeWebhookSnippetDialog from './ChangeWebhookSnippetDialog.vue';

const { t } = useI18n();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);
const defaultOperator = computed(
	() => workspaceStore.currentUser?.name || workspaceStore.currentUser?.username || ''
);

const loading = ref(false);
const rows = ref<ChangeEventItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);

const filters = reactive({
	change_type: '',
	status: '',
	since_hours: '',
	search: '',
});

const formDialogRef = ref<InstanceType<typeof ChangeFormDialog> | null>(null);
const snippetDialogRef = ref<InstanceType<typeof ChangeWebhookSnippetDialog> | null>(null);

let workspaceScopeGen = 0;
let fetchGen = 0;

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === workspaceStore.activeWorkspaceId && reqScopeGen === workspaceScopeGen;
}

function invalidateWorkspaceState() {
	workspaceScopeGen += 1;
	fetchGen += 1;
	loading.value = false;
	rows.value = [];
	total.value = 0;
	page.value = 1;
	formDialogRef.value?.resetWorkspaceState?.();
	snippetDialogRef.value?.close?.();
}

const typeOptions = computed<Array<{ value: ChangeEventType; label: string; color: string }>>(() => [
	{ value: 'deploy', label: t('message.bubu.changes.typeDeploy'), color: '#2563EB' },
	{ value: 'config', label: t('message.bubu.changes.typeConfig'), color: '#7C3AED' },
	{ value: 'db', label: t('message.bubu.changes.typeDb'), color: '#D97706' },
	{ value: 'infra', label: t('message.bubu.changes.typeInfra'), color: '#0891B2' },
	{ value: 'rollback', label: t('message.bubu.changes.typeRollback'), color: '#DC2626' },
	{ value: 'feature_flag', label: t('message.bubu.changes.typeFeatureFlag'), color: '#059669' },
	{ value: 'other', label: t('message.bubu.changes.typeOther'), color: '#64748B' },
]);

const statusMeta = computed<
	Record<ChangeEventStatus, { label: string; type: 'primary' | 'success' | 'danger' | 'warning' }>
>(() => ({
	in_progress: { label: t('message.bubu.changes.statusInProgress'), type: 'primary' },
	succeeded: { label: t('message.bubu.changes.statusSucceeded'), type: 'success' },
	failed: { label: t('message.bubu.changes.statusFailed'), type: 'danger' },
	rolled_back: { label: t('message.bubu.changes.statusRolledBack'), type: 'warning' },
}));

function typeColor(typeCode: string): string {
	return typeOptions.value.find((x) => x.value === typeCode)?.color || '#64748B';
}

function typeLabel(typeCode: string, fallback?: string): string {
	return typeOptions.value.find((x) => x.value === typeCode)?.label || fallback || typeCode;
}

function statusLabel(statusCode: string, fallback?: string): string {
	return statusMeta.value[statusCode as ChangeEventStatus]?.label || fallback || statusCode;
}

const formatTime = (val?: string | null) => formatDateTime(val);

async function fetchList(resetPage = false) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScopeGen = workspaceScopeGen;
	if (resetPage) page.value = 1;
	fetchGen += 1;
	const myFetch = fetchGen;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: page.value, page_size: pageSize.value };
		if (filters.change_type) params.change_type = filters.change_type;
		if (filters.status) params.status = filters.status;
		if (filters.since_hours) params.since_hours = filters.since_hours;
		if (filters.search.trim()) params.search = filters.search.trim();
		const res = await changeEventApi.list(params);
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== fetchGen) return;
		rows.value = res.results || [];
		total.value = res.count || 0;
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === fetchGen) {
			loading.value = false;
		}
	}
}

async function handleDelete(row: ChangeEventItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canHandle.value) return;
	const reqScopeGen = workspaceScopeGen;
	await ElMessageBox.confirm(
		t('message.bubu.changes.deleteConfirm', { title: row.title }),
		t('message.bubu.domain.feedback.confirmDeleteTitle'),
		{ type: 'warning' }
	);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await changeEventApi.remove(row.id);
	if (isScopeValid(reqWsId, reqScopeGen)) {
		ElMessage.success(t('message.bubu.changes.deletedMsg'));
		await fetchList();
	}
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		invalidateWorkspaceState();
		if (wsId) fetchList(true);
	}
);

onDeactivated(() => {
	formDialogRef.value?.close?.();
	snippetDialogRef.value?.close?.();
});

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	if (workspaceStore.activeWorkspaceId) {
		await fetchList();
	}
});
</script>

<template>
	<div class="changes-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.changes.pageTitle') }}</h2>
				<p class="page-sub">
					{{ t('message.bubu.changes.pageSub') }}
				</p>
			</div>
			<div class="head-actions">
				<el-button plain @click="snippetDialogRef?.open()">{{ t('message.bubu.changes.openApiGuideBtn') }}</el-button>
				<el-button
					v-if="canConfigure"
					plain
					@click="router.push({ path: '/bubusentry/aiops/config', query: { tab: 'correlation' } })"
				>
					{{ t('message.bubu.changes.correlationSettingsBtn') }}
				</el-button>
				<el-button v-if="canHandle" type="primary" @click="formDialogRef?.openCreate()">
					{{ t('message.bubu.changes.recordChangeBtn') }}
				</el-button>
			</div>
		</header>

		<section class="panel">
			<div class="filter-bar">
				<el-select
					v-model="filters.change_type"
					clearable
					:placeholder="t('message.bubu.changes.filterTypePlaceholder')"
					style="width: 140px"
					@change="fetchList(true)"
				>
					<el-option v-for="opt in typeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
				</el-select>
				<el-select
					v-model="filters.status"
					clearable
					:placeholder="t('message.bubu.changes.filterStatusPlaceholder')"
					style="width: 120px"
					@change="fetchList(true)"
				>
					<el-option :label="t('message.bubu.changes.statusSucceeded')" value="succeeded" />
					<el-option :label="t('message.bubu.changes.statusInProgress')" value="in_progress" />
					<el-option :label="t('message.bubu.changes.statusFailed')" value="failed" />
					<el-option :label="t('message.bubu.changes.statusRolledBack')" value="rolled_back" />
				</el-select>
				<el-select
					v-model="filters.since_hours"
					clearable
					:placeholder="t('message.bubu.changes.filterRangePlaceholder')"
					style="width: 135px"
					@change="fetchList(true)"
				>
					<el-option :label="t('message.bubu.changes.rangeLast24h')" value="24" />
					<el-option :label="t('message.bubu.changes.rangeLast7d')" value="168" />
					<el-option :label="t('message.bubu.changes.rangeLast30d')" value="720" />
				</el-select>
				<TableSearchInput
					v-model="filters.search"
					:placeholder="t('message.bubu.changes.searchPlaceholder')"
					width="280px"
					@search="fetchList(true)"
				/>
				<el-button @click="fetchList()">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
				<span class="hint-tip">{{ t('message.bubu.changes.dblClickHint') }}</span>
			</div>

			<el-table
				v-loading="loading"
				:data="rows"
				stripe
				style="width: 100%"
				:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
				@row-dblclick="(row: ChangeEventItem) => formDialogRef?.openEdit(row)"
			>
				<el-table-column :label="t('message.bubu.changes.colOccurredAt')" width="172">
					<template #default="{ row }">
						<span class="mono" style="white-space: nowrap">{{ formatTime(row.occurred_at) }}</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.changes.colType')" width="148">
					<template #default="{ row }">
						<span
							class="type-pill"
							style="white-space: nowrap"
							:style="{
								backgroundColor: `${typeColor(row.change_type)}18`,
								color: typeColor(row.change_type),
								borderColor: `${typeColor(row.change_type)}40`,
							}"
						>
							{{ typeLabel(row.change_type, row.change_type_label) }}
						</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.changes.colTitleSummary')" min-width="250">
					<template #default="{ row }">
						<div class="title-cell">
							<span class="chg-title">{{ row.title }}</span>
							<a v-if="row.external_url" :href="row.external_url" target="_blank" rel="noreferrer" class="ext-link" @click.stop>
								{{ t('message.bubu.changes.viewPipelineLink') }}
							</a>
						</div>
						<div v-if="row.summary" class="chg-summary">{{ row.summary }}</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.changes.colServiceEnv')" width="175">
					<template #default="{ row }">
						<div class="svc-cell">
							<span v-if="row.service" class="mono svc-chip">{{ row.service }}</span>
							<span v-if="row.env" class="env-chip">{{ row.env }}</span>
							<span v-if="!row.service && !row.env" class="muted">—</span>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.changes.colVersionCommit')" width="165">
					<template #default="{ row }">
						<div class="ver-cell mono">
							<span v-if="row.version">{{ row.version }}</span>
							<span v-if="row.commit_sha" class="commit-chip">{{ row.commit_sha.slice(0, 8) }}</span>
							<span v-if="!row.version && !row.commit_sha" class="muted">—</span>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.changes.colStatus')" width="130">
					<template #default="{ row }">
						<el-tag size="small" :type="statusMeta[row.status as ChangeEventStatus]?.type || 'info'" effect="light">
							{{ statusLabel(row.status, row.status_label) }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.changes.colOperatorSource')" width="145">
					<template #default="{ row }">
						<div>{{ row.operator || '—' }}</div>
						<div class="muted small-txt">{{ row.source || 'manual' }}</div>
					</template>
				</el-table-column>
				<el-table-column v-if="canHandle" :label="t('message.bubu.changes.colActions')" width="120" fixed="right">
					<template #default="{ row }">
						<el-button link type="primary" @click.stop="formDialogRef?.openEdit(row)">
							{{ t('message.bubu.domain.actions.edit') }}
						</el-button>
						<el-button link type="danger" @click.stop="handleDelete(row)">
							{{ t('message.bubu.domain.actions.delete') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>

			<PaginationBar
				v-model:page="page"
				v-model:page-size="pageSize"
				:total="total"
				@change="fetchList()"
			/>
		</section>

		<ChangeFormDialog
			ref="formDialogRef"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="() => workspaceScopeGen"
			:can-handle="canHandle"
			:default-operator="defaultOperator"
			:type-options="typeOptions"
			@saved="fetchList()"
		/>

		<ChangeWebhookSnippetDialog ref="snippetDialogRef" />
	</div>
</template>

<style scoped>
.changes-page {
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
	flex-wrap: wrap;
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
.head-actions {
	display: flex;
	gap: 8px;
	align-items: center;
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
.type-pill {
	display: inline-block;
	padding: 2px 8px;
	border-radius: 999px;
	font-size: 12px;
	font-weight: 600;
	border: 1px solid transparent;
}
.title-cell {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.chg-title {
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.ext-link {
	font-size: 12px;
	color: #2563eb;
	text-decoration: none;
}
.ext-link:hover {
	text-decoration: underline;
}
.chg-summary {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 2px;
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
	max-width: 420px;
}
.svc-cell,
.ver-cell {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.svc-chip {
	background: var(--ah-tint-info-bg, #eff6ff);
	color: var(--ah-tint-info-fg, #1d4ed8);
	padding: 1px 6px;
	border-radius: 4px;
	font-size: 12px;
}
.env-chip {
	background: var(--ah-surface-subtle, #f1f5f9);
	color: var(--ah-ink-secondary, #475569);
	padding: 1px 6px;
	border-radius: 4px;
	font-size: 11px;
}
.commit-chip {
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	color: var(--ah-ink, #334155);
	padding: 0 5px;
	border-radius: 4px;
	font-size: 11px;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.muted {
	color: #94a3b8;
}
.small-txt {
	font-size: 12px;
}
</style>
