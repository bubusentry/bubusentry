<script setup lang="ts">
import { onBeforeUnmount, onDeactivated, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';

const props = withDefaults(
	defineProps<{
		modelValue: boolean;
		title?: string;
		subtitle?: string;
		loading?: boolean;
		hasPrev?: boolean;
		hasNext?: boolean;
		positionText?: string;
		drawerClass?: string;
	}>(),
	{
		title: '',
		subtitle: '',
		loading: false,
		hasPrev: false,
		hasNext: false,
		positionText: '',
		drawerClass: 'ah-focus-drawer',
	}
);

const emit = defineEmits<{
	(e: 'update:modelValue', value: boolean): void;
	(e: 'prev'): void;
	(e: 'next'): void;
	(e: 'closed'): void;
}>();

const { t } = useI18n();

function isEditableTarget(target: EventTarget | null): boolean {
	if (!target || !(target instanceof HTMLElement)) return false;
	const tag = target.tagName.toLowerCase();
	if (tag === 'input' || tag === 'textarea' || tag === 'select') return true;
	if (target.isContentEditable) return true;
	return Boolean(target.closest('.el-dialog, .el-message-box, .el-select-dropdown'));
}

function handleKeydown(event: KeyboardEvent) {
	if (!props.modelValue) return;
	if (event.metaKey || event.ctrlKey || event.altKey) return;
	if (isEditableTarget(event.target)) return;
	if (event.key === 'ArrowUp' && props.hasPrev) {
		event.preventDefault();
		emit('prev');
	} else if (event.key === 'ArrowDown' && props.hasNext) {
		event.preventDefault();
		emit('next');
	}
}

function closeDrawer() {
	emit('update:modelValue', false);
}

onMounted(() => {
	window.addEventListener('keydown', handleKeydown);
});

onBeforeUnmount(() => {
	window.removeEventListener('keydown', handleKeydown);
});

onDeactivated(() => {
	if (props.modelValue) {
		emit('update:modelValue', false);
	}
});
</script>

<template>
	<el-drawer
		:model-value="modelValue"
		direction="rtl"
		size="74%"
		append-to-body
		:show-close="false"
		:close-on-press-escape="true"
		:class="drawerClass"
		@update:model-value="(val: boolean) => emit('update:modelValue', val)"
		@closed="emit('closed')"
	>
		<template #header>
			<div class="fdd-header">
				<div class="fdd-header-left">
					<slot name="header">
						<div class="fdd-title-stack">
							<span class="fdd-title">{{ title }}</span>
							<span v-if="subtitle" class="fdd-subtitle">{{ subtitle }}</span>
						</div>
					</slot>
				</div>
				<div class="fdd-header-right">
					<slot name="header-extra" />
					<div v-if="hasPrev || hasNext || positionText" class="fdd-nav-group">
						<span v-if="positionText" class="fdd-pos mono">{{ positionText }}</span>
						<el-button
							size="small"
							plain
							class="fdd-icon-btn"
							:disabled="!hasPrev"
							:title="t('message.bubu.components.focusDrawer.prevTooltip')"
							@click="emit('prev')"
						>
							↑
						</el-button>
						<el-button
							size="small"
							plain
							class="fdd-icon-btn"
							:disabled="!hasNext"
							:title="t('message.bubu.components.focusDrawer.nextTooltip')"
							@click="emit('next')"
						>
							↓
						</el-button>
					</div>
					<span class="fdd-kbd-hint">{{ t('message.bubu.components.focusDrawer.kbdHint') }}</span>
					<el-button
						size="small"
						plain
						class="fdd-icon-btn"
						:title="t('message.bubu.components.focusDrawer.closeTooltip')"
						@click="closeDrawer"
					>
						✕
					</el-button>
				</div>
			</div>
		</template>

		<div class="fdd-body" v-loading="loading">
			<slot />
		</div>
	</el-drawer>
</template>

<style scoped>
.fdd-header {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: var(--ah-space-3, 12px);
	padding: var(--ah-space-3, 12px) var(--ah-space-5, 20px);
	min-height: 52px;
	flex-wrap: wrap;
}
.fdd-header-left {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	min-width: 0;
	flex: 1;
}
.fdd-title-stack {
	display: flex;
	flex-direction: column;
	gap: 2px;
	min-width: 0;
}
.fdd-title {
	font-size: 15px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.fdd-subtitle {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.fdd-header-right {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-shrink: 0;
}
.fdd-nav-group {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-1, 4px);
}
.fdd-pos {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	padding: 0 var(--ah-space-1, 4px);
}
.fdd-icon-btn {
	min-width: 28px;
	padding: 0 var(--ah-space-2, 8px);
	border-radius: var(--ah-radius-sm, 6px);
}
.fdd-kbd-hint {
	font-size: 11px;
	color: var(--ah-ink-muted, #64748b);
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: var(--ah-radius-sm, 6px);
	padding: 2px var(--ah-space-2, 8px);
}
.fdd-body {
	padding: var(--ah-space-4, 16px) var(--ah-space-5, 20px) var(--ah-space-6, 24px);
	min-height: 100%;
	box-sizing: border-box;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
@media (max-width: 768px) {
	.fdd-header {
		padding: var(--ah-space-3, 12px) var(--ah-space-4, 16px);
	}
	.fdd-kbd-hint {
		display: none;
	}
	.fdd-body {
		padding: var(--ah-space-3, 12px) var(--ah-space-4, 16px) var(--ah-space-5, 20px);
	}
}
</style>
