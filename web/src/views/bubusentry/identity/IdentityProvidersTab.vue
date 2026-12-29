<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { IdentityPluginSpec, IdentityProviderItem } from '/@/api/bubusentry/identity';
import CollapsibleCatalogSection from '/@/components/bubusentry/CollapsibleCatalogSection.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import PluginCatalogCard from '/@/components/bubusentry/PluginCatalogCard.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { pluginDescription, pluginName } from '/@/utils/pluginI18n';

defineProps<{
	plugins: IdentityPluginSpec[];
	pluginIconLabel: Record<string, { short: string; color: string; bg: string }>;
	providers: IdentityProviderItem[];
	loading: boolean;
	total: number;
	page: number;
	pageSize: number;
	search: string;
	testingId: number | null;
	syncingId: number | null;
}>();

const emit = defineEmits<{
	(e: 'update:page', value: number): void;
	(e: 'update:pageSize', value: number): void;
	(e: 'update:search', value: string): void;
	(e: 'search'): void;
	(e: 'page-change'): void;
	(e: 'select-plugin', pluginType: string): void;
	(e: 'toggle-active', row: IdentityProviderItem): void;
	(e: 'test-conn', row: IdentityProviderItem): void;
	(e: 'open-dry-run', row: IdentityProviderItem): void;
	(e: 'trigger-sync', row: IdentityProviderItem): void;
	(e: 'open-mappings', row: IdentityProviderItem): void;
	(e: 'edit-provider', row: IdentityProviderItem): void;
	(e: 'delete-provider', row: IdentityProviderItem): void;
}>();

const { t } = useI18n();
</script>

<template>
	<CollapsibleCatalogSection
		:title="t('message.bubu.identity.catalogTitle')"
		:subtitle="t('message.bubu.identity.catalogSub')"
		:plugin-count="plugins.length"
		:configured-count="total"
		storage-key="identity-providers"
		:framed="false"
	>
		<div class="bubu-plugin-grid">
		<PluginCatalogCard
			v-for="spec in plugins"
			:key="spec.plugin_type"
			:title="pluginName('identity', spec.plugin_type, spec.display_name)"
			:description="pluginDescription('identity', spec.plugin_type, spec.description)"
			:plugin-key="spec.plugin_type"
			:accent-color="pluginIconLabel[spec.plugin_type]?.color || '#2563EB'"
			:badge-text="pluginIconLabel[spec.plugin_type]?.short || 'IDP'"
			:clickable="true"
			:action-text="t('message.bubu.identity.catalogAction')"
			@select="emit('select-plugin', spec.plugin_type)"
		>
			<template #extra>
				<el-tag v-if="spec.supports_directory_sync" size="small" type="success" effect="plain">
					{{ t('message.bubu.identity.capTagSync') }}
				</el-tag>
				<el-tag v-if="spec.supports_sso" size="small" type="primary" effect="plain">
					{{ t('message.bubu.identity.capTagSso') }}
				</el-tag>
				<el-tag v-if="spec.supports_login_code" size="small" type="warning" effect="plain">
					{{ t('message.bubu.identity.capTagLoginCode') }}
				</el-tag>
			</template>
		</PluginCatalogCard>
		</div>
	</CollapsibleCatalogSection>

	<el-card shadow="never" class="table-card" v-loading="loading">
		<div style="display: flex; justify-content: flex-end; margin-bottom: 10px">
			<TableSearchInput
				:model-value="search"
				:placeholder="t('message.bubu.identity.searchPlaceholder')"
				@update:model-value="(val: string) => emit('update:search', val)"
				@search="emit('search')"
			/>
		</div>
		<el-table
			:data="providers"
			stripe
			row-class-name="dblclick-row"
			@row-dblclick="(row: IdentityProviderItem) => emit('edit-provider', row)"
		>
			<el-table-column :label="t('message.bubu.identity.colProviderName')" min-width="190">
				<template #default="{ row }">
					<div class="name-cell">
						<strong>{{ row.name }}</strong>
						<div class="sub-muted">{{ pluginName('identity', row.plugin_type, row.plugin_display_name) }}</div>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.identity.colCapabilities')" width="220">
				<template #default="{ row }">
					<div class="cap-tags">
						<el-tag size="small" :type="row.sync_enabled ? 'success' : 'info'" effect="plain">
							{{
								row.sync_enabled
									? t('message.bubu.identity.capScheduled', { minutes: row.sync_interval_minutes })
									: t('message.bubu.identity.capManual')
							}}
						</el-tag>
						<el-tag v-if="row.sso_enabled" size="small" type="primary" effect="light">
							{{ t('message.bubu.identity.capSso') }}
						</el-tag>
						<el-tag v-if="row.login_code_enabled" size="small" type="warning" effect="light">
							{{ t('message.bubu.identity.capLoginCode') }}
						</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.identity.colSyncedScale')" width="180">
				<template #default="{ row }">
					<div class="scale-cell">
						<span>{{ t('message.bubu.identity.scaleDepts') }} <b>{{ row.synced_dept_count }}</b></span>
						<span>{{ t('message.bubu.identity.scaleActive') }} <b>{{ row.synced_user_count }}</b></span>
						<span v-if="row.departed_user_count > 0" class="dep-cnt">
							{{ t('message.bubu.identity.scaleDeparted', { count: row.departed_user_count }) }}
						</span>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.identity.colLastSync')" width="175">
				<template #default="{ row }">
					<div v-if="row.last_sync_at">
						<el-tag
							size="small"
							:type="row.last_sync_status === 'succeeded' ? 'success' : 'danger'"
							effect="light"
						>
							{{
								row.last_sync_status === 'succeeded'
									? t('message.bubu.identity.statusSucceeded')
									: t('message.bubu.identity.statusFailed')
							}}
						</el-tag>
						<div class="sub-muted mono">{{ row.last_sync_at }}</div>
					</div>
					<span v-else class="sub-muted">{{ t('message.bubu.identity.statusNeverSynced') }}</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.identity.colEnabled')" width="76" align="center">
				<template #default="{ row }">
					<el-switch v-model="row.is_active" @click.stop @change="emit('toggle-active', row)" />
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.identity.colActions')" width="380" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" :loading="testingId === row.id" @click.stop="emit('test-conn', row)">
						{{ t('message.bubu.domain.actions.test') }}
					</el-button>
					<el-button link type="primary" @click.stop="emit('open-dry-run', row)">
						{{ t('message.bubu.identity.btnDryRun') }}
					</el-button>
					<el-button link type="success" :loading="syncingId === row.id" @click.stop="emit('trigger-sync', row)">
						{{ t('message.bubu.identity.btnSyncNow') }}
					</el-button>
					<el-button link type="info" @click.stop="emit('open-mappings', row)">
						{{ t('message.bubu.identity.btnMembers', { count: row.synced_user_count }) }}
					</el-button>
					<el-button link type="primary" @click.stop="emit('edit-provider', row)">
						{{ t('message.bubu.domain.actions.edit') }}
					</el-button>
					<el-button link type="danger" @click.stop="emit('delete-provider', row)">
						{{ t('message.bubu.domain.actions.delete') }}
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
.name-cell {
	line-height: 1.4;
}
.sub-muted {
	font-size: 11.5px;
	color: var(--ah-ink-muted, #64748b);
}
.cap-tags {
	display: flex;
	gap: 4px;
	flex-wrap: wrap;
}
.scale-cell {
	display: flex;
	gap: 8px;
	font-size: 12px;
	color: var(--ah-ink, #334155);
	.dep-cnt {
		color: #dc2626;
	}
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
</style>
