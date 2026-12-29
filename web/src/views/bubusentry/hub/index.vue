<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import { integrationApi } from '/@/api/bubusentry/integration';
import { heartbeatApi } from '/@/api/bubusentry/alert';
import { notificationApi } from '/@/api/bubusentry/oncall';
import { enrichmentApi } from '/@/api/bubusentry/enrichment';
import { openplatformApi } from '/@/api/bubusentry/openplatform';
import { aiopsApi } from '/@/api/bubusentry/aiops';
import { identityApi } from '/@/api/bubusentry/identity';
import { useWorkspaceStore } from '/@/stores/workspace';
import PluginIcon from '/@/components/bubusentry/PluginIcon.vue';
import { pluginName } from '/@/utils/pluginI18n';

const { t } = useI18n();
const router = useRouter();
const workspaceStore = useWorkspaceStore();

const canConfigure = computed(() => Boolean(workspaceStore.activeCapabilities?.can_configure));
const canManageIdentity = computed(() => workspaceStore.isPlatformSuperuser);

function openCard(card: HubCard) {
	if (card.key === 'identity' && !canManageIdentity.value) {
		ElMessage.warning({ message: t('message.bubu.hub.identityAdminOnlyWarn'), grouping: true });
		return;
	}
	router.push(card.route);
}

const loading = ref(false);
const activeCategory = ref<'all' | 'inbound' | 'heartbeat' | 'sync' | 'notify' | 'outbound' | 'ai' | 'identity'>('all');

type PluginTagRef = { type: string; fallback: string };

const stats = reactive({
	integrationsTotal: 0,
	integrationsPlugins: 0,
	integrationTags: [] as PluginTagRef[],
	heartbeatsTotal: 0,
	heartbeatsFiring: 0,
	channelsTotal: 0,
	channelPlugins: 0,
	channelTags: [] as PluginTagRef[],
	cmdbSourcesTotal: 0,
	cmdbAssetsTotal: 0,
	cmdbPlugins: 0,
	cmdbTags: [] as PluginTagRef[],
	outboundTotal: 0,
	apiKeysTotal: 0,
	outboundPlugins: 0,
	outboundTags: [] as PluginTagRef[],
	aiProvidersTotal: 0,
	agentToolsTotal: 0,
	aiPlugins: 0,
	aiTags: [] as PluginTagRef[],
	identityTotal: null as number | null,
	identityPlugins: 0,
	identityTags: [] as PluginTagRef[],
});

const defaultIdentityTags = computed(() => [
	t('message.bubu.hub.identityTagWecom'),
	t('message.bubu.hub.identityTagFeishu'),
	t('message.bubu.hub.identityTagDingtalk'),
	'LDAP / AD',
	t('message.bubu.hub.identityTagHttp'),
]);

interface HubCard {
	key: string;
	iconKey: string;
	category: 'inbound' | 'heartbeat' | 'sync' | 'notify' | 'outbound' | 'ai' | 'identity';
	categoryLabel: string;
	title: string;
	scopeLabel: string;
	scopeType: 'info' | 'warning';
	accent: string;
	description: string;
	primaryMetric: string;
	secondaryMetric: string;
	pluginCount: number;
	tags: string[];
	route: string;
	actionText: string;
	secondaryRoute?: { path: string; query?: Record<string, string>; label: string };
}

const cards = computed<HubCard[]>(() => [
	{
		key: 'integrations',
		iconKey: 'bell',
		category: 'inbound',
		categoryLabel: t('message.bubu.hub.catInbound'),
		title: t('message.bubu.hub.integrationsTitle'),
		scopeLabel: t('message.bubu.hub.scopeWorkspace'),
		scopeType: 'info',
		accent: '#2563EB',
		description: t('message.bubu.hub.integrationsDesc'),
		primaryMetric: t('message.bubu.hub.integrationsPrimary', { count: stats.integrationsTotal }),
		secondaryMetric: t('message.bubu.hub.integrationsSecondary', { count: stats.integrationsPlugins }),
		pluginCount: stats.integrationsPlugins,
		tags: stats.integrationTags.slice(0, 6).map((item) => pluginName('integrations', item.type, item.fallback)),
		route: '/bubusentry/integrations',
		actionText: t('message.bubu.hub.integrationsAction'),
	},
	{
		key: 'heartbeats',
		iconKey: 'activity',
		category: 'heartbeat',
		categoryLabel: t('message.bubu.hub.catHeartbeat'),
		title: t('message.bubu.hub.heartbeatsTitle'),
		scopeLabel: t('message.bubu.hub.scopeWorkspace'),
		scopeType: 'info',
		accent: '#E11D48',
		description: t('message.bubu.hub.heartbeatsDesc'),
		primaryMetric: t('message.bubu.hub.heartbeatsPrimary', { count: stats.heartbeatsTotal }),
		secondaryMetric:
			stats.heartbeatsFiring > 0
				? t('message.bubu.hub.heartbeatsFiring', { count: stats.heartbeatsFiring })
				: t('message.bubu.hub.heartbeatsHealthy'),
		pluginCount: 1,
		tags: ['Prometheus Watchdog', 'HTTP Ping', t('message.bubu.hub.tagCronLiveness')],
		route: '/bubusentry/heartbeats',
		actionText: t('message.bubu.hub.heartbeatsAction'),
	},
	{
		key: 'notifications',
		iconKey: 'chat',
		category: 'notify',
		categoryLabel: t('message.bubu.hub.catNotify'),
		title: t('message.bubu.hub.notificationsTitle'),
		scopeLabel: t('message.bubu.hub.scopeWorkspace'),
		scopeType: 'info',
		accent: '#059669',
		description: t('message.bubu.hub.notificationsDesc'),
		primaryMetric: t('message.bubu.hub.notificationsPrimary', { count: stats.channelsTotal }),
		secondaryMetric: t('message.bubu.hub.notificationsSecondary', { count: stats.channelPlugins }),
		pluginCount: stats.channelPlugins,
		tags: stats.channelTags.slice(0, 6).map((item) => pluginName('notifications', item.type, item.fallback)),
		route: '/bubusentry/notifications',
		actionText: t('message.bubu.hub.notificationsAction'),
	},
	{
		key: 'cmdb',
		iconKey: 'database',
		category: 'sync',
		categoryLabel: t('message.bubu.hub.catSync'),
		title: t('message.bubu.hub.cmdbTitle'),
		scopeLabel: t('message.bubu.hub.scopeWorkspace'),
		scopeType: 'info',
		accent: '#0EA5E9',
		description: t('message.bubu.hub.cmdbDesc'),
		primaryMetric: t('message.bubu.hub.cmdbPrimary', { count: stats.cmdbSourcesTotal }),
		secondaryMetric: t('message.bubu.hub.cmdbSecondary', { count: stats.cmdbAssetsTotal }),
		pluginCount: stats.cmdbPlugins,
		tags: stats.cmdbTags.slice(0, 6).map((item) => pluginName('cmdb', item.type, item.fallback)),
		route: '/bubusentry/cmdb',
		actionText: t('message.bubu.hub.cmdbAction'),
		secondaryRoute: { path: '/bubusentry/enrichments', label: t('message.bubu.hub.cmdbSecondaryLink') },
	},
	{
		key: 'openplatform',
		iconKey: 'link',
		category: 'outbound',
		categoryLabel: t('message.bubu.hub.catOutbound'),
		title: t('message.bubu.hub.outboundTitle'),
		scopeLabel: t('message.bubu.hub.scopeWorkspace'),
		scopeType: 'info',
		accent: '#D97706',
		description: t('message.bubu.hub.outboundDesc'),
		primaryMetric: t('message.bubu.hub.outboundPrimary', { count: stats.outboundTotal }),
		secondaryMetric: t('message.bubu.hub.outboundSecondary', { count: stats.apiKeysTotal }),
		pluginCount: stats.outboundPlugins,
		tags: stats.outboundTags.slice(0, 6).map((item) => pluginName('openplatform', item.type, item.fallback)),
		route: '/bubusentry/openplatform',
		actionText: t('message.bubu.hub.outboundAction'),
	},
	{
		key: 'aiops',
		iconKey: 'sparkles',
		category: 'ai',
		categoryLabel: t('message.bubu.hub.catAi'),
		title: t('message.bubu.hub.aiTitle'),
		scopeLabel: t('message.bubu.hub.scopeWorkspace'),
		scopeType: 'info',
		accent: '#7C3AED',
		description: t('message.bubu.hub.aiDesc'),
		primaryMetric: t('message.bubu.hub.aiPrimary', { count: stats.aiProvidersTotal }),
		secondaryMetric: t('message.bubu.hub.aiSecondary', { count: stats.agentToolsTotal }),
		pluginCount: stats.aiPlugins,
		tags: [...stats.aiTags.map((item) => pluginName('aiops', item.type, item.fallback)), 'MCP Server'].slice(0, 6),
		route: '/bubusentry/aiops/providers',
		actionText: t('message.bubu.hub.aiAction'),
		secondaryRoute: { path: '/bubusentry/aiops/config', label: t('message.bubu.hub.aiSecondaryLink') },
	},
	{
		key: 'identity',
		iconKey: 'users',
		category: 'identity',
		categoryLabel: t('message.bubu.hub.catIdentity'),
		title: t('message.bubu.hub.identityTitle'),
		scopeLabel: t('message.bubu.hub.scopeGlobalSystem'),
		scopeType: 'warning',
		accent: '#475569',
		description: t('message.bubu.hub.identityDesc'),
		primaryMetric:
			stats.identityTotal !== null
				? t('message.bubu.hub.identityPrimary', { count: stats.identityTotal })
				: t('message.bubu.hub.identityAdminOnlyMetric'),
		secondaryMetric: t('message.bubu.hub.identitySecondary', { count: stats.identityPlugins || 5 }),
		pluginCount: stats.identityPlugins || 5,
		tags: (
			stats.identityTags.length > 0
				? stats.identityTags.map((item) => pluginName('identity', item.type, item.fallback))
				: defaultIdentityTags.value
		).slice(0, 6),
		route: '/system/identity',
		actionText: t('message.bubu.hub.identityAction'),
	},
]);

const filteredCards = computed(() =>
	activeCategory.value === 'all' ? cards.value : cards.value.filter((c) => c.category === activeCategory.value)
);

const totalConfiguredInstances = computed(
	() =>
		stats.integrationsTotal +
		stats.heartbeatsTotal +
		stats.channelsTotal +
		stats.cmdbSourcesTotal +
		stats.outboundTotal +
		stats.aiProvidersTotal +
		stats.agentToolsTotal +
		(stats.identityTotal || 0)
);

const totalRegisteredPlugins = computed(
	() =>
		stats.integrationsPlugins +
		stats.channelPlugins +
		stats.cmdbPlugins +
		stats.outboundPlugins +
		stats.aiPlugins +
		(stats.identityPlugins || 5)
);

async function fetchOverview() {
	loading.value = true;
	try {
		const [
			rAdapters,
			rIntegrations,
			rHeartbeats,
			rHeartbeatsFiring,
			rChannelPlugins,
			rChannels,
			rCmdbPlugins,
			rCmdbSources,
			rCmdbAssets,
			rOutboundCatalog,
			rConnectors,
			rApiKeys,
			rAiCatalog,
			rAiProviders,
			rAgentTools,
			rIdentityPlugins,
			rIdentityProviders,
		] = await Promise.allSettled([
			integrationApi.listAdapters(),
			integrationApi.list({ page: 1, page_size: 1 }),
			heartbeatApi.list({ page: 1, page_size: 1 }),
			heartbeatApi.list({ page: 1, page_size: 1, status: 'firing' }),
			notificationApi.listPlugins(),
			notificationApi.listChannels({ page: 1, page_size: 1 }),
			enrichmentApi.listCmdbPlugins(),
			enrichmentApi.listCmdbSources({ page: 1, page_size: 1 }),
			enrichmentApi.listCmdbAssets({ page: 1, page_size: 1 }),
			openplatformApi.catalog(),
			openplatformApi.listConnectors({ page: 1, page_size: 1 }),
			canConfigure.value ? openplatformApi.listApiKeys({ page: 1, page_size: 1 }) : Promise.resolve({ count: 0, results: [] } as any),
			aiopsApi.catalog(),
			aiopsApi.listProviders({ page: 1, page_size: 1 }),
			aiopsApi.listAgentTools({ page: 1, page_size: 1 }),
			canManageIdentity.value ? identityApi.listPlugins() : Promise.resolve(null),
			canManageIdentity.value ? identityApi.listProviders({ page: 1, page_size: 1 }) : Promise.resolve(null),
		]);

		if (rAdapters.status === 'fulfilled') {
			const list = rAdapters.value.adapters || [];
			stats.integrationsPlugins = list.length;
			stats.integrationTags = list.map((a) => ({ type: a.adapter_type, fallback: a.display_name }));
		}
		if (rIntegrations.status === 'fulfilled') {
			stats.integrationsTotal = rIntegrations.value.count || 0;
		}
		if (rHeartbeats.status === 'fulfilled') {
			stats.heartbeatsTotal = rHeartbeats.value.count || 0;
		}
		if (rHeartbeatsFiring.status === 'fulfilled') {
			stats.heartbeatsFiring = rHeartbeatsFiring.value.count || 0;
		}
		if (rChannelPlugins.status === 'fulfilled') {
			const list = rChannelPlugins.value.results || [];
			stats.channelPlugins = list.length;
			stats.channelTags = list.map((p) => ({ type: p.channel_type, fallback: p.name }));
		}
		if (rChannels.status === 'fulfilled') {
			stats.channelsTotal = rChannels.value.count || 0;
		}
		if (rCmdbPlugins.status === 'fulfilled') {
			const list = rCmdbPlugins.value.plugins || [];
			stats.cmdbPlugins = list.length;
			stats.cmdbTags = list.map((p) => ({ type: p.plugin_type, fallback: p.display_name }));
		}
		if (rCmdbSources.status === 'fulfilled') {
			stats.cmdbSourcesTotal = rCmdbSources.value.count || 0;
		}
		if (rCmdbAssets.status === 'fulfilled') {
			stats.cmdbAssetsTotal = rCmdbAssets.value.count || 0;
		}
		if (rOutboundCatalog.status === 'fulfilled') {
			const list = rOutboundCatalog.value.plugins || [];
			stats.outboundPlugins = list.length;
			stats.outboundTags = list.map((p) => ({ type: p.plugin_type, fallback: p.display_name }));
		}
		if (rConnectors.status === 'fulfilled') {
			stats.outboundTotal = rConnectors.value.count || 0;
		}
		if (rApiKeys.status === 'fulfilled') {
			stats.apiKeysTotal = rApiKeys.value.count || 0;
		}
		if (rAiCatalog.status === 'fulfilled') {
			const list = rAiCatalog.value.plugins || [];
			stats.aiPlugins = list.length;
			stats.aiTags = list.map((p) => ({ type: p.plugin_type, fallback: p.display_name }));
		}
		if (rAiProviders.status === 'fulfilled') {
			stats.aiProvidersTotal = rAiProviders.value.count || 0;
		}
		if (rAgentTools.status === 'fulfilled') {
			stats.agentToolsTotal = rAgentTools.value.count || 0;
		}
		if (rIdentityPlugins.status === 'fulfilled' && rIdentityPlugins.value) {
			const list = rIdentityPlugins.value.results || [];
			stats.identityPlugins = list.length;
			stats.identityTags = list.map((p) => ({ type: p.plugin_type, fallback: p.display_name }));
		}
		if (rIdentityProviders.status === 'fulfilled' && rIdentityProviders.value) {
			stats.identityTotal = rIdentityProviders.value.count || 0;
		} else {
			stats.identityTotal = null;
		}
	} finally {
		loading.value = false;
	}
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		if (wsId) fetchOverview();
	}
);

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await fetchOverview();
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.hub.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.hub.pageDesc') }}
				</p>
			</div>
			<div class="head-stats">
				<div class="stat-pill">
					<span class="stat-num">{{ totalRegisteredPlugins }}</span>
					<span class="stat-label">{{ t('message.bubu.hub.registeredPlugins') }}</span>
				</div>
				<div class="stat-pill">
					<span class="stat-num">{{ totalConfiguredInstances }}</span>
					<span class="stat-label">{{ t('message.bubu.hub.activeInstances') }}</span>
				</div>
				<el-button :loading="loading" @click="fetchOverview">{{ t('message.bubu.hub.refreshBtn') }}</el-button>
			</div>
		</header>

		<div class="filter-bar">
			<el-radio-group v-model="activeCategory" size="small">
				<el-radio-button value="all">{{ t('message.bubu.hub.catAll') }}</el-radio-button>
				<el-radio-button value="inbound">{{ t('message.bubu.hub.catInbound') }}</el-radio-button>
				<el-radio-button value="heartbeat">{{ t('message.bubu.hub.catHeartbeat') }}</el-radio-button>
				<el-radio-button value="notify">{{ t('message.bubu.hub.catNotify') }}</el-radio-button>
				<el-radio-button value="sync">{{ t('message.bubu.hub.catSync') }}</el-radio-button>
				<el-radio-button value="outbound">{{ t('message.bubu.hub.catOutbound') }}</el-radio-button>
				<el-radio-button value="ai">{{ t('message.bubu.hub.catAi') }}</el-radio-button>
				<el-radio-button value="identity">{{ t('message.bubu.hub.catIdentity') }}</el-radio-button>
			</el-radio-group>
		</div>

		<section v-loading="loading" class="hub-grid">
			<article
				v-for="card in filteredCards"
				:key="card.key"
				class="hub-card"
				@click="openCard(card)"
			>
				<div class="hub-card-top">
					<div class="hub-card-title-row">
						<div
							class="hub-icon-box"
							:style="{
								backgroundColor: `${card.accent}14`,
								color: card.accent,
							}"
						>
							<PluginIcon :icon-key="card.iconKey" :size="20" />
						</div>
						<h3 class="hub-card-title">{{ card.title }}</h3>
					</div>
					<el-tag size="small" :type="card.scopeType" effect="plain">{{ card.scopeLabel }}</el-tag>
				</div>

				<p class="hub-card-desc" :title="card.description">{{ card.description }}</p>

				<div class="hub-metrics">
					<div class="metric-main">{{ card.primaryMetric }}</div>
					<div class="metric-sub">{{ card.secondaryMetric }}</div>
				</div>

				<div v-if="card.tags.length > 0" class="hub-tags">
					<el-tag v-for="tag in card.tags" :key="tag" size="small" type="info" effect="light">
						{{ tag }}
					</el-tag>
				</div>

				<div class="hub-card-foot">
					<el-button
						v-if="card.secondaryRoute"
						link
						size="small"
						@click.stop="router.push({ path: card.secondaryRoute.path, query: card.secondaryRoute.query })"
					>
						{{ card.secondaryRoute.label }}
					</el-button>
					<span v-else />
					<el-button type="primary" link size="small" @click.stop="openCard(card)">
						{{ card.actionText }} →
					</el-button>
				</div>
			</article>
		</section>

		<el-alert type="info" :closable="false" show-icon>
			<template #title>
				<span>
					<b>{{ t('message.bubu.hub.extensionNoticeTitle') }}</b>
					{{ t('message.bubu.hub.extensionNoticeBody', { entryPoints: 'entry_points', pluginDir: 'backend/plugins/' }) }}
				</span>
			</template>
		</el-alert>
	</div>
</template>

<style scoped>
.bubusentry-page {
	padding: 18px 22px;
	display: flex;
	flex-direction: column;
	gap: 16px;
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
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #64748b);
	max-width: 780px;
}
.head-stats {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
}
.stat-pill {
	display: flex;
	align-items: baseline;
	gap: 6px;
	padding: 6px 12px;
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
}
.stat-num {
	font-size: 17px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.stat-label {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.filter-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
}
.hub-grid {
	display: grid;
	grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
	gap: 14px;
}
.hub-card {
	background: var(--ah-surface-subtle, #fafbfc);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 10px;
	padding: 16px 18px;
	display: flex;
	flex-direction: column;
	gap: 10px;
	cursor: pointer;
	transition: all 0.16s ease;
}
.hub-card:hover {
	background: var(--ah-surface, #ffffff);
	border-color: #18181b;
	box-shadow: 0 6px 18px rgba(15, 23, 42, 0.06);
	transform: translateY(-1px);
}
.hub-card-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
}
.hub-card-title-row {
	display: flex;
	align-items: center;
	gap: 10px;
}
.hub-icon-box {
	width: 38px;
	height: 38px;
	border-radius: 10px;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	flex-shrink: 0;
}
.hub-card-title {
	margin: 0;
	font-size: 15.5px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.hub-card-desc {
	margin: 0;
	font-size: 12.5px;
	color: var(--ah-ink-muted, #64748b);
	line-height: 1.5;
	min-height: 36px;
	max-height: calc(2 * 1.5em);
	display: -webkit-box;
	-webkit-line-clamp: 2;
	-webkit-box-orient: vertical;
	overflow: hidden;
	word-break: break-word;
}
.hub-metrics {
	display: flex;
	align-items: baseline;
	justify-content: space-between;
	padding: 8px 12px;
	background: var(--ah-surface-subtle, #f8fafc);
	border-radius: 8px;
	gap: 8px;
}
.metric-main {
	font-size: 14px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.metric-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.hub-tags {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
	min-height: 24px;
}
.hub-card-foot {
	display: flex;
	align-items: center;
	justify-content: space-between;
	padding-top: 8px;
	border-top: 1px dashed var(--ah-border, #e5e7eb);
	margin-top: auto;
}
</style>
