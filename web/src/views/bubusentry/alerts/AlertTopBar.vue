<script setup lang="ts">
import { useI18n } from 'vue-i18n';

defineProps<{
	streamStatus: string;
	streamStatusLabel: string;
	summary: { total: number; p0: number; p1: number; unhandled: number; silenced: number };
	soundEnabled: boolean;
	onlyMine: boolean;
	showSilenced: boolean;
	onlyFlapping: boolean;
	showClosed: boolean;
	canBatchClose: boolean;
}>();

const emit = defineEmits<{
	(e: 'update:soundEnabled', val: boolean): void;
	(e: 'update:onlyMine', val: boolean): void;
	(e: 'update:showSilenced', val: boolean): void;
	(e: 'update:onlyFlapping', val: boolean): void;
	(e: 'update:showClosed', val: boolean): void;
	(e: 'toggle-only-mine'): void;
	(e: 'toggle-silenced', val: boolean): void;
	(e: 'toggle-flapping'): void;
	(e: 'toggle-closed'): void;
	(e: 'batch-close'): void;
	(e: 'refresh'): void;
	(e: 'open-shortcuts'): void;
}>();

const { t } = useI18n();
</script>

<template>
	<header class="console-bar">
		<div class="bar-left">
			<span class="sse-pill" :class="streamStatus">
				<span class="sse-dot" />
				{{ streamStatusLabel }}
			</span>
			<div class="stat-strip">
				<span class="stat-chip">{{ t('message.bubu.alerts.topbar.active') }} <strong>{{ summary.total }}</strong></span>
				<span class="stat-chip p0">P0 <strong>{{ summary.p0 }}</strong></span>
				<span class="stat-chip p1">P1 <strong>{{ summary.p1 }}</strong></span>
				<span class="stat-chip unhandled">
					{{ t('message.bubu.alerts.topbar.unhandled') }} <strong>{{ summary.unhandled }}</strong>
				</span>
			</div>
		</div>

		<div class="bar-right">
			<el-switch
				:model-value="soundEnabled"
				:active-text="t('message.bubu.alerts.topbar.sound')"
				size="small"
				@update:model-value="(v) => emit('update:soundEnabled', Boolean(v))"
			/>
			<el-checkbox
				:model-value="onlyMine"
				size="small"
				border
				@update:model-value="(v) => emit('update:onlyMine', Boolean(v))"
				@change="emit('toggle-only-mine')"
			>
				{{ t('message.bubu.alerts.topbar.onlyMine') }}
			</el-checkbox>
			<el-checkbox
				:model-value="showSilenced"
				size="small"
				border
				@update:model-value="(v) => emit('update:showSilenced', Boolean(v))"
				@change="(v: any) => emit('toggle-silenced', Boolean(v))"
			>
				{{ t('message.bubu.alerts.topbar.onlySilenced', { count: summary.silenced || 0 }) }}
			</el-checkbox>
			<el-checkbox
				:model-value="onlyFlapping"
				size="small"
				border
				@update:model-value="(v) => emit('update:onlyFlapping', Boolean(v))"
				@change="emit('toggle-flapping')"
			>
				{{ t('message.bubu.alerts.topbar.onlyFlapping') }}
			</el-checkbox>
			<el-checkbox
				:model-value="showClosed"
				size="small"
				border
				@update:model-value="(v) => emit('update:showClosed', Boolean(v))"
				@change="emit('toggle-closed')"
			>
				{{ t('message.bubu.alerts.topbar.includeClosed') }}
			</el-checkbox>
			<el-button v-if="canBatchClose" size="small" type="danger" plain @click="emit('batch-close')">
				{{ t('message.bubu.alerts.topbar.batchClose') }}
			</el-button>
			<el-button size="small" @click="emit('refresh')">
				{{ t('message.bubu.domain.actions.refresh') }}
			</el-button>
			<el-tooltip :content="t('message.bubu.workbench.shortcuts.entryTooltip')" placement="bottom">
				<el-button size="small" plain class="shortcut-trigger-btn" @click="emit('open-shortcuts')">
					<kbd class="kbd-chip">?</kbd>
					<span>{{ t('message.bubu.workbench.shortcuts.entryBtn') }}</span>
				</el-button>
			</el-tooltip>
		</div>
	</header>
</template>

<style scoped lang="scss">
.console-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: var(--ah-radius-card, 12px);
	padding: var(--ah-space-2, 8px) var(--ah-space-4, 16px);
	gap: var(--ah-space-3, 12px);
	flex-wrap: wrap;
}
.bar-left,
.bar-right {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
}
.sse-pill {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	font-size: 12px;
	font-weight: 600;
	padding: 3px 10px;
	border-radius: 999px;
	background: var(--ah-surface-subtle, #f3f4f6);
	color: var(--ah-ink-secondary, #4b5563);
	.sse-dot {
		width: 8px;
		height: 8px;
		border-radius: 50%;
		background: #9ca3af;
	}
	&.connected {
		background: rgba(16, 185, 129, 0.14);
		color: var(--ah-success, #047857);
		.sse-dot {
			background: #10b981;
		}
	}
	&.reconnecting,
	&.connecting {
		background: rgba(245, 158, 11, 0.14);
		color: var(--ah-warning, #b45309);
		.sse-dot {
			background: #f59e0b;
		}
	}
}
.stat-strip {
	display: flex;
	gap: 8px;
}
.stat-chip {
	font-size: 12px;
	color: var(--ah-ink, #374151);
	background: var(--ah-surface-subtle, #f9fafb);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 4px;
	padding: 2px 8px;
	&.p0 strong {
		color: #dc2626;
	}
	&.p1 strong {
		color: #ea580c;
	}
	&.unhandled strong {
		color: var(--ah-accent-link, #2563eb);
	}
}
.shortcut-trigger-btn {
	display: inline-flex;
	align-items: center;
	gap: 4px;
}
.kbd-chip {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	min-width: 16px;
	height: 16px;
	padding: 0 4px;
	border-radius: 4px;
	border: 1px solid var(--el-border-color);
	background: var(--el-fill-color-light);
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	font-size: 11px;
	font-weight: 600;
	line-height: 1;
}
</style>
