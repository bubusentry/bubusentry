<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	notificationApi,
	type ChannelPluginManifest,
	type IdentityProviderMeta,
	type NotificationChannelItem,
	type NotificationTemplateItem,
} from '/@/api/bubusentry/oncall';
import { incidentApi, type IncidentItem } from '/@/api/bubusentry/incident';
import { getBaseURL } from '/@/utils/baseUrl';
import { pluginBadge, pluginCallbackLabel } from '/@/utils/pluginI18n';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import NotificationChannelsTab from './NotificationChannelsTab.vue';
import NotificationTemplatesTab from './NotificationTemplatesTab.vue';
import NotificationLogsTab from './NotificationLogsTab.vue';
import NotificationPrefsTab from './NotificationPrefsTab.vue';
import ConfigHealthBanner from '/@/components/bubusentry/ConfigHealthBanner.vue';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);

const activeTab = useRouteTab<'channels' | 'templates' | 'logs' | 'prefs'>('channels', [
	'channels',
	'templates',
	'logs',
	'prefs',
]);

const plugins = ref<ChannelPluginManifest[]>([]);
const identityProviders = ref<IdentityProviderMeta[]>([]);
const channels = ref<NotificationChannelItem[]>([]);
const channelsTotal = ref(0);
const templates = ref<NotificationTemplateItem[]>([]);
const templatesTotal = ref(0);
const logsTotal = ref(0);
const recentIncidents = ref<IncidentItem[]>([]);

const channelsTabRef = ref<InstanceType<typeof NotificationChannelsTab> | null>(null);
const templatesTabRef = ref<InstanceType<typeof NotificationTemplatesTab> | null>(null);
const logsTabRef = ref<InstanceType<typeof NotificationLogsTab> | null>(null);
const prefsTabRef = ref<InstanceType<typeof NotificationPrefsTab> | null>(null);
const healthBannerRef = ref<InstanceType<typeof ConfigHealthBanner> | null>(null);
let hasLoadedChannelsOnce = false;

function handleSelectHealthTab(tab: string) {
	if (tab === 'channels' || tab === 'templates' || tab === 'logs' || tab === 'prefs') {
		activeTab.value = tab;
	}
}

const pluginMap = computed<Record<string, ChannelPluginManifest>>(() =>
	Object.fromEntries(plugins.value.map((p) => [p.channel_type, p]))
);

const templateEventOptions = computed(() => [
	{ value: 'all', label: t('message.bubu.notifications.eventAll') },
	{ value: 'incident.triggered', label: t('message.bubu.notifications.eventTriggered') },
	{ value: 'incident.escalated', label: t('message.bubu.notifications.eventEscalated') },
	{ value: 'incident.acknowledged', label: t('message.bubu.notifications.eventAcknowledged') },
	{ value: 'incident.resolved', label: t('message.bubu.notifications.eventResolved') },
]);
const templateEventLabel = computed<Record<string, string>>(() =>
	Object.fromEntries(templateEventOptions.value.map((o) => [o.value, o.label]))
);

function buildIdentityFormMap(
	providers: IdentityProviderMeta[],
	source: Record<string, any> | null | undefined
) {
	const next: Record<string, string> = {};
	const extMap = (source?.external_identities && typeof source.external_identities === 'object')
		? source.external_identities
		: {};
	for (const prov of providers) {
		const rawVal = extMap[prov.provider] ?? (prov.legacy_field ? source?.[prov.legacy_field] : '') ?? '';
		next[prov.provider] = String(rawVal || '').trim();
	}
	for (const [k, v] of Object.entries(extMap)) {
		if (!(k in next) && String(v || '').trim()) {
			next[k] = String(v).trim();
		}
	}
	return next;
}

function buildIdentitySubmitMap(
	providers: IdentityProviderMeta[],
	formMap: Record<string, string>
) {
	const out: Record<string, string> = {};
	for (const prov of providers) {
		out[prov.provider] = String(formMap[prov.provider] || '').trim();
	}
	for (const [k, v] of Object.entries(formMap)) {
		if (!(k in out)) {
			out[k] = String(v || '').trim();
		}
	}
	return out;
}

function getChannelAccent(channelType: string, mode?: string) {
	const manifest = pluginMap.value[channelType];
	if (manifest) {
		return {
			color: manifest.accent_color || (manifest.mode === 'long_connection' ? '#0EA5E9' : '#3B82F6'),
			badge: pluginBadge('notifications', channelType, manifest.badge || ''),
		};
	}
	return {
		color: mode === 'long_connection' ? '#0EA5E9' : '#3B82F6',
		badge: '',
	};
}

function getChannelCallbackMeta(row: NotificationChannelItem) {
	const manifest = pluginMap.value[row.channel_type];
	const tpl = row.callback_url_template || manifest?.callback_url_template || '';
	if (!tpl) return null;
	const label = pluginCallbackLabel('notifications', row.channel_type, row.callback_label || manifest?.callback_label || '');
	return {
		label,
		url: getBaseURL(tpl.replace('{channel_id}', String(row.id))),
	};
}

async function copyText(text: string) {
	try {
		await navigator.clipboard.writeText(text);
		ElMessage.success(t('message.bubu.domain.actions.copied'));
	} catch {
		ElMessage.info(text);
	}
}

async function fetchPlugins() {
	try {
		const res = await notificationApi.listPlugins();
		plugins.value = res.results || [];
		if (Array.isArray(res.identity_providers) && res.identity_providers.length > 0) {
			identityProviders.value = res.identity_providers;
		} else {
			const idRes = await notificationApi.listIdentityProviders();
			identityProviders.value = idRes.results || [];
		}
	} catch {
		// Fallback handled gracefully if endpoint unavailable
	}
}

async function fetchRecentIncidents() {
	try {
		const res = await incidentApi.list({ page_size: 20 });
		recentIncidents.value = res.results || [];
	} catch {
		recentIncidents.value = [];
	}
}

async function fetchAll() {
	await Promise.all([
		fetchPlugins(),
		fetchRecentIncidents(),
		templatesTabRef.value?.fetchTemplates(),
		channelsTabRef.value?.fetchChannels(),
		logsTabRef.value?.fetchLogs(),
	]);
}

function handleChannelsUpdated(list: NotificationChannelItem[], total: number) {
	channels.value = list;
	channelsTotal.value = total;
	if (hasLoadedChannelsOnce) {
		healthBannerRef.value?.refresh?.();
	}
	hasLoadedChannelsOnce = true;
}

function handleTemplatesUpdated(list: NotificationTemplateItem[], total: number) {
	templates.value = list;
	templatesTotal.value = total;
}

function clearActionItemFocusQuery() {
	const nextQuery = { ...route.query };
	delete nextQuery.action_item_id;
	delete nextQuery.action_title;
	router.replace({ path: route.path, query: nextQuery });
}

const lastAppliedQuerySig = ref('');

function applyRouteQuery(triggerFetch = false) {
	if (route.path !== '/bubusentry/notifications') return;
	const tab = String(route.query.tab || '').trim();
	const chRaw = route.query.channel;
	const aidRaw = route.query.action_item_id;
	const searchRaw = route.query.search;
	const hasDeepLink = Boolean(tab || chRaw || aidRaw || searchRaw);
	if (!hasDeepLink) return;

	const sig = JSON.stringify({
		tab,
		channel: chRaw ?? '',
		action_item_id: aidRaw ?? '',
		action_title: route.query.action_title ?? '',
		search: searchRaw ?? '',
	});
	if (triggerFetch && sig === lastAppliedQuerySig.value) return;
	lastAppliedQuerySig.value = sig;

	if (tab === 'channels' || tab === 'templates' || tab === 'logs' || tab === 'prefs') {
		activeTab.value = tab;
	}
	const filterPatch: { channel?: number | null; actionItemId?: number | null; actionTitle?: string; search?: string } = {};
	const ch = Number(chRaw);
	if (Number.isFinite(ch) && ch > 0) {
		filterPatch.channel = ch;
	} else if (tab === 'logs' && !('channel' in route.query)) {
		filterPatch.channel = null;
	}
	const aid = Number(aidRaw);
	if (Number.isFinite(aid) && aid > 0) {
		filterPatch.actionItemId = aid;
		filterPatch.actionTitle = String(route.query.action_title || '').trim();
	} else if (tab === 'logs' && !('action_item_id' in route.query)) {
		filterPatch.actionItemId = null;
		filterPatch.actionTitle = '';
	}
	if (typeof searchRaw === 'string') {
		filterPatch.search = searchRaw.trim();
	} else if (aid > 0) {
		filterPatch.search = '';
	}
	logsTabRef.value?.setDeepLinkFilters(filterPatch);
	if (triggerFetch && activeTab.value === 'logs') {
		logsTabRef.value?.fetchLogs(true);
	}
}

watch(activeTab, (tab) => {
	if (tab === 'prefs') prefsTabRef.value?.fetchMyPrefs();
});

watch(
	() => workspaceStore.activeWorkspaceId,
	() => fetchAll()
);

watch(
	() => [route.path, route.query.tab, route.query.channel, route.query.search, route.query.action_item_id, route.query.action_title],
	() => applyRouteQuery(true)
);

onActivated(() => {
	applyRouteQuery(true);
});

onMounted(async () => {
	applyRouteQuery(false);
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await fetchAll();
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.notifications.pageTitle') }}</h2>
				<p class="page-desc">{{ t('message.bubu.notifications.pageDesc') }}</p>
			</div>
			<el-button
				v-if="canConfigure && activeTab === 'channels'"
				type="primary"
				@click="channelsTabRef?.openCreateChannel()"
			>
				{{ t('message.bubu.notifications.newChannelBtn') }}
			</el-button>
			<el-button
				v-else-if="canConfigure && activeTab === 'templates'"
				type="primary"
				@click="templatesTabRef?.openCreateTemplate()"
			>
				{{ t('message.bubu.notifications.newTemplateBtn') }}
			</el-button>
		</header>

		<ConfigHealthBanner
			ref="healthBannerRef"
			domain="notifications"
			:can-configure="canConfigure"
			:active-tab="activeTab"
			@select-tab="handleSelectHealthTab"
		/>

		<el-tabs v-model="activeTab">
			<el-tab-pane :label="t('message.bubu.notifications.tabChannels', { count: channelsTotal })" name="channels">
				<NotificationChannelsTab
					ref="channelsTabRef"
					:plugins="plugins"
					:plugin-map="pluginMap"
					:templates="templates"
					:template-event-label="templateEventLabel"
					:can-configure="canConfigure"
					:get-channel-accent="getChannelAccent"
					:get-channel-callback-meta="getChannelCallbackMeta"
					:copy-text="copyText"
					@channels-updated="handleChannelsUpdated"
					@logs-refresh="logsTabRef?.fetchLogs()"
					@request-plugins="fetchPlugins"
				/>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.notifications.tabTemplates', { count: templatesTotal })" name="templates">
				<NotificationTemplatesTab
					ref="templatesTabRef"
					:recent-incidents="recentIncidents"
					:can-configure="canConfigure"
					:template-event-options="templateEventOptions"
					:template-event-label="templateEventLabel"
					@templates-updated="handleTemplatesUpdated"
				/>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.notifications.tabLogs', { count: logsTotal })" name="logs">
				<NotificationLogsTab
					ref="logsTabRef"
					:channels="channels"
					:can-handle="canHandle"
					@logs-updated="(total) => (logsTotal = total)"
					@clear-action-focus="clearActionItemFocusQuery"
				/>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.notifications.tabPrefs')" name="prefs">
				<NotificationPrefsTab
					ref="prefsTabRef"
					:plugins="plugins"
					:identity-providers="identityProviders"
					:build-identity-form-map="buildIdentityFormMap"
					:build-identity-submit-map="buildIdentitySubmitMap"
					@profile-updated="healthBannerRef?.refresh?.()"
				/>
			</el-tab-pane>
		</el-tabs>

		<el-alert type="info" :closable="false" show-icon style="margin-top: 12px">
			<template #title>
				<span>{{ t('message.bubu.notifications.identitySyncHint') }}</span>
				<el-button link type="primary" size="small" @click="router.push('/system/identity')" style="margin-left: 8px">
					{{ t('message.bubu.notifications.goIdentitySyncBtn') }}
				</el-button>
				<el-button link type="primary" size="small" @click="router.push('/system/user')">
					{{ t('message.bubu.notifications.goUserMgmtBtn') }}
				</el-button>
			</template>
		</el-alert>
	</div>
</template>

<style scoped lang="scss">
.bubusentry-page {
	padding: 20px 22px;
	min-height: calc(100vh - 96px);
}
.page-head {
	display: flex;
	align-items: flex-start;
	justify-content: space-between;
	gap: 12px;
	margin-bottom: 14px;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 600;
}
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
}
</style>
