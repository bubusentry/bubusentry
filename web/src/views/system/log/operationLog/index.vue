<script setup lang="ts" name="operationLog">
import { computed, onMounted, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import * as api from './api';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import FocusDetailDrawer from '/@/components/bubusentry/FocusDetailDrawer.vue';

const { t } = useI18n();

const loading = ref(false);
const rows = ref<Array<Record<string, any>>>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);

const filters = reactive({
	search: '',
	request_method: '',
	status: '' as '' | boolean,
});

const methodOptions = ['POST', 'PUT', 'PATCH', 'DELETE'];

const drawerVisible = ref(false);
const activeIndex = ref(-1);
const detailLoading = ref(false);
const detailRecord = ref<Record<string, any> | null>(null);
let detailRequestSeq = 0;

const activeRow = computed(() => {
	const summary = activeIndex.value >= 0 ? rows.value[activeIndex.value] || null : null;
	if (!summary) return null;
	if (detailRecord.value && detailRecord.value.id === summary.id) {
		return { ...summary, ...detailRecord.value };
	}
	return summary;
});

function methodTagType(method: string): '' | 'success' | 'warning' | 'danger' | 'info' | 'primary' {
	const m = String(method || '').toUpperCase();
	if (m === 'POST') return 'primary';
	if (m === 'PUT' || m === 'PATCH') return 'warning';
	if (m === 'DELETE') return 'danger';
	return 'info';
}

function formatJsonBlock(raw: unknown): string {
	if (raw === null || raw === undefined || raw === '') return '—';
	if (typeof raw === 'object') {
		try {
			return JSON.stringify(raw, null, 2);
		} catch {
			return String(raw);
		}
	}
	const str = String(raw).trim();
	if (!str) return '—';
	if (str.startsWith('{') || str.startsWith('[')) {
		try {
			return JSON.stringify(JSON.parse(str), null, 2);
		} catch {
			return str;
		}
	}
	return str;
}

async function fetchLogs() {
	loading.value = true;
	try {
		const params: Record<string, any> = {
			page: page.value,
			limit: pageSize.value,
		};
		if (filters.search.trim()) params.search = filters.search.trim();
		if (filters.request_method) params.request_method = filters.request_method;
		if (filters.status !== '') params.status = filters.status;
		const res: any = await api.GetList(params);
		rows.value = Array.isArray(res?.data) ? res.data : [];
		total.value = Number(res?.total ?? rows.value.length);
	} finally {
		loading.value = false;
	}
}

function handleSearch() {
	page.value = 1;
	fetchLogs();
}

function handleReset() {
	filters.search = '';
	filters.request_method = '';
	filters.status = '';
	page.value = 1;
	fetchLogs();
}

async function loadDetail(row: Record<string, any> | null) {
	if (!row?.id) {
		detailRecord.value = null;
		detailLoading.value = false;
		return;
	}
	const seq = ++detailRequestSeq;
	detailLoading.value = true;
	detailRecord.value = null;
	try {
		const res: any = await api.GetObj(row.id);
		if (seq !== detailRequestSeq) return;
		detailRecord.value = res?.data && typeof res.data === 'object' ? res.data : null;
	} finally {
		if (seq === detailRequestSeq) {
			detailLoading.value = false;
		}
	}
}

function openDetail(row: Record<string, any>) {
	const idx = rows.value.findIndex((item) => item.id === row.id);
	activeIndex.value = idx >= 0 ? idx : 0;
	drawerVisible.value = true;
	loadDetail(rows.value[activeIndex.value] || row);
}

function stepDetail(delta: number) {
	const next = activeIndex.value + delta;
	if (next >= 0 && next < rows.value.length) {
		activeIndex.value = next;
		loadDetail(rows.value[next]);
	}
}

onMounted(() => {
	fetchLogs();
});
</script>

<template>
	<div class="sys-page-shell">
		<section class="sys-main-panel">
			<header class="sys-page-header">
				<div>
					<div class="sys-title-row">
						<h2 class="sys-page-title">{{ t('message.bubu.systemAdmin.log.operationTitle') }}</h2>
						<el-tag size="small" type="info" effect="plain">
							{{ t('message.bubu.systemAdmin.common.readOnlyAuditBadge') }}
						</el-tag>
					</div>
					<p class="sys-page-subtitle">{{ t('message.bubu.systemAdmin.log.operationSubtitle') }}</p>
				</div>
			</header>

			<div class="sys-filter-bar">
				<TableSearchInput
					v-model="filters.search"
					:placeholder="t('message.bubu.systemAdmin.log.searchOpPlaceholder')"
					width="280px"
					@search="handleSearch"
				/>
				<el-select
					v-model="filters.request_method"
					:placeholder="t('message.bubu.systemCrud.log.methodPlaceholder')"
					clearable
					style="width: 140px"
					@change="handleSearch"
				>
					<el-option v-for="m in methodOptions" :key="m" :label="m" :value="m" />
				</el-select>
				<el-select
					v-model="filters.status"
					:placeholder="t('message.bubu.systemAdmin.log.statusLabel')"
					clearable
					style="width: 132px"
					@change="handleSearch"
				>
					<el-option :label="t('message.bubu.systemAdmin.log.statusOk')" :value="true" />
					<el-option :label="t('message.bubu.systemAdmin.log.statusFail')" :value="false" />
				</el-select>
				<el-button plain @click="handleReset">{{ t('message.bubu.common.reset') }}</el-button>
				<el-button plain @click="fetchLogs">{{ t('message.bubu.common.refresh') }}</el-button>
			</div>

			<div class="sys-table-wrap">
				<el-table
					v-loading="loading"
					:data="rows"
					row-key="id"
					height="100%"
					@row-click="openDetail"
				>
					<el-table-column prop="request_modular" :label="t('message.bubu.systemCrud.log.module')" min-width="140" show-overflow-tooltip>
						<template #default="{ row }">
							<span class="sys-strong-text">{{ row.request_modular || '—' }}</span>
						</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.systemCrud.log.method')" width="96" align="center">
						<template #default="{ row }">
							<el-tag size="small" effect="plain" :type="methodTagType(row.request_method)">
								{{ row.request_method || '—' }}
							</el-tag>
						</template>
					</el-table-column>
					<el-table-column prop="request_path" :label="t('message.bubu.systemCrud.log.path')" min-width="220" show-overflow-tooltip>
						<template #default="{ row }">
							<span class="mono">{{ row.request_path || '—' }}</span>
						</template>
					</el-table-column>
					<el-table-column prop="response_code" :label="t('message.bubu.systemCrud.log.statusCode')" width="96" align="center">
						<template #default="{ row }">
							<el-tag size="small" effect="plain" :type="row.status === false ? 'danger' : 'success'">
								{{ row.response_code || '—' }}
							</el-tag>
						</template>
					</el-table-column>
					<el-table-column prop="creator_name" :label="t('message.bubu.systemCrud.log.actor')" min-width="120" show-overflow-tooltip>
						<template #default="{ row }">{{ row.creator_name || '—' }}</template>
					</el-table-column>
					<el-table-column prop="request_ip" :label="t('message.bubu.systemCrud.log.ip')" min-width="132" show-overflow-tooltip>
						<template #default="{ row }">
							<span class="mono">{{ row.request_ip || '—' }}</span>
						</template>
					</el-table-column>
					<el-table-column prop="create_datetime" :label="t('message.bubu.systemCrud.createdAt')" width="172" />
					<el-table-column :label="t('message.bubu.sysRoleUser.common.actions')" width="104" fixed="right">
						<template #default="{ row }">
							<el-button link type="primary" size="small" @click.stop="openDetail(row)">
								{{ t('message.bubu.systemAdmin.log.viewDetail') }}
							</el-button>
						</template>
					</el-table-column>
				</el-table>
			</div>

			<PaginationBar v-model:page="page" v-model:page-size="pageSize" :total="total" @change="fetchLogs" />
		</section>

		<FocusDetailDrawer
			v-model="drawerVisible"
			:title="t('message.bubu.systemAdmin.log.requestDetailTitle')"
			:subtitle="activeRow ? `${activeRow.request_method || ''} ${activeRow.request_path || ''}` : ''"
			:has-prev="activeIndex > 0"
			:has-next="activeIndex >= 0 && activeIndex < rows.length - 1"
			:position-text="activeIndex >= 0 ? `${activeIndex + 1} / ${rows.length}` : ''"
			@prev="stepDetail(-1)"
			@next="stepDetail(1)"
		>
			<div v-if="activeRow" v-loading="detailLoading" class="log-detail-body">
				<el-descriptions :column="2" border>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.module')">
						{{ activeRow.request_modular || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.actor')">
						{{ activeRow.creator_name || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.method')">
						<el-tag size="small" effect="plain" :type="methodTagType(activeRow.request_method)">
							{{ activeRow.request_method || '—' }}
						</el-tag>
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.statusCode')">
						{{ activeRow.response_code || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.path')" :span="2">
						<span class="mono">{{ activeRow.request_path || '—' }}</span>
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.ip')">
						<span class="mono">{{ activeRow.request_ip || '—' }}</span>
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.createdAt')">
						{{ activeRow.create_datetime || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.os')">
						{{ activeRow.request_os || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.browser')">
						{{ activeRow.request_browser || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.msg')" :span="2">
						{{ activeRow.request_msg || '—' }}
					</el-descriptions-item>
				</el-descriptions>

				<div class="log-payload-section">
					<div class="log-payload-title">{{ t('message.bubu.systemAdmin.log.rawPayload') }}</div>
					<pre class="log-pre">{{ formatJsonBlock(activeRow.request_body) }}</pre>
				</div>

				<div class="log-payload-section">
					<div class="log-payload-title">{{ t('message.bubu.systemAdmin.log.rawResult') }}</div>
					<pre class="log-pre">{{ formatJsonBlock(activeRow.json_result) }}</pre>
				</div>
			</div>
		</FocusDetailDrawer>
	</div>
</template>

<style scoped lang="scss">
.sys-page-shell {
	height: calc(100vh - 96px);
	padding: var(--ah-space-4, 16px);
	box-sizing: border-box;
	overflow: hidden;
}

.sys-main-panel {
	height: 100%;
	background: var(--ah-surface, var(--el-bg-color));
	border: 1px solid var(--ah-border, var(--el-border-color-lighter));
	border-radius: var(--ah-radius-panel, 12px);
	padding: var(--ah-space-4, 16px);
	display: flex;
	flex-direction: column;
	min-height: 0;
	overflow: hidden;
}

.sys-page-header {
	margin-bottom: var(--ah-space-3, 12px);
}

.sys-title-row {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
}

.sys-page-title {
	margin: 0;
	font-size: 17px;
	font-weight: 700;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.sys-page-subtitle {
	margin: var(--ah-space-1, 4px) 0 0;
	font-size: 12.5px;
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
}

.sys-filter-bar {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
	padding-bottom: var(--ah-space-3, 12px);
	margin-bottom: var(--ah-space-3, 12px);
	border-bottom: 1px solid var(--ah-border-subtle, var(--el-border-color-lighter));
}

.sys-table-wrap {
	flex: 1;
	min-height: 0;
	overflow: hidden;

	:deep(.el-table__row) {
		cursor: pointer;
	}
}

.sys-strong-text {
	font-weight: 600;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.log-detail-body {
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-4, 16px);
}

.log-payload-section {
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-2, 8px);
}

.log-payload-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.log-pre {
	margin: 0;
	padding: var(--ah-space-3, 12px);
	border-radius: var(--ah-radius-card, 8px);
	background: var(--ah-surface-subtle, var(--el-fill-color-lighter));
	border: 1px solid var(--ah-border, var(--el-border-color-lighter));
	font-size: 12px;
	line-height: 1.55;
	white-space: pre-wrap;
	word-break: break-all;
	overflow-x: auto;
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	color: var(--ah-ink, var(--el-text-color-primary));
}

.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
