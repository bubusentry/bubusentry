<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { AdapterMetadata, IntegrationItem } from '/@/api/bubusentry/integration';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { pluginName } from '/@/utils/pluginI18n';

defineProps<{
	integrations: IntegrationItem[];
	loading: boolean;
	total: number;
	page: number;
	pageSize: number;
	searchKeyword: string;
	filterAdapter: string;
	adapters: AdapterMetadata[];
	adapterMap: Record<string, AdapterMetadata>;
	canConfigure: boolean;
	getAdapterMeta: (adapterType: string, row?: IntegrationItem) => {
		color: string;
		category: string;
		displayName: string;
		desc: string;
		iconKey: string;
	};
	getAuthModeLabel: (row: IntegrationItem) => string;
	hasAdapterCapability: (
		row: { adapter_type: string; adapter_capabilities?: string[] } | null | undefined,
		map: Record<string, AdapterMetadata>,
		capability: string
	) => boolean;
	copyText: (text: string, label: string) => Promise<void>;
}>();

const emit = defineEmits<{
	(e: 'update:page', val: number): void;
	(e: 'update:pageSize', val: number): void;
	(e: 'update:searchKeyword', val: string): void;
	(e: 'update:filterAdapter', val: string): void;
	(e: 'fetch', resetPage: boolean): void;
	(e: 'edit', row: IntegrationItem): void;
	(e: 'toggle-active', row: IntegrationItem): void;
	(e: 'debug', row: IntegrationItem): void;
	(e: 'simulate', row: IntegrationItem): void;
	(e: 'rotate', row: IntegrationItem): void;
	(e: 'delete', row: IntegrationItem): void;
}>();

const { t } = useI18n();
</script>

<template>
	<div class="instances-surface">
		<div class="section-head" style="margin-bottom: 12px">
			<span class="section-title">{{ t('message.bubu.integrations.configuredListTitle', { total }) }}</span>
		</div>
		<section class="toolbar">
			<TableSearchInput
				:model-value="searchKeyword"
				:placeholder="t('message.bubu.integrations.searchPlaceholder')"
				width="240px"
				@update:model-value="(val) => emit('update:searchKeyword', val)"
				@search="emit('fetch', true)"
			/>
			<el-select
				:model-value="filterAdapter"
				:placeholder="t('message.bubu.integrations.allAdaptersPlaceholder')"
				clearable
				style="width: 180px"
				@update:model-value="(val) => { emit('update:filterAdapter', val || ''); emit('fetch', true); }"
			>
				<el-option v-for="a in adapters" :key="a.adapter_type" :label="pluginName('integrations', a.adapter_type, a.display_name)" :value="a.adapter_type" />
			</el-select>
			<el-button @click="emit('fetch', false)">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
		</section>

		<el-table
			:data="integrations"
			v-loading="loading"
			border
			class="surface-table"
			:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
			@row-dblclick="(row: IntegrationItem) => canConfigure && emit('edit', row)"
		>
			<el-table-column prop="name" :label="t('message.bubu.integrations.colName')" min-width="160">
				<template #default="{ row }">
					<div class="cell-name">{{ row.name }}</div>
					<div class="cell-sub" v-if="row.description">{{ row.description }}</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.integrations.colAdapter')" width="185">
				<template #default="{ row }">
					<div class="adapter-badge-cell">
						<span class="plugin-dot" :style="{ backgroundColor: getAdapterMeta(row.adapter_type, row).color }" />
						<el-tag size="small" effect="plain">
							{{ getAdapterMeta(row.adapter_type, row).displayName }}
						</el-tag>
						<el-tag v-if="adapters.length > 0 && !adapterMap[row.adapter_type]" size="small" type="danger" effect="light">
							{{ t('message.bubu.integrations.pluginNotLoadedTag') }}
						</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.integrations.colWebhookUrl')" min-width="220">
				<template #default="{ row }">
					<div v-if="hasAdapterCapability(row, adapterMap, 'webhook_ingest')" class="url-cell">
						<code class="url-text" :title="row.webhook_url">{{ row.webhook_url }}</code>
						<el-button
							link
							type="primary"
							size="small"
							@click.stop="copyText(row.webhook_url, t('message.bubu.integrations.webhookUrlLabel'))"
						>
							{{ t('message.bubu.domain.actions.copy') }}
						</el-button>
					</div>
					<el-tag v-else size="small" type="info" effect="plain">
						{{ t('message.bubu.integrations.noWebhookIngestTag') }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.integrations.colAuthAndRate')" width="180">
				<template #default="{ row }">
					<div>{{ getAuthModeLabel(row) }}</div>
					<div class="cell-sub">
						{{
							row.rate_limit_rpm > 0
								? t('message.bubu.integrations.rateLimitRpmValue', { rpm: row.rate_limit_rpm })
								: t('message.bubu.integrations.rateLimitUnlimited')
						}}
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.integrations.colStatus')" width="76" align="center">
				<template #default="{ row }">
					<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="emit('toggle-active', row)" />
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.integrations.colActions')" :width="canConfigure ? 310 : 120" fixed="right">
				<template #default="{ row }">
					<el-button v-if="canConfigure" link type="primary" @click.stop="emit('edit', row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
					<el-button
						v-if="canConfigure"
						link
						type="primary"
						:disabled="!adapterMap[row.adapter_type] || !hasAdapterCapability(row, adapterMap, 'dry_run')"
						:title="
							!adapterMap[row.adapter_type]
								? t('message.bubu.integrations.debugDisabledNotLoaded')
								: !hasAdapterCapability(row, adapterMap, 'dry_run')
									? t('message.bubu.integrations.debugDisabledNoCap')
									: t('message.bubu.integrations.debugOpenTitle')
						"
						@click.stop="emit('debug', row)"
					>
						{{ t('message.bubu.integrations.debugBtn') }}
					</el-button>
					<el-button
						link
						type="primary"
						:disabled="!adapterMap[row.adapter_type] || !hasAdapterCapability(row, adapterMap, 'dry_run')"
						@click.stop="emit('simulate', row)"
					>
						{{ t('message.bubu.simulator.entryBtn') }}
					</el-button>
					<el-button v-if="canConfigure" link type="warning" @click.stop="emit('rotate', row)">{{ t('message.bubu.integrations.credentialsBtn') }}</el-button>
					<el-button v-if="canConfigure" link type="danger" @click.stop="emit('delete', row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
				</template>
			</el-table-column>
		</el-table>

		<PaginationBar
			:page="page"
			:page-size="pageSize"
			:total="total"
			@update:page="(val) => emit('update:page', val)"
			@update:page-size="(val) => emit('update:pageSize', val)"
			@change="emit('fetch', false)"
		/>
	</div>
</template>

<style scoped lang="scss">
.instances-surface {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 10px;
	padding: 16px;
	margin-bottom: 16px;
}
.section-head {
	display: flex;
	align-items: baseline;
	justify-content: space-between;
	gap: 10px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.section-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.toolbar {
	display: flex;
	gap: 10px;
	margin-bottom: 14px;
}
.surface-table {
	background: var(--ah-surface, #ffffff);
	border-radius: 6px;
}
.cell-name {
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.cell-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.url-cell {
	display: flex;
	align-items: center;
	gap: 6px;
}
.url-text {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
	color: var(--ah-ink-secondary, #374151);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
	max-width: 240px;
}
.plugin-dot {
	width: 8px;
	height: 8px;
	border-radius: 50%;
	display: inline-block;
	flex-shrink: 0;
}
.adapter-badge-cell {
	display: flex;
	align-items: center;
	gap: 6px;
}
</style>
