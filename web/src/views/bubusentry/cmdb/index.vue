<script setup lang="ts">
import { computed, onMounted } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import CmdbSyncTab from '../enrichments/CmdbSyncTab.vue';
import { useWorkspaceStore } from '/@/stores/workspace';

const { t } = useI18n();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.enrichments.cmdbPage.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.enrichments.cmdbPage.pageDesc') }}
				</p>
			</div>
			<div style="display: flex; gap: 8px; flex-wrap: wrap">
				<el-button plain @click="router.push('/bubusentry/hub/overview')">{{ t('message.bubu.enrichments.cmdbPage.backToHubBtn') }}</el-button>
				<el-button plain @click="router.push('/bubusentry/enrichments')">{{ t('message.bubu.enrichments.cmdbPage.toEnrichmentsBtn') }}</el-button>
			</div>
		</header>

		<section class="panel-card">
			<CmdbSyncTab :can-configure="canConfigure" />
		</section>
	</div>
</template>

<style scoped>
.bubusentry-page {
	padding: 18px 22px;
	display: flex;
	flex-direction: column;
	gap: 14px;
	min-width: 0;
	width: 100%;
	box-sizing: border-box;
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
	max-width: 820px;
}
.panel-card {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 12px;
	padding: 14px 18px 18px;
	min-width: 0;
	width: 100%;
	box-sizing: border-box;
}
</style>
