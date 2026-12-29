<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { IdentitySyncRunItem } from '/@/api/bubusentry/identity';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';

defineProps<{
	runs: IdentitySyncRunItem[];
	loading: boolean;
	total: number;
	page: number;
	pageSize: number;
}>();

const emit = defineEmits<{
	(e: 'update:page', value: number): void;
	(e: 'update:pageSize', value: number): void;
	(e: 'page-change'): void;
	(e: 'view-detail', row: IdentitySyncRunItem): void;
}>();

const { t } = useI18n();
</script>

<template>
	<el-card shadow="never" class="table-card" v-loading="loading">
		<el-table
			:data="runs"
			stripe
			row-class-name="dblclick-row"
			@row-dblclick="(row: IdentitySyncRunItem) => emit('view-detail', row)"
		>
			<el-table-column prop="id" label="ID" width="68" />
			<el-table-column prop="provider_name" :label="t('message.bubu.identity.colProvider')" min-width="160" />
			<el-table-column :label="t('message.bubu.identity.colTriggerMode')" width="120">
				<template #default="{ row }">
					<el-tag size="small" effect="plain" :type="row.trigger_mode === 'dry_run' ? 'info' : 'primary'">
						{{
							row.trigger_mode === 'dry_run'
								? t('message.bubu.identity.modeDryRun')
								: row.trigger_mode === 'scheduled'
									? t('message.bubu.identity.modeScheduled')
									: t('message.bubu.identity.modeManual')
						}}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.identity.colStatus')" width="128">
				<template #default="{ row }">
					<el-tag
						size="small"
						:type="row.status === 'succeeded' ? 'success' : row.status === 'failed' ? 'danger' : 'warning'"
					>
						{{
							row.status === 'succeeded'
								? t('message.bubu.identity.statusSucceeded')
								: row.status === 'failed'
									? t('message.bubu.identity.statusFailed')
									: t('message.bubu.identity.statusRunning')
						}}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.identity.colChangeSummary')" min-width="240">
				<template #default="{ row }">
					<span v-if="row.status === 'failed'" style="color: #dc2626">{{ row.error_message }}</span>
					<span v-else class="mono" style="font-size: 12px">
						{{
							t('message.bubu.identity.changeSummaryText', {
								dc: row.stats_json?.depts_created || 0,
								du: row.stats_json?.depts_updated || 0,
								uc: row.stats_json?.users_created || 0,
								um: row.stats_json?.users_matched || 0,
								uu: row.stats_json?.users_updated || 0,
								ud: row.stats_json?.users_departed || 0,
							})
						}}
					</span>
				</template>
			</el-table-column>
			<el-table-column prop="triggered_by_name" :label="t('message.bubu.identity.colTriggeredBy')" width="110" />
			<el-table-column prop="started_at" :label="t('message.bubu.identity.colExecutedAt')" width="170" />
			<el-table-column :label="t('message.bubu.identity.colActions')" width="100" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click="emit('view-detail', row)">
						{{ t('message.bubu.domain.actions.viewDetail') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>
		<PaginationBar
			:page="page"
			:page-size="pageSize"
			:total="total"
			@update:page="(val: number) => emit('update:page', val)"
			@update:page-size="(val: number) => emit('update:pageSize', val)"
			@change="emit('page-change')"
		/>
	</el-card>
</template>

<style scoped lang="scss">
.table-card {
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
</style>
