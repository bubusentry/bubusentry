<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { Refresh, Right, WarningFilled } from '@element-plus/icons-vue';
import {
	pipelineApi,
	type ConfigHealthDomain,
	type ConfigHealthIssue,
	type ConfigHealthResponse,
} from '/@/api/bubusentry/pipeline';
import { useWorkspaceStore } from '/@/stores/workspace';
import {
	configHealthSeverityLabel,
	formatConfigHealthIssue,
	resolveConfigHealthAction,
	type ConfigHealthAction,
} from '/@/utils/configHealthI18n';

const props = defineProps<{
	domain: ConfigHealthDomain;
	canConfigure: boolean;
	activeTab?: string;
}>();

const emit = defineEmits<{
	(e: 'select-tab', tab: string): void;
}>();

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();

const loading = ref(false);
const expanded = ref(false);
const health = ref<ConfigHealthResponse | null>(null);
let fetchGen = 0;
let hasMountedOnce = false;

const issues = computed(() => health.value?.issues || []);
const criticalCount = computed(() => health.value?.summary?.critical ?? 0);
const warningCount = computed(() => health.value?.summary?.warning ?? 0);
const visible = computed(() => issues.value.length > 0);
const hasCritical = computed(() => criticalCount.value > 0);

const bannerTitle = computed(() => {
	if (hasCritical.value) {
		return t('message.bubu.configHealth.bannerTitleCritical', {
			critical: criticalCount.value,
			total: issues.value.length,
		});
	}
	return t('message.bubu.configHealth.bannerTitleWarning', {
		warning: warningCount.value,
	});
});

function resetState() {
	fetchGen += 1;
	loading.value = false;
	health.value = null;
	expanded.value = false;
}

async function refresh() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) {
		resetState();
		return;
	}
	const myGen = ++fetchGen;
	loading.value = true;
	try {
		const res = await pipelineApi.configHealth(props.domain);
		if (myGen !== fetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
		health.value = res;
		if ((res?.summary?.critical ?? 0) > 0) {
			expanded.value = true;
		}
	} catch {
		if (myGen !== fetchGen || wsId !== workspaceStore.activeWorkspaceId) return;
		health.value = null;
	} finally {
		if (myGen === fetchGen && wsId === workspaceStore.activeWorkspaceId) {
			loading.value = false;
		}
	}
}

function resolveVisibleAction(issue: ConfigHealthIssue): ConfigHealthAction | null {
	const action = resolveConfigHealthAction(issue, {
		canConfigure: props.canConfigure,
		isPlatformSuperuser: Boolean(workspaceStore.isPlatformSuperuser),
	});
	if (!action) return null;
	if (action.path !== route.path) return action;
	const targetTab = action.query?.tab;
	if (!targetTab) return null;
	const currentTab = props.activeTab !== undefined ? String(props.activeTab || '') : String(route.query?.tab || '');
	return currentTab !== targetTab ? action : null;
}

function jumpToIssue(issue: ConfigHealthIssue) {
	const action = resolveVisibleAction(issue);
	if (!action) return;
	if (action.path === route.path && action.query?.tab && props.activeTab !== undefined) {
		emit('select-tab', action.query.tab);
		return;
	}
	router.push({
		path: action.path,
		query: action.query,
	});
}

watch(
	() => workspaceStore.activeWorkspaceId,
	(wsId) => {
		resetState();
		if (wsId) refresh();
	},
	{ flush: 'sync' }
);

onMounted(() => {
	hasMountedOnce = true;
	if (workspaceStore.activeWorkspaceId) {
		refresh();
	}
});

onActivated(() => {
	if (hasMountedOnce && workspaceStore.activeWorkspaceId) {
		refresh();
	}
});

defineExpose({ refresh, resetState, visible, issues, resolveVisibleAction, jumpToIssue });
</script>

<template>
	<div v-if="visible" class="domain-health-banner" :class="hasCritical ? 'is-critical' : 'is-warning'">
		<div class="banner-head">
			<div class="banner-head-left">
				<el-icon class="banner-icon"><WarningFilled /></el-icon>
				<span class="banner-title">{{ bannerTitle }}</span>
			</div>
			<div class="banner-head-actions">
				<el-button link size="small" :loading="loading" @click="refresh">
					<el-icon style="margin-right: 2px"><Refresh /></el-icon>
					{{ t('message.bubu.configHealth.refreshBtn') }}
				</el-button>
				<el-button link size="small" @click="expanded = !expanded">
					{{ expanded ? t('message.bubu.configHealth.collapseBtn') : t('message.bubu.configHealth.expandBtn') }}
				</el-button>
			</div>
		</div>

		<div v-if="expanded" class="banner-body">
			<div v-for="issue in issues" :key="issue.id" class="banner-row">
				<div class="banner-row-main">
					<el-tag
						size="small"
						:type="issue.severity === 'critical' ? 'danger' : 'warning'"
						effect="plain"
					>
						{{ configHealthSeverityLabel(t, issue.severity) }}
					</el-tag>
					<span class="banner-row-text">{{ formatConfigHealthIssue(t, issue) }}</span>
				</div>
				<el-button
					v-if="resolveVisibleAction(issue)"
					link
					type="primary"
					size="small"
					@click="jumpToIssue(issue)"
				>
					{{ t(resolveVisibleAction(issue)!.labelKey) }}
					<el-icon style="margin-left: 2px"><Right /></el-icon>
				</el-button>
			</div>
		</div>
	</div>
</template>

<style scoped lang="scss">
.domain-health-banner {
	margin-bottom: 12px;
	border-radius: 8px;
	border: 1px solid var(--el-border-color-light);
	overflow: hidden;

	&.is-critical {
		border-color: var(--el-color-danger-light-5);
		background: var(--el-color-danger-light-9);
	}

	&.is-warning {
		border-color: var(--el-color-warning-light-5);
		background: var(--el-color-warning-light-9);
	}
}

.banner-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	padding: 8px 12px;
	flex-wrap: wrap;
}

.banner-head-left {
	display: flex;
	align-items: center;
	gap: 8px;
}

.banner-icon {
	font-size: 15px;
}

.is-critical .banner-icon {
	color: var(--el-color-danger);
}

.is-warning .banner-icon {
	color: var(--el-color-warning);
}

.banner-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--el-text-color-primary);
}

.banner-head-actions {
	display: flex;
	align-items: center;
	gap: 6px;
}

.banner-body {
	border-top: 1px solid var(--el-border-color-lighter);
	background: var(--el-bg-color);
	padding: 6px 12px;
}

.banner-row {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	padding: 5px 0;
	border-bottom: 1px dashed var(--el-border-color-extra-light);

	&:last-child {
		border-bottom: none;
	}
}

.banner-row-main {
	display: flex;
	align-items: center;
	gap: 8px;
	min-width: 0;
	flex: 1;
}

.banner-row-text {
	font-size: 12.5px;
	color: var(--el-text-color-regular);
	line-height: 1.45;
}
</style>
