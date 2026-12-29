<script setup lang="ts">
import { computed, nextTick, onActivated, onDeactivated, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import TagManagementTab from './TagManagementTab.vue';
import EnrichmentTagRulesTab from './EnrichmentTagRulesTab.vue';
import EnrichmentSourcesTab from './EnrichmentSourcesTab.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);
const activeTab = useRouteTab<'tags' | 'tagRules' | 'sources'>('tags', ['tags', 'tagRules', 'sources']);

const tagTabRef = ref<InstanceType<typeof TagManagementTab> | null>(null);
const tagRulesTabRef = ref<InstanceType<typeof EnrichmentTagRulesTab> | null>(null);
const sourcesTabRef = ref<InstanceType<typeof EnrichmentSourcesTab> | null>(null);

const tagRuleLabelKeys = ref<string[]>([]);
const sourceLabelKeys = ref<string[]>([]);

let workspaceScopeGen = 0;
let lastHandledQuery = '';

function invalidateWorkspaceState() {
	workspaceScopeGen += 1;
	tagRuleLabelKeys.value = [];
	sourceLabelKeys.value = [];
	tagTabRef.value?.resetWorkspaceState?.();
	tagRulesTabRef.value?.resetWorkspaceState?.();
	sourcesTabRef.value?.resetWorkspaceState?.();
}

function handleJumpCreateRule(payload: { key: string; value: string }) {
	activeTab.value = 'tagRules';
	tagRulesTabRef.value?.openCreateTagRule(payload);
}

async function applyRouteQueryAction() {
	const tab = String(route.query.tab || '');
	const action = String(route.query.action || '');
	const key = String(route.query.key || '');
	const value = String(route.query.value || '');

	if (tab === 'cmdb') {
		router.replace('/bubusentry/cmdb');
		return;
	}
	if (tab === 'tags' || tab === 'tagRules' || tab === 'sources') {
		activeTab.value = tab;
	}
	if (!action || !key) return;

	const sig = `${tab}|${action}|${key}|${value}`;
	if (sig === lastHandledQuery) return;
	lastHandledQuery = sig;

	const reqWsId = workspaceStore.activeWorkspaceId;
	const reqScopeGen = workspaceScopeGen;
	if (action === 'focus' || action === 'edit' || action === 'bind' || action === 'rename') {
		activeTab.value = 'tags';
		await nextTick();
		if (reqScopeGen !== workspaceScopeGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		await tagTabRef.value?.focusByKV(key, value);
		if (reqScopeGen !== workspaceScopeGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		if (action === 'edit') {
			tagTabRef.value?.openEditByKV(key, value);
		} else if (action === 'bind') {
			tagTabRef.value?.openBindDrawer({ label_key: key, label_value: value });
		} else if (action === 'rename') {
			tagTabRef.value?.openRenameTag({ label_key: key, label_value: value });
		}
	} else if (action === 'createRule') {
		activeTab.value = 'tagRules';
		await nextTick();
		if (reqScopeGen !== workspaceScopeGen || reqWsId !== workspaceStore.activeWorkspaceId) return;
		tagRulesTabRef.value?.openCreateTagRule({ key, value });
	}
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		invalidateWorkspaceState();
		if (wsId) {
			tagRulesTabRef.value?.fetchTagRules?.(true);
			sourcesTabRef.value?.fetchSources?.(true);
		}
	}
);

watch(
	() => route.query,
	() => {
		if (route.query.action) applyRouteQueryAction();
	},
	{ deep: true }
);

onActivated(() => {
	if (route.query.action) applyRouteQueryAction();
});

onDeactivated(() => {
	tagTabRef.value?.closeDialogs?.();
	tagRulesTabRef.value?.closeDialogs?.();
	sourcesTabRef.value?.closeDialogs?.();
});

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	if (workspaceStore.activeWorkspaceId) {
		await Promise.all([
			tagRulesTabRef.value?.fetchTagRules?.(),
			sourcesTabRef.value?.fetchSources?.(),
		]);
	}
	await applyRouteQueryAction();
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.enrichments.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.enrichments.pageDesc') }}
				</p>
			</div>
			<el-button plain @click="router.push('/bubusentry/cmdb')">{{ t('message.bubu.enrichments.cmdbSyncNavBtn') }}</el-button>
		</header>

		<el-alert
			type="info"
			:closable="false"
			show-icon
			style="margin-bottom: 12px"
			:title="t('message.bubu.enrichments.orderAlert')"
		/>

		<div class="surface-box">
			<el-tabs v-model="activeTab">
				<el-tab-pane :label="t('message.bubu.enrichments.tabTags')" name="tags">
					<TagManagementTab
						ref="tagTabRef"
						:get-workspace-scope-gen="() => workspaceScopeGen"
						@rule-created="tagRulesTabRef?.fetchTagRules?.()"
						@jump-create-rule="handleJumpCreateRule"
					/>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.enrichments.tabTagRules')" name="tagRules">
					<EnrichmentTagRulesTab
						ref="tagRulesTabRef"
						:get-workspace-id="() => workspaceStore.activeWorkspaceId"
						:get-workspace-scope-gen="() => workspaceScopeGen"
						:can-configure="canConfigure"
						:source-label-keys="sourceLabelKeys"
						@label-keys-change="(keys) => (tagRuleLabelKeys = keys)"
					/>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.enrichments.tabSources')" name="sources">
					<EnrichmentSourcesTab
						ref="sourcesTabRef"
						:get-workspace-id="() => workspaceStore.activeWorkspaceId"
						:get-workspace-scope-gen="() => workspaceScopeGen"
						:can-configure="canConfigure"
						:tag-rule-label-keys="tagRuleLabelKeys"
						@label-keys-change="(keys) => (sourceLabelKeys = keys)"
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
.surface-box {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: 6px;
	padding: 16px;
}
</style>
