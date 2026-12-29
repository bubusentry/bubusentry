<script setup lang="ts" name="loginLog">
import { computed, onMounted, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import * as api from './api';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import FocusDetailDrawer from '/@/components/bubusentry/FocusDetailDrawer.vue';
import { getLoginTypeLabel, getLoginTypeOptions } from '/@/utils/systemEnums';

const { t } = useI18n();

const loading = ref(false);
const rows = ref<Array<Record<string, any>>>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);

const filters = reactive({
	search: '',
	login_type: '' as '' | number,
});

const loginTypeOptions = computed(() => getLoginTypeOptions());

const drawerVisible = ref(false);
const activeIndex = ref(-1);
const activeRow = computed(() => (activeIndex.value >= 0 ? rows.value[activeIndex.value] || null : null));

function formatLocation(row: Record<string, any>): string {
	return [row.country, row.province, row.city, row.district].filter(Boolean).join(' / ') || '—';
}

async function fetchLogs() {
	loading.value = true;
	try {
		const params: Record<string, any> = {
			page: page.value,
			limit: pageSize.value,
		};
		if (filters.search.trim()) params.search = filters.search.trim();
		if (filters.login_type !== '') params.login_type = filters.login_type;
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
	filters.login_type = '';
	page.value = 1;
	fetchLogs();
}

function openDetail(row: Record<string, any>) {
	const idx = rows.value.findIndex((item) => item.id === row.id);
	activeIndex.value = idx >= 0 ? idx : 0;
	drawerVisible.value = true;
}

function stepDetail(delta: number) {
	const next = activeIndex.value + delta;
	if (next >= 0 && next < rows.value.length) {
		activeIndex.value = next;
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
						<h2 class="sys-page-title">{{ t('message.bubu.systemAdmin.log.loginTitle') }}</h2>
						<el-tag size="small" type="info" effect="plain">
							{{ t('message.bubu.systemAdmin.common.readOnlyAuditBadge') }}
						</el-tag>
					</div>
					<p class="sys-page-subtitle">{{ t('message.bubu.systemAdmin.log.loginSubtitle') }}</p>
				</div>
			</header>

			<div class="sys-filter-bar">
				<TableSearchInput
					v-model="filters.search"
					:placeholder="t('message.bubu.systemAdmin.log.searchLoginPlaceholder')"
					width="280px"
					@search="handleSearch"
				/>
				<el-select
					v-model="filters.login_type"
					:placeholder="t('message.bubu.systemCrud.log.loginTypePlaceholder')"
					clearable
					style="width: 168px"
					@change="handleSearch"
				>
					<el-option v-for="opt in loginTypeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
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
					<el-table-column prop="username" :label="t('message.bubu.systemCrud.log.username')" min-width="136">
						<template #default="{ row }">
							<span class="sys-strong-text">{{ row.username || '—' }}</span>
						</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.systemCrud.log.loginType')" width="136">
						<template #default="{ row }">
							<el-tag size="small" effect="plain" :type="Number(row.login_type) === 2 ? 'success' : 'primary'">
								{{ getLoginTypeLabel(row.login_type) }}
							</el-tag>
						</template>
					</el-table-column>
					<el-table-column prop="ip" :label="t('message.bubu.systemCrud.log.ip')" min-width="136" class-name="mono">
						<template #default="{ row }">{{ row.ip || '—' }}</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.systemAdmin.log.geoLocation')" min-width="160" show-overflow-tooltip>
						<template #default="{ row }">{{ formatLocation(row) }}</template>
					</el-table-column>
					<el-table-column prop="os" :label="t('message.bubu.systemCrud.log.os')" min-width="128" show-overflow-tooltip>
						<template #default="{ row }">{{ row.os || '—' }}</template>
					</el-table-column>
					<el-table-column prop="browser" :label="t('message.bubu.systemCrud.log.browser')" min-width="140" show-overflow-tooltip>
						<template #default="{ row }">{{ row.browser || '—' }}</template>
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
			:title="t('message.bubu.systemAdmin.log.loginDetailTitle')"
			:subtitle="activeRow ? `${activeRow.username || '—'} · ${activeRow.create_datetime || ''}` : ''"
			:has-prev="activeIndex > 0"
			:has-next="activeIndex >= 0 && activeIndex < rows.length - 1"
			:position-text="activeIndex >= 0 ? `${activeIndex + 1} / ${rows.length}` : ''"
			@prev="stepDetail(-1)"
			@next="stepDetail(1)"
		>
			<div v-if="activeRow" class="log-detail-body">
				<el-descriptions :column="2" border>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.username')">
						{{ activeRow.username || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.loginType')">
						{{ getLoginTypeLabel(activeRow.login_type) }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.ip')">
						<span class="mono">{{ activeRow.ip || '—' }}</span>
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.isp')">
						{{ activeRow.isp || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemAdmin.log.geoLocation')">
						{{ formatLocation(activeRow) }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.createdAt')">
						{{ activeRow.create_datetime || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.os')">
						{{ activeRow.os || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.browser')">
						{{ activeRow.browser || '—' }}
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.systemCrud.log.agent')" :span="2">
						<code class="log-code-block">{{ activeRow.agent || '—' }}</code>
					</el-descriptions-item>
				</el-descriptions>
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

.log-code-block {
	display: block;
	white-space: pre-wrap;
	word-break: break-all;
	font-size: 12px;
	line-height: 1.5;
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
