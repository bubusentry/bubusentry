<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { WorkflowActionMeta } from '/@/api/bubusentry/workflows';

defineProps<{
	compatibleActionsCatalog: WorkflowActionMeta[];
	metaPoolErrors: string[];
}>();

const emit = defineEmits<{
	(e: 'add-step', act: WorkflowActionMeta): void;
	(e: 'retry-meta-pools'): void;
}>();

const { t } = useI18n();
</script>

<template>
	<aside class="palette-pane">
		<div class="pane-title">{{ t('message.bubu.workflows.paletteTitle') }}</div>
		<el-alert
			v-if="metaPoolErrors.length > 0"
			type="error"
			:closable="false"
			show-icon
			style="margin-bottom: 8px"
			:title="
				t('message.bubu.workflows.metaPoolErrorTitle', {
					items: metaPoolErrors.join(t('message.bubu.workflows.listSeparator')),
				})
			"
		>
			<template #default>
				<el-button link type="primary" size="small" @click="emit('retry-meta-pools')">
					{{ t('message.bubu.workflows.retryLoadBtn') }}
				</el-button>
			</template>
		</el-alert>
		<div class="palette-list">
			<button
				v-for="act in compatibleActionsCatalog"
				:key="act.type"
				type="button"
				class="palette-item"
				@click="emit('add-step', act)"
			>
				<div class="palette-top">
					<span class="palette-cat">{{ act.category }}</span>
					<el-tag
						size="small"
						:type="act.execution_phase === 'inline' ? 'success' : 'primary'"
						effect="plain"
					>
						{{
							act.execution_phase === 'inline'
								? t('message.bubu.workflows.phaseCanInline')
								: t('message.bubu.workflows.phaseAsyncAction')
						}}
					</el-tag>
				</div>
				<div class="palette-name">+ {{ act.label }}</div>
				<div class="palette-desc">{{ act.desc }}</div>
			</button>
		</div>
	</aside>
</template>

<style scoped lang="scss">
.palette-pane {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	padding: 12px;
	overflow-y: auto;
}
.pane-title {
	font-size: 13px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	margin-bottom: 10px;
}
.palette-list {
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.palette-item {
	text-align: left;
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 8px 10px;
	background: var(--ah-surface-subtle, #f8fafc);
	cursor: pointer;
	transition: all 0.14s ease;
	&:hover {
		border-color: #2563eb;
		background: var(--ah-tint-info-bg, #eff6ff);
	}
}
.palette-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 6px;
	margin-bottom: 3px;
}
.palette-cat {
	font-size: 11px;
	color: var(--ah-ink-muted, #64748b);
}
.palette-name {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.palette-desc {
	font-size: 11.5px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 2px;
	line-height: 1.4;
}
</style>
