<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { Right, WarningFilled } from '@element-plus/icons-vue';
import type { ConfigHealthIssue, ConfigHealthResponse } from '/@/api/bubusentry/pipeline';
import {
	configHealthDomainLabel,
	configHealthSeverityLabel,
	formatConfigHealthIssue,
	resolveConfigHealthAction,
} from '/@/utils/configHealthI18n';

const COLLAPSE_PREVIEW_LIMIT = 3;

const props = defineProps<{
	health: ConfigHealthResponse | null;
	workspaceId: number | null;
	canConfigure: boolean;
	isPlatformSuperuser?: boolean;
}>();

const { t } = useI18n();
const router = useRouter();

const expanded = ref(true);
const showAll = ref(false);

const issues = computed(() => props.health?.issues || []);
const criticalCount = computed(() => props.health?.summary?.critical ?? 0);
const warningCount = computed(() => props.health?.summary?.warning ?? 0);
const totalCount = computed(() => issues.value.length);
const visible = computed(() => Boolean(props.health) && totalCount.value > 0);
const hasCritical = computed(() => criticalCount.value > 0);

const displayedIssues = computed(() => {
	if (showAll.value || issues.value.length <= COLLAPSE_PREVIEW_LIMIT) {
		return issues.value;
	}
	return issues.value.slice(0, COLLAPSE_PREVIEW_LIMIT);
});

function storageKey(wsId: number | null): string {
	return wsId ? `bubusentry_home_config_health_collapsed_${wsId}` : '';
}

function syncExpandedState(wsId: number | null) {
	showAll.value = false;
	const key = storageKey(wsId);
	if (!key) {
		expanded.value = true;
		return;
	}
	try {
		const raw = typeof window !== 'undefined' ? window.localStorage?.getItem(key) : null;
		if (raw === '1') {
			expanded.value = false;
			return;
		}
		if (raw === '0') {
			expanded.value = true;
			return;
		}
	} catch {
		// ignore storage errors
	}
	// Default: expand when critical issues exist, stay compact bar when only warnings exist
	expanded.value = criticalCount.value > 0;
}

watch(
	() => [props.workspaceId, criticalCount.value > 0] as const,
	([wsId]) => {
		syncExpandedState(wsId);
	},
	{ immediate: true }
);

function toggleExpanded() {
	expanded.value = !expanded.value;
	const key = storageKey(props.workspaceId);
	if (!key) return;
	try {
		window.localStorage?.setItem(key, expanded.value ? '0' : '1');
	} catch {
		// ignore storage errors
	}
}

function getIssueAction(issue: ConfigHealthIssue) {
	return resolveConfigHealthAction(issue, {
		canConfigure: props.canConfigure,
		isPlatformSuperuser: Boolean(props.isPlatformSuperuser),
	});
}

function navigateToIssue(issue: ConfigHealthIssue) {
	const action = getIssueAction(issue);
	if (!action) return;
	router.push({
		path: action.path,
		query: action.query,
	});
}

defineExpose({ visible, expanded, getIssueAction, navigateToIssue });
</script>

<template>
	<div v-if="visible" class="config-health-wrap" :class="hasCritical ? 'is-critical' : 'is-warning'">
		<div class="health-bar">
			<div class="health-bar-left">
				<el-icon class="health-icon"><WarningFilled /></el-icon>
				<span class="health-title">
					{{ t('message.bubu.configHealth.title') }} ·
					{{ t('message.bubu.configHealth.summaryTitle', { total: totalCount }) }}
				</span>
				<el-tag v-if="criticalCount > 0" size="small" type="danger" effect="dark">
					{{ t('message.bubu.configHealth.criticalTag', { count: criticalCount }) }}
				</el-tag>
				<el-tag v-if="warningCount > 0" size="small" type="warning" effect="light">
					{{ t('message.bubu.configHealth.warningTag', { count: warningCount }) }}
				</el-tag>
			</div>
			<el-button link size="small" @click="toggleExpanded">
				{{ expanded ? t('message.bubu.configHealth.collapseBtn') : t('message.bubu.configHealth.expandBtn') }}
			</el-button>
		</div>

		<div v-if="expanded" class="health-list">
			<div v-for="issue in displayedIssues" :key="issue.id" class="health-item">
				<div class="health-item-main">
					<el-tag
						size="small"
						:type="issue.severity === 'critical' ? 'danger' : 'warning'"
						effect="plain"
						class="health-sev-tag"
					>
						{{ configHealthSeverityLabel(t, issue.severity) }}
					</el-tag>
					<el-tag size="small" type="info" effect="plain" class="health-domain-tag">
						{{ configHealthDomainLabel(t, issue.domain) }}
					</el-tag>
					<span class="health-item-text">{{ formatConfigHealthIssue(t, issue) }}</span>
				</div>
				<el-button
					v-if="getIssueAction(issue)"
					link
					type="primary"
					size="small"
					class="health-fix-btn"
					@click="navigateToIssue(issue)"
				>
					{{ t(getIssueAction(issue)!.labelKey) }}
					<el-icon style="margin-left: 2px"><Right /></el-icon>
				</el-button>
			</div>

			<div v-if="issues.length > COLLAPSE_PREVIEW_LIMIT" class="health-more-row">
				<el-button link type="primary" size="small" @click="showAll = !showAll">
					{{
						showAll
							? t('message.bubu.configHealth.showLessBtn', { count: COLLAPSE_PREVIEW_LIMIT })
							: t('message.bubu.configHealth.showAllBtn', { count: issues.length })
					}}
				</el-button>
			</div>
		</div>
	</div>
</template>

<style scoped lang="scss">
.config-health-wrap {
	margin-bottom: 14px;
	border-radius: 10px;
	border: 1px solid var(--el-border-color-light);
	background: var(--el-bg-color-overlay);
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

.health-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	padding: 7px 14px;
	flex-wrap: wrap;
}

.health-bar-left {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}

.health-icon {
	font-size: 16px;
}

.is-critical .health-icon {
	color: var(--el-color-danger);
}

.is-warning .health-icon {
	color: var(--el-color-warning);
}

.health-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--el-text-color-primary);
}

.health-list {
	border-top: 1px solid var(--el-border-color-lighter);
	background: var(--el-bg-color);
	padding: 6px 14px 8px;
}

.health-item {
	display: flex;
	align-items: flex-start;
	justify-content: space-between;
	gap: 10px;
	padding: 5px 0;
	border-bottom: 1px dashed var(--el-border-color-extra-light);

	&:last-child {
		border-bottom: none;
	}
}

.health-item-main {
	display: flex;
	align-items: flex-start;
	gap: 6px;
	min-width: 0;
	flex: 1;
	flex-wrap: nowrap;
}

.health-sev-tag,
.health-domain-tag {
	flex-shrink: 0;
	margin-top: 1px;
}

.health-item-text {
	flex: 1;
	min-width: 0;
	font-size: 12.5px;
	color: var(--el-text-color-regular);
	line-height: 1.45;
	word-break: break-word;
}

.health-fix-btn {
	flex-shrink: 0;
}

.health-more-row {
	padding-top: 4px;
}
</style>
