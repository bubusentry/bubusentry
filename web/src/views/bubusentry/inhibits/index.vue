<script setup lang="ts">
import { computed, onDeactivated, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import InhibitRulesTab from './InhibitRulesTab.vue';
import DropRulesTab from './DropRulesTab.vue';

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);
const activeTab = useRouteTab<'inhibits' | 'drops'>('inhibits', ['inhibits', 'drops']);

const inhibitTotal = ref(0);
const dropTotal = ref(0);

const inhibitTabRef = ref<InstanceType<typeof InhibitRulesTab> | null>(null);
const dropTabRef = ref<InstanceType<typeof DropRulesTab> | null>(null);

let workspaceScopeGen = 0;

function invalidateWorkspaceState() {
	workspaceScopeGen += 1;
	inhibitTotal.value = 0;
	dropTotal.value = 0;
	inhibitTabRef.value?.resetWorkspaceState?.();
	dropTabRef.value?.resetWorkspaceState?.();
}

async function fetchAll(resetPage = false) {
	if (!workspaceStore.activeWorkspaceId) return;
	await Promise.all([
		inhibitTabRef.value?.fetchInhibits?.(resetPage),
		dropTabRef.value?.fetchDrops?.(resetPage),
	]);
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		invalidateWorkspaceState();
		if (wsId) {
			fetchAll(true);
		}
	}
);

onDeactivated(() => {
	inhibitTabRef.value?.closeDialogs?.();
	dropTabRef.value?.closeDialogs?.();
});

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	if (workspaceStore.activeWorkspaceId) {
		await fetchAll();
	}
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.inhibits.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.inhibits.pageDesc') }}
				</p>
			</div>
			<el-button v-if="canConfigure && activeTab === 'inhibits'" type="primary" @click="inhibitTabRef?.openCreate()">
				{{ t('message.bubu.inhibits.newInhibitBtn') }}
			</el-button>
			<el-button v-else-if="canConfigure" type="primary" @click="dropTabRef?.openCreateDrop()">
				{{ t('message.bubu.inhibits.newDropBtn') }}
			</el-button>
		</header>

		<el-tabs v-model="activeTab">
			<el-tab-pane :label="t('message.bubu.inhibits.tabInhibits', { count: inhibitTotal })" name="inhibits">
				<InhibitRulesTab
					ref="inhibitTabRef"
					:get-workspace-id="() => workspaceStore.activeWorkspaceId"
					:get-workspace-scope-gen="() => workspaceScopeGen"
					:can-configure="canConfigure"
					@total-change="(val) => (inhibitTotal = val)"
				/>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.inhibits.tabDrops', { count: dropTotal })" name="drops">
				<DropRulesTab
					ref="dropTabRef"
					:get-workspace-id="() => workspaceStore.activeWorkspaceId"
					:get-workspace-scope-gen="() => workspaceScopeGen"
					:can-configure="canConfigure"
					@total-change="(val) => (dropTotal = val)"
				/>
			</el-tab-pane>
		</el-tabs>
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
