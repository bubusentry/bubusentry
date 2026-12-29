<script setup lang="ts" name="config">
import { computed, onDeactivated, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import * as api from './api';
import addTabs from './components/addTabs.vue';
import addContent from './components/addContent.vue';
import formContent from './components/formContent.vue';

const { t } = useI18n();
const tabsDrawer = ref(false);
const contentDrawer = ref(false);
const activeTabKey = ref('base');
const groupTabs = ref<Array<Record<string, any>>>([]);
const loading = ref(false);
const contentRefreshSeed = ref(0);

const activeGroupId = computed(() => {
	const current = groupTabs.value.find((g) => g.key === activeTabKey.value);
	return current ? Number(current.id) : null;
});

async function fetchTabs() {
	loading.value = true;
	try {
		const res: any = await api.GetList({ limit: 999, parent__isnull: true });
		const list = Array.isArray(res?.data) ? res.data : [];
		groupTabs.value = list;
		if (list.length > 0 && !list.some((g: any) => g.key === activeTabKey.value)) {
			activeTabKey.value = list[0].key;
		}
	} finally {
		loading.value = false;
	}
}

function handleGroupCreated() {
	tabsDrawer.value = false;
	fetchTabs();
}

function handleItemCreated() {
	contentDrawer.value = false;
	contentRefreshSeed.value += 1;
	fetchTabs();
}

onMounted(() => {
	fetchTabs();
});

onDeactivated(() => {
	tabsDrawer.value = false;
	contentDrawer.value = false;
});
</script>

<template>
	<div class="sys-page-shell">
		<section class="sys-main-panel">
			<header class="sys-page-header">
				<div>
					<h2 class="sys-page-title">{{ t('message.bubu.systemAdmin.config.pageTitle') }}</h2>
					<p class="sys-page-subtitle">{{ t('message.bubu.systemAdmin.config.pageSubtitle') }}</p>
				</div>
				<div class="sys-header-actions">
					<el-button plain @click="tabsDrawer = true">
						{{ t('message.bubu.sysConfigDict.config.addGroup') }}
					</el-button>
					<el-button type="primary" @click="contentDrawer = true">
						{{ t('message.bubu.sysConfigDict.config.addItem') }}
					</el-button>
				</div>
			</header>

			<div v-loading="loading" class="cfg-tabs-body">
				<el-tabs v-if="groupTabs.length > 0" v-model="activeTabKey" type="border-card">
					<el-tab-pane v-for="item in groupTabs" :key="`${item.id}-${contentRefreshSeed}`" :label="item.title" :name="item.key">
						<formContent :options="item" :editable-tabs-item="item" @refresh="fetchTabs" />
					</el-tab-pane>
				</el-tabs>
				<el-empty v-else-if="!loading" :description="t('message.bubu.systemAdmin.common.noData')" />
			</div>
		</section>

		<el-drawer
			v-model="tabsDrawer"
			:title="t('message.bubu.sysConfigDict.config.addGroup')"
			size="440px"
			destroy-on-close
			append-to-body
		>
			<addTabs @saved="handleGroupCreated" @cancel="tabsDrawer = false" />
		</el-drawer>

		<el-drawer
			v-model="contentDrawer"
			:title="t('message.bubu.sysConfigDict.config.addItem')"
			size="480px"
			destroy-on-close
			append-to-body
		>
			<addContent :default-parent-id="activeGroupId" @saved="handleItemCreated" @cancel="contentDrawer = false" />
		</el-drawer>
	</div>
</template>

<style scoped lang="scss">
.sys-page-shell {
	min-height: calc(100vh - 96px);
	padding: var(--ah-space-4, 16px);
	box-sizing: border-box;
}

.sys-main-panel {
	background: var(--ah-surface, var(--el-bg-color));
	border: 1px solid var(--ah-border, var(--el-border-color-lighter));
	border-radius: var(--ah-radius-panel, 12px);
	padding: var(--ah-space-4, 16px);
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-3, 12px);
}

.sys-page-header {
	display: flex;
	align-items: flex-start;
	justify-content: space-between;
	gap: var(--ah-space-4, 16px);
	flex-wrap: wrap;
}

.sys-page-title {
	margin: 0;
	font-size: 17px;
	font-weight: 700;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.sys-page-subtitle {
	margin: var(--ah-space-1, 4px) 0 0;
	font-size: 12.5px;
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
}

.sys-header-actions {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
}

.cfg-tabs-body {
	min-height: 240px;
}
</style>
