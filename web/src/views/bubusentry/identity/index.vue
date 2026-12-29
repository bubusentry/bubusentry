<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	identityApi,
	type IdentityPluginSpec,
	type IdentityProviderItem,
	type IdentitySyncRunItem,
} from '/@/api/bubusentry/identity';
import { useRouteTab } from '/@/composables/useRouteTab';
import IdentityProvidersTab from './IdentityProvidersTab.vue';
import IdentitySyncRunsTab from './IdentitySyncRunsTab.vue';
import IdentityProviderDialog from './IdentityProviderDialog.vue';
import IdentitySyncDialogs from './IdentitySyncDialogs.vue';
import IdentityLoginPolicyTab from './IdentityLoginPolicyTab.vue';

const { t } = useI18n();

const activeTab = useRouteTab<'providers' | 'runs' | 'loginPolicy'>('providers', [
	'providers',
	'runs',
	'loginPolicy',
]);

// Plugins & Providers
const plugins = ref<IdentityPluginSpec[]>([]);
const providers = ref<IdentityProviderItem[]>([]);
const providersLoading = ref(false);
const providersTotal = ref(0);
const providersPage = ref(1);
const providersPageSize = ref(20);
const providersSearch = ref('');
const roleOptions = ref<Array<{ id: number; name: string; key: string }>>([]);

const testingId = ref<number | null>(null);
const syncingId = ref<number | null>(null);

// Sync Audit Runs Tab
const runs = ref<IdentitySyncRunItem[]>([]);
const runsLoading = ref(false);
const runsTotal = ref(0);
const runsPage = ref(1);
const runsPageSize = ref(20);

let providersFetchGen = 0;
let runsFetchGen = 0;

const providerDialogRef = ref<InstanceType<typeof IdentityProviderDialog> | null>(null);
const syncDialogsRef = ref<InstanceType<typeof IdentitySyncDialogs> | null>(null);

const pluginIconLabel = computed<Record<string, { short: string; color: string; bg: string }>>(() => ({
	wecom_directory: { short: t('message.bubu.identity.badgeWecom'), color: '#07C160', bg: '#ECFDF5' },
	feishu_directory: { short: t('message.bubu.identity.badgeFeishu'), color: '#2563EB', bg: '#EFF6FF' },
	dingtalk_directory: { short: t('message.bubu.identity.badgeDingtalk'), color: '#0284C7', bg: '#F0F9FF' },
	generic_http_directory: { short: 'HTTP', color: '#7C3AED', bg: '#F5F3FF' },
	ldap_directory: { short: 'LDAP', color: '#D97706', bg: '#FFFBEB' },
}));

async function fetchRoles() {
	try {
		const res: any = await identityApi.listSystemRoles(100);
		const list = Array.isArray(res?.data) ? res.data : res?.results || [];
		roleOptions.value = list.map((r: any) => ({ id: r.id, name: r.name, key: r.key }));
	} catch {
		roleOptions.value = [];
	}
}

async function fetchPlugins() {
	const res = await identityApi.listPlugins();
	plugins.value = res.results || [];
}

async function fetchProviders(resetPage = false) {
	if (resetPage) providersPage.value = 1;
	providersFetchGen += 1;
	const myFetch = providersFetchGen;
	providersLoading.value = true;
	try {
		const params: Record<string, any> = {
			page: providersPage.value,
			page_size: providersPageSize.value,
		};
		if (providersSearch.value.trim()) params.search = providersSearch.value.trim();
		const res = await identityApi.listProviders(params);
		if (myFetch !== providersFetchGen) return;
		providers.value = res.results || [];
		providersTotal.value = res.count || 0;
	} finally {
		if (myFetch === providersFetchGen) providersLoading.value = false;
	}
}

async function fetchRuns() {
	runsFetchGen += 1;
	const myFetch = runsFetchGen;
	runsLoading.value = true;
	try {
		const res = await identityApi.listSyncRuns({
			page: runsPage.value,
			page_size: runsPageSize.value,
		});
		if (myFetch !== runsFetchGen) return;
		runs.value = res.results || [];
		runsTotal.value = res.count || 0;
	} finally {
		if (myFetch === runsFetchGen) runsLoading.value = false;
	}
}

async function toggleActive(row: IdentityProviderItem) {
	const nextActive = row.is_active;
	try {
		await identityApi.updateProvider(row.id, { is_active: nextActive });
		ElMessage.success(
			nextActive
				? t('message.bubu.identity.providerEnabledMsg')
				: t('message.bubu.identity.providerDisabledMsg')
		);
	} catch {
		row.is_active = !nextActive;
	}
}

async function deleteProvider(row: IdentityProviderItem) {
	await ElMessageBox.confirm(
		t('message.bubu.identity.deleteProviderConfirm', { name: row.name }),
		t('message.bubu.identity.deleteProviderTitle'),
		{
			type: 'warning',
			confirmButtonText: t('message.bubu.domain.actions.delete'),
			cancelButtonText: t('message.bubu.domain.actions.cancel'),
		}
	);
	await identityApi.deleteProvider(row.id);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchProviders();
}

async function testConn(row: IdentityProviderItem) {
	testingId.value = row.id;
	try {
		const res = await identityApi.testConnection(row.id);
		if (res.ok) {
			ElMessage.success(res.detail || t('message.bubu.identity.testSuccessFallback'));
		} else {
			ElMessage.error(res.detail || t('message.bubu.identity.testFailedFallback'));
		}
	} finally {
		if (testingId.value === row.id) testingId.value = null;
	}
}

async function triggerSync(row: IdentityProviderItem) {
	await ElMessageBox.confirm(
		t('message.bubu.identity.syncConfirmMsg', { name: row.name }),
		t('message.bubu.identity.syncConfirmTitle'),
		{
			type: 'info',
			confirmButtonText: t('message.bubu.identity.syncConfirmBtn'),
			cancelButtonText: t('message.bubu.domain.actions.cancel'),
		}
	);
	syncingId.value = row.id;
	try {
		const run = await identityApi.syncNow(row.id, false);
		if (run.status === 'succeeded') {
			const s = run.stats_json || {};
			ElMessage.success(
				t('message.bubu.identity.syncSuccessMsg', {
					dc: s.depts_created || 0,
					du: s.depts_updated || 0,
					uc: s.users_created || 0,
					um: s.users_matched || 0,
					uu: s.users_updated || 0,
				})
			);
			syncDialogsRef.value?.closeDryRun();
		} else {
			ElMessage.error(run.error_message || t('message.bubu.identity.syncFailedFallback'));
		}
		await Promise.all([fetchProviders(), fetchRuns()]);
	} finally {
		if (syncingId.value === row.id) syncingId.value = null;
	}
}

onMounted(async () => {
	await Promise.all([fetchPlugins(), fetchProviders(), fetchRuns(), fetchRoles()]);
});
</script>

<template>
	<div class="identity-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.identity.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.identity.pageDesc') }}
				</p>
			</div>
			<el-button type="primary" @click="providerDialogRef?.openCreate()">
				{{ t('message.bubu.identity.newProviderBtn') }}
			</el-button>
		</header>

		<el-tabs v-model="activeTab" class="main-tabs">
			<el-tab-pane :label="t('message.bubu.identity.tabProviders')" name="providers">
				<IdentityProvidersTab
					v-model:page="providersPage"
					v-model:page-size="providersPageSize"
					v-model:search="providersSearch"
					:plugins="plugins"
					:plugin-icon-label="pluginIconLabel"
					:providers="providers"
					:loading="providersLoading"
					:total="providersTotal"
					:testing-id="testingId"
					:syncing-id="syncingId"
					@search="fetchProviders(true)"
					@page-change="fetchProviders()"
					@select-plugin="(pluginType) => providerDialogRef?.openCreate(pluginType)"
					@toggle-active="toggleActive"
					@test-conn="testConn"
					@open-dry-run="(row) => syncDialogsRef?.openDryRun(row)"
					@trigger-sync="triggerSync"
					@open-mappings="(row) => syncDialogsRef?.openMappings(row)"
					@edit-provider="(row) => providerDialogRef?.openEdit(row)"
					@delete-provider="deleteProvider"
				/>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.identity.tabRuns')" name="runs">
				<IdentitySyncRunsTab
					v-model:page="runsPage"
					v-model:page-size="runsPageSize"
					:runs="runs"
					:loading="runsLoading"
					:total="runsTotal"
					@page-change="fetchRuns()"
					@view-detail="(row) => syncDialogsRef?.viewRunDetail(row)"
				/>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.identity.tabLoginPolicy')" name="loginPolicy">
				<IdentityLoginPolicyTab />
			</el-tab-pane>
		</el-tabs>

		<IdentityProviderDialog
			ref="providerDialogRef"
			:plugins="plugins"
			:role-options="roleOptions"
			@saved="fetchProviders()"
		/>

		<IdentitySyncDialogs
			ref="syncDialogsRef"
			:syncing-id="syncingId"
			@trigger-sync="triggerSync"
			@runs-updated="fetchRuns()"
		/>
	</div>
</template>

<style scoped lang="scss">
.identity-page {
	padding: 16px 20px;
}
.page-head {
	display: flex;
	align-items: flex-start;
	justify-content: space-between;
	gap: 16px;
	margin-bottom: 14px;
}
.page-title {
	margin: 0 0 4px;
	font-size: 18px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.page-desc {
	margin: 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #64748b);
	line-height: 1.5;
}
</style>
