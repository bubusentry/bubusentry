<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { aiopsApi, type BuiltinAgentToolMeta, type RedactionRuleItem } from '/@/api/bubusentry/aiops';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import AiStrategyConfigTab from './AiStrategyConfigTab.vue';
import AiCorrelationConfigTab from './AiCorrelationConfigTab.vue';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

const activeTab = useRouteTab<'strategy' | 'correlation'>('strategy', ['strategy', 'correlation']);

const builtinAgentTools = ref<BuiltinAgentToolMeta[]>([]);
const defaultRedactionPresets = ref<RedactionRuleItem[]>([]);

const strategyTabRef = ref<InstanceType<typeof AiStrategyConfigTab> | null>(null);
const correlationTabRef = ref<InstanceType<typeof AiCorrelationConfigTab> | null>(null);

let workspaceScopeGen = 0;

function invalidateWorkspaceState() {
	workspaceScopeGen += 1;
	strategyTabRef.value?.resetWorkspaceState?.();
	correlationTabRef.value?.resetWorkspaceState?.();
}

async function fetchCatalog() {
	const res = await aiopsApi.catalog();
	builtinAgentTools.value = res.builtin_agent_tools || [];
	defaultRedactionPresets.value = res.default_redaction_rules || [];
}

async function refreshAll() {
	if (!workspaceStore.activeWorkspaceId) return;
	await Promise.all([
		strategyTabRef.value?.loadWorkspaceData?.(),
		correlationTabRef.value?.loadWorkspaceData?.(),
	]);
}

function syncTabFromRoute() {
	const tab = String(route.query.tab || '');
	if (tab === 'providers') {
		router.replace('/bubusentry/aiops/providers');
		return;
	}
	if (tab === 'agentTools') {
		router.replace({ path: '/bubusentry/aiops/providers', query: { tab: 'agentTools' } });
		return;
	}
	if (tab === 'strategy' || tab === 'correlation') {
		activeTab.value = tab;
	}
}

onActivated(() => {
	if (workspaceStore.activeWorkspaceId) {
		strategyTabRef.value?.refreshExternalResources?.();
	}
});

watch(
	() => route.query.tab,
	() => syncTabFromRoute()
);

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		invalidateWorkspaceState();
		if (wsId) {
			refreshAll();
		}
	}
);

onMounted(async () => {
	syncTabFromRoute();
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await fetchCatalog();
	if (workspaceStore.activeWorkspaceId) {
		await refreshAll();
	}
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.aiops.config.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.aiops.config.pageDesc') }}
				</p>
			</div>
			<div style="display: flex; gap: 8px; flex-wrap: wrap">
				<el-button plain @click="router.push('/bubusentry/aiops/runs')">{{ t('message.bubu.aiops.common.runsLibraryNav') }}</el-button>
				<el-button plain @click="router.push('/bubusentry/runbooks')">{{ t('message.bubu.aiops.common.runbooksNav') }}</el-button>
				<el-button type="primary" plain @click="router.push('/bubusentry/aiops/providers')">
					{{ t('message.bubu.aiops.common.modelsAndMcpNav') }}
				</el-button>
			</div>
		</header>

		<section class="panel-card">
			<el-tabs v-model="activeTab">
				<el-tab-pane :label="t('message.bubu.aiops.config.tabStrategy')" name="strategy">
					<AiStrategyConfigTab
						ref="strategyTabRef"
						:get-workspace-id="() => workspaceStore.activeWorkspaceId"
						:get-workspace-scope-gen="() => workspaceScopeGen"
						:can-configure="canConfigure"
						:builtin-agent-tools="builtinAgentTools"
						:default-redaction-presets="defaultRedactionPresets"
					/>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.aiops.config.tabCorrelation')" name="correlation">
					<AiCorrelationConfigTab
						ref="correlationTabRef"
						:get-workspace-id="() => workspaceStore.activeWorkspaceId"
						:get-workspace-scope-gen="() => workspaceScopeGen"
						:can-configure="canConfigure"
					/>
				</el-tab-pane>
			</el-tabs>
		</section>
	</div>
</template>

<style scoped>
.bubusentry-page {
	padding: 18px 22px;
	display: flex;
	flex-direction: column;
	gap: 14px;
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	gap: 14px;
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
}
.panel-card {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 12px;
	padding: 12px 18px 18px;
}
</style>
