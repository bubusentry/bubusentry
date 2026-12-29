<script setup lang="ts">
import { computed, onDeactivated, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { ElMessage, ElMessageBox } from 'element-plus';
import { heartbeatApi, type HeartbeatMonitorItem } from '/@/api/bubusentry/alert';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { formatDateTime } from '/@/utils/bubusentryFormat';
import HeartbeatFormDialog from './HeartbeatFormDialog.vue';
import HeartbeatSnippetDialog from './HeartbeatSnippetDialog.vue';

const { t } = useI18n();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);

const loading = ref(false);
const checking = ref(false);
const items = ref<HeartbeatMonitorItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const statusFilter = ref('');
const searchText = ref('');

const formDialogRef = ref<InstanceType<typeof HeartbeatFormDialog> | null>(null);
const snippetDialogRef = ref<InstanceType<typeof HeartbeatSnippetDialog> | null>(null);

let workspaceScopeGen = 0;
let fetchGen = 0;

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === workspaceStore.activeWorkspaceId && reqScopeGen === workspaceScopeGen;
}

function invalidateWorkspaceState() {
	workspaceScopeGen += 1;
	fetchGen += 1;
	loading.value = false;
	checking.value = false;
	items.value = [];
	total.value = 0;
	page.value = 1;
	formDialogRef.value?.resetWorkspaceState?.();
	snippetDialogRef.value?.resetWorkspaceState?.();
}

const statusMeta = computed<Record<string, { label: string; type: 'success' | 'danger' | 'info' | 'warning' }>>(() => ({
	alive: { label: t('message.bubu.heartbeats.statusAlive'), type: 'success' },
	firing: { label: t('message.bubu.heartbeats.statusFiring'), type: 'danger' },
	pending: { label: t('message.bubu.heartbeats.statusPending'), type: 'warning' },
	paused: { label: t('message.bubu.heartbeats.statusPaused'), type: 'info' },
}));

const stats = computed(() => {
	let alive = 0;
	let firing = 0;
	let pending = 0;
	for (const x of items.value) {
		if (x.status === 'alive') alive++;
		else if (x.status === 'firing') firing++;
		else if (x.status === 'pending') pending++;
	}
	return { alive, firing, pending };
});

function formatDuration(sec: number): string {
	if (!sec) return t('message.bubu.domain.time.seconds', { n: 0 });
	if (sec >= 3600 && sec % 3600 === 0) return t('message.bubu.domain.time.hours', { n: sec / 3600 });
	if (sec >= 60 && sec % 60 === 0) return t('message.bubu.domain.time.minutes', { n: sec / 60 });
	return t('message.bubu.domain.time.seconds', { n: sec });
}

const fmtTime = (val?: string | null) => formatDateTime(val);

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
		if (statusFilter.value) params.status = statusFilter.value;
		if (searchText.value.trim()) params.search = searchText.value.trim();
		const res = await heartbeatApi.list(params);
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== fetchGen) return;
		items.value = res.results || [];
		total.value = res.count || 0;
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === fetchGen) {
			loading.value = false;
		}
	}
}

async function handleCreated(created: HeartbeatMonitorItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) return;
	const reqScopeGen = workspaceScopeGen;
	const createdWsId = (created as any)?.workspace;
	if (typeof createdWsId === 'number' && createdWsId !== reqWsId) return;
	await fetchList(true);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	snippetDialogRef.value?.open(created, created.initial_token || '');
}

async function handlePingTest(row: HeartbeatMonitorItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canHandle.value) return;
	const reqScopeGen = workspaceScopeGen;
	const res = await heartbeatApi.pingTest(row.id);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	ElMessage.success(
		res.recovered
			? t('message.bubu.heartbeats.msgPingTestRecovered', { name: row.name })
			: t('message.bubu.heartbeats.msgPingTestOk', { name: row.name })
	);
	await fetchList();
}

async function handleCheckNow() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canConfigure.value) return;
	const reqScopeGen = workspaceScopeGen;
	checking.value = true;
	try {
		const res = await heartbeatApi.checkNow();
		if (!isScopeValid(reqWsId, reqScopeGen)) return;
		ElMessage.success(t('message.bubu.heartbeats.msgCheckNowResult', { checked: res.checked, fired: res.fired }));
		await fetchList();
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen)) {
			checking.value = false;
		}
	}
}

async function toggleActive(row: HeartbeatMonitorItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canConfigure.value) return;
	const reqScopeGen = workspaceScopeGen;
	const nextActive = row.is_active;
	try {
		await heartbeatApi.update(row.id, { is_active: nextActive });
		if (isScopeValid(reqWsId, reqScopeGen)) {
			ElMessage.success(
				nextActive ? t('message.bubu.heartbeats.msgEnabled') : t('message.bubu.heartbeats.msgDisabled')
			);
			await fetchList();
		}
	} catch {
		if (isScopeValid(reqWsId, reqScopeGen)) {
			row.is_active = !nextActive;
		}
	}
}

async function deleteItem(row: HeartbeatMonitorItem) {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId || !canConfigure.value) return;
	const reqScopeGen = workspaceScopeGen;
	await ElMessageBox.confirm(
		t('message.bubu.heartbeats.confirmDeleteMsg', { name: row.name }),
		t('message.bubu.heartbeats.confirmDeleteTitle'),
		{ type: 'warning' }
	);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await heartbeatApi.remove(row.id);
	if (isScopeValid(reqWsId, reqScopeGen)) {
		ElMessage.success(t('message.bubu.heartbeats.msgDeleted'));
		await fetchList();
	}
}

function jumpToAlert(alertId: number) {
	router.push({ path: '/bubusentry/alerts', query: { alert_id: String(alertId) } });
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
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.heartbeats.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.heartbeats.pageDesc') }}
				</p>
			</div>
			<div class="head-actions">
				<el-button plain @click="router.push('/bubusentry/hub/overview')">{{ t('message.bubu.heartbeats.backToHubBtn') }}</el-button>
				<el-button v-if="canConfigure" :loading="checking" @click="handleCheckNow">{{ t('message.bubu.heartbeats.checkNowBtn') }}</el-button>
				<el-button v-if="canConfigure" type="primary" @click="formDialogRef?.openCreate()">
					{{ t('message.bubu.heartbeats.newBtn') }}
				</el-button>
			</div>
		</header>

		<section class="toolbar-bar">
			<div class="stat-pills">
				<el-tag type="success" effect="light">{{ t('message.bubu.heartbeats.statAlive', { count: stats.alive }) }}</el-tag>
				<el-tag type="danger" effect="light">{{ t('message.bubu.heartbeats.statFiring', { count: stats.firing }) }}</el-tag>
				<el-tag type="warning" effect="light">{{ t('message.bubu.heartbeats.statPending', { count: stats.pending }) }}</el-tag>
			</div>
			<div class="filter-inputs">
				<el-select
					v-model="statusFilter"
					clearable
					:placeholder="t('message.bubu.heartbeats.statusAllPlaceholder')"
					style="width: 140px"
					@change="fetchList(true)"
				>
					<el-option :label="t('message.bubu.heartbeats.statusAlive')" value="alive" />
					<el-option :label="t('message.bubu.heartbeats.statusFiring')" value="firing" />
					<el-option :label="t('message.bubu.heartbeats.statusPending')" value="pending" />
					<el-option :label="t('message.bubu.heartbeats.statusPaused')" value="paused" />
				</el-select>
				<TableSearchInput
					v-model="searchText"
					:placeholder="t('message.bubu.heartbeats.searchPlaceholder')"
					width="220px"
					@search="fetchList(true)"
				/>
				<el-button @click="fetchList(true)">{{ t('message.bubu.heartbeats.queryBtn') }}</el-button>
			</div>
		</section>

		<el-table
			:data="items"
			v-loading="loading"
			border
			class="surface-table"
			:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
			@row-dblclick="(row: HeartbeatMonitorItem) => canConfigure && formDialogRef?.openEdit(row)"
		>
			<el-table-column :label="t('message.bubu.heartbeats.colName')" min-width="200">
				<template #default="{ row }">
					<div style="font-weight: 600; color: var(--ah-ink-strong, #111827)">{{ row.name }}</div>
					<div v-if="row.description" class="sub-text">{{ row.description }}</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.heartbeats.colStatus')" width="132" align="center">
				<template #default="{ row }">
					<el-tag size="small" :type="statusMeta[row.status]?.type || 'info'">
						{{ statusMeta[row.status]?.label || row.status }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.heartbeats.colIntervalGrace')" width="150">
				<template #default="{ row }">
					<span class="mono">{{ formatDuration(row.interval_seconds) }}</span>
					<span class="sub-text"> + {{ formatDuration(row.grace_seconds) }}</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.heartbeats.colSeverity')" width="90" align="center">
				<template #default="{ row }">
					<el-tag size="small" :type="row.alert_severity === 'P0' || row.alert_severity === 'P1' ? 'danger' : 'warning'">
						{{ row.alert_severity }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.heartbeats.colLastPing')" min-width="190">
				<template #default="{ row }">
					<div class="mono">{{ fmtTime(row.last_ping_at) }}</div>
					<div class="sub-text">
						{{ t('message.bubu.heartbeats.pingCountMeta', { count: row.ping_count }) }}{{ row.last_ping_ip ? ` · ${row.last_ping_ip}` : '' }}
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.heartbeats.colActiveAlert')" min-width="170">
				<template #default="{ row }">
					<el-button v-if="row.active_alert" link type="danger" @click.stop="jumpToAlert(row.active_alert)">
						#{{ row.active_alert }} {{ row.active_alert_title || t('message.bubu.heartbeats.viewAlertFallback') }}
					</el-button>
					<span v-else class="sub-text">—</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.heartbeats.colEnabled')" width="76" align="center">
				<template #default="{ row }">
					<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleActive(row)" />
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.heartbeats.colActions')" width="240" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="snippetDialogRef?.open(row)">
						{{ t('message.bubu.heartbeats.snippetBtn') }}
					</el-button>
					<el-button v-if="canHandle" link type="success" @click.stop="handlePingTest(row)">
						{{ t('message.bubu.heartbeats.pingTestBtn') }}
					</el-button>
					<el-button v-if="canConfigure" link type="primary" @click.stop="formDialogRef?.openEdit(row)">
						{{ t('message.bubu.domain.actions.edit') }}
					</el-button>
					<el-button v-if="canConfigure" link type="danger" @click.stop="deleteItem(row)">
						{{ t('message.bubu.domain.actions.delete') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>

		<PaginationBar v-model:page="page" v-model:page-size="pageSize" :total="total" @change="fetchList()" />

		<HeartbeatFormDialog
			ref="formDialogRef"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="() => workspaceScopeGen"
			:can-configure="canConfigure"
			@updated="fetchList()"
			@created="handleCreated"
		/>

		<HeartbeatSnippetDialog
			ref="snippetDialogRef"
			:get-workspace-id="() => workspaceStore.activeWorkspaceId"
			:get-workspace-scope-gen="() => workspaceScopeGen"
			:can-configure="canConfigure"
			@rotated="fetchList()"
		/>
	</div>
</template>

<style scoped lang="scss">
.bubusentry-page {
	padding: 20px;
	background: var(--ah-bg, #f6f7f9);
	min-height: calc(100vh - 84px);
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	margin-bottom: 14px;
	gap: 16px;
}
.head-actions {
	display: flex;
	gap: 8px;
	flex-shrink: 0;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #6b7280);
}
.toolbar-bar {
	display: flex;
	justify-content: space-between;
	align-items: center;
	background: var(--ah-surface, #ffffff);
	padding: 10px 14px;
	border-radius: 6px;
	border: 1px solid var(--ah-border, #e5e7eb);
	margin-bottom: 12px;
	gap: 12px;
	flex-wrap: wrap;
}
.stat-pills,
.filter-inputs {
	display: flex;
	align-items: center;
	gap: 8px;
}
.surface-table {
	background: var(--ah-surface, #ffffff);
	border-radius: 6px;
}
.sub-text {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
}
</style>
