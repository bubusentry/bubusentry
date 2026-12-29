<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { Check, CircleCheck, Right } from '@element-plus/icons-vue';

export interface SetupReadinessCounts {
	integrations: number;
	channels: number;
	routingRules: number;
	oncallSchedules: number;
}

const props = defineProps<{
	loaded: boolean;
	workspaceId: number | null;
	canConfigure: boolean;
	counts: SetupReadinessCounts;
}>();

const { t } = useI18n();
const router = useRouter();

const dismissed = ref(false);

function storageKey(wsId: number | null): string {
	return wsId ? `bubusentry_home_checklist_dismissed_${wsId}` : '';
}

function syncDismissedFromStorage(wsId: number | null) {
	const key = storageKey(wsId);
	if (!key) {
		dismissed.value = false;
		return;
	}
	try {
		dismissed.value = typeof window !== 'undefined' && window.localStorage?.getItem(key) === '1';
	} catch {
		dismissed.value = false;
	}
}

watch(
	() => props.workspaceId,
	(wsId) => {
		syncDismissedFromStorage(wsId);
	},
	{ immediate: true }
);

function setDismissed(nextVal: boolean) {
	dismissed.value = nextVal;
	const key = storageKey(props.workspaceId);
	if (!key) return;
	try {
		if (nextVal) window.localStorage?.setItem(key, '1');
		else window.localStorage?.removeItem(key);
	} catch {
		// ignore storage errors
	}
}

const steps = computed(() => [
	{
		key: 'integrations',
		title: t('message.bubu.home.checklist.steps.integrationsTitle'),
		desc: t('message.bubu.home.checklist.steps.integrationsDesc'),
		done: props.counts.integrations > 0,
		route: '/bubusentry/integrations',
	},
	{
		key: 'channels',
		title: t('message.bubu.home.checklist.steps.channelsTitle'),
		desc: t('message.bubu.home.checklist.steps.channelsDesc'),
		done: props.counts.channels > 0,
		route: '/bubusentry/notifications',
	},
	{
		key: 'routing',
		title: t('message.bubu.home.checklist.steps.routingTitle'),
		desc: t('message.bubu.home.checklist.steps.routingDesc'),
		done: props.counts.routingRules > 0,
		route: '/bubusentry/routing',
	},
	{
		key: 'oncall',
		title: t('message.bubu.home.checklist.steps.oncallTitle'),
		desc: t('message.bubu.home.checklist.steps.oncallDesc'),
		done: props.counts.oncallSchedules > 0,
		route: '/bubusentry/oncall',
	},
]);

const completedCount = computed(() => steps.value.filter((s) => s.done).length);
const totalCount = computed(() => steps.value.length);
const allCompleted = computed(() => completedCount.value === totalCount.value);
const visible = computed(() => props.loaded && !allCompleted.value);

function navigateTo(path: string) {
	if (!props.canConfigure) return;
	router.push(path);
}
</script>

<template>
	<div v-if="visible" class="setup-checklist-wrap">
		<div v-if="dismissed" class="setup-collapsed-bar">
			<span class="collapsed-text">
				<el-icon><CircleCheck /></el-icon>
				{{ t('message.bubu.home.checklist.expandBtn', { done: completedCount, total: totalCount }) }}
			</span>
			<el-button link type="primary" size="small" @click="setDismissed(false)">
				{{ t('message.bubu.home.checklist.goConfigBtn') }}
			</el-button>
		</div>

		<el-card v-else shadow="never" class="setup-card">
			<div class="setup-header">
				<div class="setup-title-group">
					<span class="setup-title">{{ t('message.bubu.home.checklist.title') }}</span>
					<el-tag size="small" type="primary" effect="plain">
						{{ t('message.bubu.home.checklist.progressText', { done: completedCount, total: totalCount }) }}
					</el-tag>
				</div>
				<el-button link size="small" @click="setDismissed(true)">
					{{ t('message.bubu.home.checklist.collapseBtn') }}
				</el-button>
			</div>
			<p class="setup-desc">{{ t('message.bubu.home.checklist.desc') }}</p>

			<div class="setup-grid">
				<div
					v-for="step in steps"
					:key="step.key"
					class="setup-step"
					:class="{ 'is-done': step.done }"
				>
					<div class="step-top">
						<span class="step-title">{{ step.title }}</span>
						<el-tag :type="step.done ? 'success' : 'warning'" size="small" effect="light">
							<el-icon v-if="step.done" style="margin-right: 2px"><Check /></el-icon>
							{{ step.done ? t('message.bubu.home.checklist.doneTag') : t('message.bubu.home.checklist.pendingTag') }}
						</el-tag>
					</div>
					<div class="step-desc">{{ step.desc }}</div>
					<div class="step-action">
						<el-button
							v-if="canConfigure"
							size="small"
							:type="step.done ? 'default' : 'primary'"
							:plain="step.done"
							@click="navigateTo(step.route)"
						>
							{{ t('message.bubu.home.checklist.goConfigBtn') }}
							<el-icon class="el-icon--right"><Right /></el-icon>
						</el-button>
						<span v-else class="readonly-hint">{{ t('message.bubu.home.checklist.readOnlyHint') }}</span>
					</div>
				</div>
			</div>
		</el-card>
	</div>
</template>

<style scoped lang="scss">
.setup-checklist-wrap {
	margin-bottom: 16px;
}

.setup-collapsed-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	padding: 8px 14px;
	border-radius: 8px;
	background: var(--el-bg-color);
	border: 1px solid var(--el-border-color-lighter);
	font-size: 13px;
	color: var(--el-text-color-regular);

	.collapsed-text {
		display: inline-flex;
		align-items: center;
		gap: 6px;
	}
}

.setup-card {
	border-radius: 10px;
	border: 1px solid var(--el-border-color-lighter);
}

.setup-header {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
}

.setup-title-group {
	display: flex;
	align-items: center;
	gap: 10px;
}

.setup-title {
	font-size: 15px;
	font-weight: 600;
	color: var(--el-text-color-primary);
}

.setup-desc {
	margin: 6px 0 14px;
	font-size: 12.5px;
	color: var(--el-text-color-secondary);
	line-height: 1.5;
}

.setup-grid {
	display: grid;
	grid-template-columns: repeat(4, minmax(0, 1fr));
	gap: 12px;
}

.setup-step {
	display: flex;
	flex-direction: column;
	justify-content: space-between;
	padding: 12px;
	border-radius: 8px;
	background: var(--el-fill-color-blank);
	border: 1px solid var(--el-border-color-lighter);
	transition: border-color 0.2s ease;

	&.is-done {
		border-color: var(--el-color-success-light-5);
		background: var(--el-color-success-light-9);
	}
}

.step-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin-bottom: 6px;
}

.step-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--el-text-color-primary);
}

.step-desc {
	font-size: 12px;
	color: var(--el-text-color-secondary);
	line-height: 1.45;
	margin-bottom: 10px;
	flex: 1;
}

.step-action {
	display: flex;
	align-items: center;
}

.readonly-hint {
	font-size: 12px;
	color: var(--el-text-color-placeholder);
}

@media (max-width: 1180px) {
	.setup-grid {
		grid-template-columns: repeat(2, minmax(0, 1fr));
	}
}

@media (max-width: 640px) {
	.setup-grid {
		grid-template-columns: 1fr;
	}
}
</style>
