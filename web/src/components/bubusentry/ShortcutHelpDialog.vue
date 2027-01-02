<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';

const props = defineProps<{
	modelValue: boolean;
	mode: 'incidents' | 'alerts';
}>();

const emit = defineEmits<{
	(e: 'update:modelValue', val: boolean): void;
}>();

const { t } = useI18n();

const navItems = computed(() => [
	{ keys: ['/'], desc: t('message.bubu.workbench.shortcuts.keyFocusSearch') },
	{ keys: ['?'], desc: t('message.bubu.workbench.shortcuts.keyOpenHelp') },
	{ keys: ['↑', '↓'], desc: t('message.bubu.workbench.shortcuts.keyPrevNext') },
	{ keys: ['Esc'], desc: t('message.bubu.workbench.shortcuts.keyCloseDrawer') },
]);

const actionItems = computed(() => {
	if (props.mode === 'incidents') {
		return [
			{ keys: ['a'], desc: t('message.bubu.workbench.shortcuts.keyIncidentAck') },
			{ keys: ['r'], desc: t('message.bubu.workbench.shortcuts.keyIncidentResolve') },
			{ keys: ['s'], desc: t('message.bubu.workbench.shortcuts.keyIncidentSnooze') },
		];
	}
	return [
		{ keys: ['a'], desc: t('message.bubu.workbench.shortcuts.keyAlertAck') },
		{ keys: ['r'], desc: t('message.bubu.workbench.shortcuts.keyAlertResolve') },
	];
});
</script>

<template>
	<el-dialog
		:model-value="modelValue"
		:title="t('message.bubu.workbench.shortcuts.dialogTitle')"
		width="480px"
		@update:model-value="(v) => emit('update:modelValue', v)"
	>
		<p class="shortcut-hint">{{ t('message.bubu.workbench.shortcuts.guardHint') }}</p>

		<div class="shortcut-group">
			<div class="group-title">{{ t('message.bubu.workbench.shortcuts.groupNavigation') }}</div>
			<div v-for="(item, idx) in navItems" :key="`nav-${idx}`" class="shortcut-row">
				<span class="shortcut-desc">{{ item.desc }}</span>
				<span class="shortcut-keys">
					<kbd v-for="k in item.keys" :key="k" class="kbd">{{ k }}</kbd>
				</span>
			</div>
		</div>

		<div class="shortcut-group">
			<div class="group-title">{{ t('message.bubu.workbench.shortcuts.groupActions') }}</div>
			<div v-for="(item, idx) in actionItems" :key="`act-${idx}`" class="shortcut-row">
				<span class="shortcut-desc">{{ item.desc }}</span>
				<span class="shortcut-keys">
					<kbd v-for="k in item.keys" :key="k" class="kbd">{{ k }}</kbd>
				</span>
			</div>
		</div>
	</el-dialog>
</template>

<style scoped lang="scss">
.shortcut-hint {
	margin: 0 0 14px;
	font-size: 12.5px;
	color: var(--el-text-color-secondary);
	line-height: 1.5;
}
.shortcut-group {
	margin-bottom: 14px;
	&:last-child {
		margin-bottom: 0;
	}
}
.group-title {
	font-size: 12px;
	font-weight: 600;
	color: var(--el-text-color-secondary);
	margin-bottom: 8px;
}
.shortcut-row {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	padding: 6px 0;
	border-bottom: 1px dashed var(--el-border-color-extra-light);
	&:last-child {
		border-bottom: none;
	}
}
.shortcut-desc {
	font-size: 13px;
	color: var(--el-text-color-primary);
}
.shortcut-keys {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	flex-shrink: 0;
}
.kbd {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	min-width: 24px;
	height: 22px;
	padding: 0 6px;
	border-radius: 5px;
	border: 1px solid var(--el-border-color);
	background: var(--el-fill-color-light);
	color: var(--el-text-color-primary);
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 11.5px;
	font-weight: 600;
}
</style>
