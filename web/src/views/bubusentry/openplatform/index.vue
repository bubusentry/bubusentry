<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import {
	openplatformApi,
	type ApiKeyScopeMeta,
	type OutboundDeliveryItem,
	type OutboundEventTypeMeta,
	type OutboundPluginMeta,
} from '/@/api/bubusentry/openplatform';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import { getBaseURL } from '/@/utils/baseUrl';
import { outboundEventGroupLabel, outboundEventLabel } from '/@/utils/pluginI18n';
import OpenplatformConnectorsTab from './OpenplatformConnectorsTab.vue';
import OpenplatformDeliveriesTab from './OpenplatformDeliveriesTab.vue';
import OpenplatformApiKeysTab from './OpenplatformApiKeysTab.vue';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const activeTab = useRouteTab<'connectors' | 'deliveries' | 'apikeys'>('connectors', [
	'connectors',
	'deliveries',
	'apikeys',
]);

const plugins = ref<OutboundPluginMeta[]>([]);
const eventTypes = ref<OutboundEventTypeMeta[]>([]);
const apiKeyScopes = ref<ApiKeyScopeMeta[]>([]);
const connTotal = ref(0);
const auditTotalCount = ref(0);
const akTotal = ref(0);

const connectorsTabRef = ref<InstanceType<typeof OpenplatformConnectorsTab> | null>(null);
const deliveriesTabRef = ref<InstanceType<typeof OpenplatformDeliveriesTab> | null>(null);
const apiKeysTabRef = ref<InstanceType<typeof OpenplatformApiKeysTab> | null>(null);

const groupedEventTypes = computed(() => {
	const map: Record<string, OutboundEventTypeMeta[]> = {};
	for (const ev of eventTypes.value) {
		const groupName = outboundEventGroupLabel(ev.code, ev.group);
		if (!map[groupName]) map[groupName] = [];
		map[groupName].push({
			...ev,
			group: groupName,
			label: outboundEventLabel(ev.code, ev.label),
		});
	}
	return Object.entries(map);
});

const eventLabelMap = computed(() => {
	const m: Record<string, string> = {};
	for (const ev of eventTypes.value) m[ev.code] = outboundEventLabel(ev.code, ev.label);
	m['connector.ping'] = t('message.bubu.openplatform.eventPing');
	return m;
});

const apiBaseUrl = computed(() => {
	const raw = getBaseURL() || window.location.origin;
	return raw.replace(/\/$/, '');
});

async function copyText(text: string, label?: string) {
	try {
		await navigator.clipboard.writeText(text);
		ElMessage.success(label || t('message.bubu.domain.actions.copied'));
	} catch {
		ElMessage.info(t('message.bubu.domain.actions.copyFailed'));
	}
}

async function fetchCatalog() {
	const res = await openplatformApi.catalog();
	plugins.value = res.plugins || [];
	eventTypes.value = res.event_types || [];
	apiKeyScopes.value = res.api_key_scopes || [];
}

function handleJumpToDeliveries(connectorName: string) {
	activeTab.value = 'deliveries';
	deliveriesTabRef.value?.filterByConnector(connectorName);
}

function handleShowDelivery(del: OutboundDeliveryItem) {
	deliveriesTabRef.value?.showDeliveryAudit(del);
}

function openExternalDocs(path: string) {
	window.open(`${apiBaseUrl.value}${path}`, '_blank');
}

async function refreshAll() {
	await Promise.all([
		connectorsTabRef.value?.fetchConnectors(true),
		deliveriesTabRef.value?.fetchDeliveries(true),
		apiKeysTabRef.value?.fetchApiKeys(true),
	]);
}

watch(
	() => workspaceStore.activeWorkspaceId,
	() => refreshAll()
);

function handleLegacyRouteRedirect(): boolean {
	const tabParam = String(route.query.tab || '');
	if (tabParam === 'insights') {
		const sub = String(route.query.sub || '');
		if (sub === 'runs' || String(route.query.adopted || '') === '1') {
			router.replace({
				path: '/bubusentry/aiops/runs',
				query: String(route.query.adopted || '') === '1' ? { adopted: '1' } : undefined,
			});
		} else {
			router.replace({
				path: '/bubusentry/aiops/config',
				query: sub ? { tab: sub } : undefined,
			});
		}
		return true;
	}
	if (['connectors', 'deliveries', 'apikeys'].includes(tabParam)) {
		activeTab.value = tabParam as any;
	}
	return false;
}

watch(
	() => route.query.tab,
	() => {
		handleLegacyRouteRedirect();
	}
);

onMounted(async () => {
	if (handleLegacyRouteRedirect()) return;
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await fetchCatalog();
	await refreshAll();
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.openplatform.pageTitle') }}</h2>
				<p class="page-desc">{{ t('message.bubu.openplatform.pageDesc') }}</p>
			</div>
			<div style="display: flex; gap: 8px; flex-wrap: wrap">
				<el-button plain @click="router.push('/bubusentry/hub/overview')">{{ t('message.bubu.openplatform.backToHubBtn') }}</el-button>
				<el-button @click="openExternalDocs('/api/docs/')">{{ t('message.bubu.openplatform.swaggerDocsBtn') }}</el-button>
				<el-button @click="openExternalDocs('/api/schema/')">{{ t('message.bubu.openplatform.openApiJsonBtn') }}</el-button>
				<el-button v-if="canConfigure && activeTab === 'apikeys'" type="primary" @click="apiKeysTabRef?.openCreateApiKey()">
					{{ t('message.bubu.openplatform.issueApiKeyBtn') }}
				</el-button>
				<el-button v-else-if="canConfigure" type="primary" @click="connectorsTabRef?.openCreateConnector()">
					{{ t('message.bubu.openplatform.newConnectorBtn') }}
				</el-button>
			</div>
		</header>

		<div class="surface-box">
			<el-tabs v-model="activeTab">
				<el-tab-pane :label="t('message.bubu.openplatform.tabConnectors', { count: connTotal })" name="connectors">
					<OpenplatformConnectorsTab
						ref="connectorsTabRef"
						:plugins="plugins"
						:grouped-event-types="groupedEventTypes"
						:event-label-map="eventLabelMap"
						:can-configure="canConfigure"
						@update:total="(v) => (connTotal = v)"
						@jump-deliveries="handleJumpToDeliveries"
						@show-delivery="handleShowDelivery"
						@refresh-deliveries="deliveriesTabRef?.fetchDeliveries()"
					/>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.openplatform.tabDeliveries', { count: auditTotalCount })" name="deliveries">
					<OpenplatformDeliveriesTab
						ref="deliveriesTabRef"
						:event-label-map="eventLabelMap"
						:can-configure="canConfigure"
						@update:total="(v) => (auditTotalCount = v)"
						@refresh-connectors="connectorsTabRef?.fetchConnectors()"
					/>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.openplatform.tabApiKeys', { count: akTotal })" name="apikeys">
					<OpenplatformApiKeysTab
						ref="apiKeysTabRef"
						:api-key-scopes="apiKeyScopes"
						:api-base-url="apiBaseUrl"
						:can-configure="canConfigure"
						:copy-text="copyText"
						@update:total="(v) => (akTotal = v)"
					/>
				</el-tab-pane>
			</el-tabs>
		</div>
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
	margin-bottom: 16px;
	gap: 12px;
	flex-wrap: wrap;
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
.surface-box {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: 10px;
	padding: 16px;
}
</style>
