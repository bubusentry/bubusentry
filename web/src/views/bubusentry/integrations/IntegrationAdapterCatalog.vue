<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { AdapterMetadata } from '/@/api/bubusentry/integration';
import CollapsibleCatalogSection from '/@/components/bubusentry/CollapsibleCatalogSection.vue';
import PluginCatalogCard from '/@/components/bubusentry/PluginCatalogCard.vue';
import PluginIcon from '/@/components/bubusentry/PluginIcon.vue';
import { integrationCategoryLabel, pluginDescription, pluginName } from '/@/utils/pluginI18n';

withDefaults(
	defineProps<{
		adapters: AdapterMetadata[];
		canConfigure: boolean;
		filterAdapter: string;
		configuredCount?: number;
	}>(),
	{ configuredCount: 0 }
);

const emit = defineEmits<{
	(e: 'create', adapterType: string): void;
	(e: 'toggle-filter', adapterType: string): void;
}>();

const { t } = useI18n();

function resolveCapabilityLabel(cap: string): string {
	if (cap === 'batch_split') return t('message.bubu.integrations.capBatchSplit');
	if (cap === 'form_urlencoded') return t('message.bubu.integrations.capFormUrlencoded');
	if (cap === 'custom_auth') return t('message.bubu.integrations.capCustomAuth');
	return '';
}

function getAdapterCapabilityBadges(adapter: AdapterMetadata) {
	const badges: string[] = [];
	const hasCustomAuth = (adapter.auth_modes || []).some((m) => m.builtin === false);
	if (hasCustomAuth) badges.push(t('message.bubu.integrations.capCustomAuth'));
	for (const cap of adapter.capabilities || []) {
		const lbl = resolveCapabilityLabel(cap);
		if (lbl && !badges.includes(lbl)) badges.push(lbl);
	}
	return badges;
}
</script>

<template>
	<CollapsibleCatalogSection
		v-if="adapters.length"
		:title="t('message.bubu.integrations.catalogTitle')"
		:subtitle="t('message.bubu.integrations.catalogSub', { entryPoint: 'bubusentry.inbound_adapters', pluginDir: 'plugins/inbound_adapters/' })"
		:plugin-count="adapters.length"
		:configured-count="configuredCount"
		storage-key="integrations"
	>
		<div class="bubu-plugin-grid">
			<PluginCatalogCard
				v-for="a in adapters"
				:key="a.adapter_type"
				:title="pluginName('integrations', a.adapter_type, a.display_name || a.adapter_type)"
				:description="pluginDescription('integrations', a.adapter_type, a.description)"
				:plugin-key="a.adapter_type"
				:accent-color="a.accent_color || '#3B82F6'"
				:clickable="canConfigure"
				:active="filterAdapter === a.adapter_type"
				@select="emit('create', a.adapter_type)"
			>
				<template #icon>
					<PluginIcon :icon-key="a.icon_key" :size="22" />
				</template>
				<template #tags>
					<el-tag v-if="a.source && a.source !== 'builtin'" size="small" type="success" effect="light">
						{{ t('message.bubu.integrations.extPackageTag') }}
					</el-tag>
					<el-tag size="small" effect="plain">{{ integrationCategoryLabel(a.adapter_type, a.category || t('message.bubu.integrations.defaultCategory')) }}</el-tag>
				</template>
				<template #extra>
					<el-tag
						v-for="badge in getAdapterCapabilityBadges(a)"
						:key="badge"
						size="small"
						type="info"
						effect="plain"
					>
						{{ badge }}
					</el-tag>
				</template>
				<template #footer-actions>
					<el-button
						link
						size="small"
						:type="filterAdapter === a.adapter_type ? 'warning' : 'info'"
						@click.stop="emit('toggle-filter', a.adapter_type)"
					>
						{{ filterAdapter === a.adapter_type ? t('message.bubu.integrations.clearFilterBtn') : t('message.bubu.integrations.filterByAdapterBtn') }}
					</el-button>
					<el-button v-if="canConfigure" link type="primary" size="small" @click.stop="emit('create', a.adapter_type)">
						{{ t('message.bubu.integrations.configureSourceBtn') }}
					</el-button>
				</template>
			</PluginCatalogCard>
		</div>
	</CollapsibleCatalogSection>
</template>

<style scoped lang="scss"></style>
