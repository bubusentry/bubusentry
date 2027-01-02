<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { integrationApi, type AdapterMetadata, type IntegrationItem } from '/@/api/bubusentry/integration';
import {
	integrationAuthModeLabel,
	integrationCategoryLabel,
	pluginDescription,
	pluginName,
} from '/@/utils/pluginI18n';
import { useWorkspaceStore } from '/@/stores/workspace';
import DryRunDebugger from './DryRunDebugger.vue';
import IntegrationSecretBanner, { type SecretBannerState } from './IntegrationSecretBanner.vue';
import IntegrationAdapterCatalog from './IntegrationAdapterCatalog.vue';
import IntegrationRotateDialog from './IntegrationRotateDialog.vue';
import IntegrationInstancesTable from './IntegrationInstancesTable.vue';
import IntegrationFormDialog from './IntegrationFormDialog.vue';
import ConfigHealthBanner from '/@/components/bubusentry/ConfigHealthBanner.vue';
import PipelineSimulatorDrawer from '/@/components/bubusentry/PipelineSimulatorDrawer.vue';

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const loading = ref(false);
const integrations = ref<IntegrationItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const adapters = ref<AdapterMetadata[]>([]);
const filterAdapter = ref<string>('');
const searchKeyword = ref('');

const secretBanner = ref<SecretBannerState | null>(null);
const secretBannerRef = ref<InstanceType<typeof IntegrationSecretBanner> | null>(null);
const formDialogRef = ref<InstanceType<typeof IntegrationFormDialog> | null>(null);
const rotateDialogRef = ref<InstanceType<typeof IntegrationRotateDialog> | null>(null);
const simulatorDrawerRef = ref<InstanceType<typeof PipelineSimulatorDrawer> | null>(null);
const healthBannerRef = ref<InstanceType<typeof ConfigHealthBanner> | null>(null);

const debuggerVisible = ref(false);
const activeIntegration = ref<IntegrationItem | null>(null);

const adapterMap = computed<Record<string, AdapterMetadata>>(() =>
	Object.fromEntries(adapters.value.map((a) => [a.adapter_type, a]))
);

function hasAdapterCapability(
	row: { adapter_type: string; adapter_capabilities?: string[] } | null | undefined,
	map: Record<string, AdapterMetadata>,
	capability: string
) {
	if (!row) return false;
	const meta = map[row.adapter_type];
	const caps = meta?.capabilities ?? row.adapter_capabilities ?? [];
	return Array.isArray(caps) && caps.includes(capability);
}

function getAdapterMeta(adapterType: string, row?: IntegrationItem) {
	const meta = adapterMap.value[adapterType];
	return {
		color: meta?.accent_color || row?.adapter_accent_color || '#3B82F6',
		category: integrationCategoryLabel(adapterType, meta?.category || t('message.bubu.integrations.defaultCategory')),
		displayName: pluginName('integrations', adapterType, meta?.display_name || row?.adapter_display_name || adapterType),
		desc: pluginDescription('integrations', adapterType, meta?.description || t('message.bubu.integrations.defaultAdapterDesc')),
		iconKey: meta?.icon_key || row?.adapter_icon_key || 'webhook',
	};
}

function getAuthModeLabel(row: IntegrationItem) {
	const meta = adapterMap.value[row.adapter_type];
	const modes = Array.isArray(meta?.auth_modes) ? meta!.auth_modes : [];
	const spec = modes.find((m) => m.key === row.auth_mode) || null;
	return integrationAuthModeLabel(row.auth_mode, row.auth_mode_label || spec?.label || row.auth_mode);
}

function toggleAdapterFilter(adapterType: string) {
	filterAdapter.value = filterAdapter.value === adapterType ? '' : adapterType;
	fetchData(true);
}

function generateRandomToken(): string {
	const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-';
	const bytes = new Uint8Array(28);
	if (typeof crypto !== 'undefined' && crypto.getRandomValues) {
		crypto.getRandomValues(bytes);
	} else {
		for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
	}
	let body = '';
	for (const b of bytes) body += chars[b % chars.length];
	return `bs_sec_${body}`;
}

async function fetchData(resetPage = false) {
	if (resetPage) page.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: page.value, page_size: pageSize.value };
		if (filterAdapter.value) params.adapter_type = filterAdapter.value;
		if (searchKeyword.value.trim()) params.search = searchKeyword.value.trim();
		const res = await integrationApi.list(params);
		integrations.value = res.results || [];
		total.value = res.count || 0;
	} finally {
		loading.value = false;
	}
}

async function initPage() {
	if (!workspaceStore.loaded) {
		await workspaceStore.fetchPermissions();
	}
	const [adapterRes] = await Promise.all([integrationApi.listAdapters(), fetchData()]);
	adapters.value = adapterRes.adapters || [];
}

watch(
	() => workspaceStore.activeWorkspaceId,
	() => {
		fetchData(true);
	}
);

onMounted(initPage);

function handleCreated(created: IntegrationItem) {
	if (created.plain_secret) {
		secretBanner.value = {
			id: created.id,
			name: created.name,
			webhookUrl: created.webhook_url,
			secret: created.plain_secret,
		};
		secretBannerRef.value?.resetEditing();
	}
	fetchData();
}

function handleUpdated(updated: IntegrationItem) {
	if (secretBanner.value?.id === updated.id) {
		secretBanner.value = {
			...secretBanner.value,
			name: updated.name,
			webhookUrl: updated.webhook_url,
			secret: updated.plain_secret || secretBanner.value.secret,
		};
	}
	fetchData();
	healthBannerRef.value?.refresh?.();
}

async function toggleActive(item: IntegrationItem) {
	await integrationApi.update(item.id, { is_active: item.is_active });
	ElMessage.success(
		item.is_active ? t('message.bubu.integrations.msgEnabled') : t('message.bubu.integrations.msgDisabled')
	);
	healthBannerRef.value?.refresh?.();
}

function handleCredentialsRotated(banner: SecretBannerState) {
	secretBanner.value = banner;
	secretBannerRef.value?.resetEditing();
	fetchData();
	healthBannerRef.value?.refresh?.();
}

async function handleDelete(item: IntegrationItem) {
	await ElMessageBox.confirm(
		t('message.bubu.integrations.confirmDeleteMsg', { name: item.name }),
		t('message.bubu.integrations.confirmDeleteTitle'),
		{ type: 'warning' }
	);
	await integrationApi.remove(item.id);
	if (secretBanner.value?.id === item.id) {
		secretBanner.value = null;
	}
	ElMessage.success(t('message.bubu.integrations.msgDeleted'));
	await fetchData();
	healthBannerRef.value?.refresh?.();
}

function openDebugger(item: IntegrationItem) {
	if (!adapterMap.value[item.adapter_type]) {
		ElMessage.warning(t('message.bubu.integrations.msgAdapterNotLoaded', { adapter: item.adapter_type }));
		return;
	}
	if (!hasAdapterCapability(item, adapterMap.value, 'dry_run')) {
		ElMessage.warning(
			t('message.bubu.integrations.msgNoDryRunCap', { name: getAdapterMeta(item.adapter_type, item).displayName })
		);
		return;
	}
	activeIntegration.value = item;
	debuggerVisible.value = true;
}

async function copyText(text: string, label: string) {
	try {
		await navigator.clipboard.writeText(text);
		ElMessage.success(t('message.bubu.integrations.msgCopied', { label }));
	} catch {
		ElMessage.info(text);
	}
}
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.integrations.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.integrations.pageDesc') }}
				</p>
			</div>
			<div style="display: flex; align-items: center; gap: 10px">
				<el-button @click="simulatorDrawerRef?.open('integration_payload')">
					{{ t('message.bubu.simulator.entryBtn') }}
				</el-button>
				<el-button v-if="canConfigure" type="primary" @click="formDialogRef?.openCreate()">
					{{ t('message.bubu.integrations.newSourceBtn') }}
				</el-button>
			</div>
		</header>

		<ConfigHealthBanner ref="healthBannerRef" domain="integrations" :can-configure="canConfigure" />

		<IntegrationSecretBanner
			ref="secretBannerRef"
			v-model:banner="secretBanner"
			:generate-random-token="generateRandomToken"
			:copy-text="copyText"
			@saved="fetchData()"
		/>

		<IntegrationAdapterCatalog
			:adapters="adapters"
			:can-configure="canConfigure"
			:filter-adapter="filterAdapter"
			:configured-count="total"
			@create="(adapterType) => formDialogRef?.openCreate(adapterType)"
			@toggle-filter="toggleAdapterFilter"
		/>

		<IntegrationInstancesTable
			v-model:page="page"
			v-model:page-size="pageSize"
			v-model:search-keyword="searchKeyword"
			v-model:filter-adapter="filterAdapter"
			:integrations="integrations"
			:loading="loading"
			:total="total"
			:adapters="adapters"
			:adapter-map="adapterMap"
			:can-configure="canConfigure"
			:get-adapter-meta="getAdapterMeta"
			:get-auth-mode-label="getAuthModeLabel"
			:has-adapter-capability="hasAdapterCapability"
			:copy-text="copyText"
			@fetch="fetchData"
			@edit="(row) => formDialogRef?.openEdit(row)"
			@toggle-active="toggleActive"
			@debug="openDebugger"
			@simulate="(row) => simulatorDrawerRef?.openForIntegration(row)"
			@rotate="(row) => rotateDialogRef?.open(row)"
			@delete="handleDelete"
		/>

		<IntegrationFormDialog
			ref="formDialogRef"
			:adapters="adapters"
			:adapter-map="adapterMap"
			:can-configure="canConfigure"
			:generate-random-token="generateRandomToken"
			:copy-text="copyText"
			@created="handleCreated"
			@updated="handleUpdated"
		/>

		<IntegrationRotateDialog
			ref="rotateDialogRef"
			:generate-random-token="generateRandomToken"
			:copy-text="copyText"
			@rotated="handleCredentialsRotated"
		/>

		<DryRunDebugger
			v-model="debuggerVisible"
			:integration="activeIntegration"
			:adapters="adapters"
			@saved="() => { fetchData(); healthBannerRef?.refresh?.(); }"
		/>

		<PipelineSimulatorDrawer ref="simulatorDrawerRef" />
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
	align-items: flex-start;
	justify-content: space-between;
	margin-bottom: 16px;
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
</style>
