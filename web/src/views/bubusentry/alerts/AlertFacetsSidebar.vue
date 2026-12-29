<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { LabelFacetItem } from '/@/api/bubusentry/alert';

defineProps<{
	facets: LabelFacetItem[];
	selectedLabels: string[];
}>();

const emit = defineEmits<{
	(e: 'toggle-label', label: string): void;
	(e: 'manage-tags'): void;
	(e: 'facet-command', cmd: string, facet: LabelFacetItem): void;
}>();

const { t } = useI18n();
</script>

<template>
	<aside class="pane-facets">
		<div class="pane-title pane-title-flex">
			<span>{{ t('message.bubu.alerts.facets.title', { count: facets.length }) }}</span>
			<el-button link type="primary" size="small" @click="emit('manage-tags')">
				{{ t('message.bubu.alerts.facets.manage') }}
			</el-button>
		</div>
		<div class="facet-list">
			<div
				v-for="f in facets"
				:key="f.label"
				class="facet-btn"
				:class="{ active: selectedLabels.includes(f.label) }"
				:style="
					f.color && !selectedLabels.includes(f.label)
						? { borderLeft: `3px solid ${f.color}`, backgroundColor: `${f.color}0a` }
						: undefined
				"
				@click="emit('toggle-label', f.label)"
			>
				<span class="facet-left" :title="f.display_name ? `${f.display_name} (${f.label})` : f.label">
					<span v-if="f.color" class="facet-color-dot" :style="{ backgroundColor: f.color }" />
					<span class="facet-text-stack">
						<span
							class="facet-kv"
							:class="{ mono: !f.display_name }"
							:style="f.color && !selectedLabels.includes(f.label) ? { color: f.color, fontWeight: 600 } : undefined"
						>
							{{ f.display_name || f.label }}
						</span>
						<span v-if="f.display_name" class="facet-sub mono">{{ f.label }}</span>
					</span>
				</span>
				<span class="facet-right">
					<span class="facet-cnt">{{ f.count }}</span>
					<el-dropdown
						trigger="click"
						placement="bottom-end"
						@command="(cmd: string) => emit('facet-command', cmd, f)"
					>
						<button
							type="button"
							class="facet-more-btn"
							:title="t('message.bubu.alerts.facets.menuTitle')"
							@click.stop
						>
							⋮
						</button>
						<template #dropdown>
							<el-dropdown-menu>
								<el-dropdown-item command="focus">{{ t('message.bubu.alerts.facets.menuFocus') }}</el-dropdown-item>
								<el-dropdown-item command="edit">
									{{ f.managed ? t('message.bubu.alerts.facets.menuEdit') : t('message.bubu.alerts.facets.menuAdopt') }}
								</el-dropdown-item>
								<el-dropdown-item command="bind">{{ t('message.bubu.alerts.facets.menuBind') }}</el-dropdown-item>
								<el-dropdown-item command="rename">{{ t('message.bubu.alerts.facets.menuRename') }}</el-dropdown-item>
								<el-dropdown-item command="createRule">{{ t('message.bubu.alerts.facets.menuCreateRule') }}</el-dropdown-item>
								<el-dropdown-item command="purgeActive" divided>
									<span style="color: #dc2626">{{ t('message.bubu.alerts.facets.menuPurgeActive') }}</span>
								</el-dropdown-item>
							</el-dropdown-menu>
						</template>
					</el-dropdown>
				</span>
			</div>
			<div v-if="facets.length === 0" class="empty-hint">{{ t('message.bubu.alerts.facets.empty') }}</div>
		</div>
	</aside>
</template>

<style scoped lang="scss">
.pane-facets {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: var(--ah-radius-card, 12px);
	display: flex;
	flex-direction: column;
	min-height: 0;
	overflow: hidden;
}
.pane-title {
	padding: 8px 12px;
	font-size: 12px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #374151);
	border-bottom: 1px solid var(--ah-border, #eef0f4);
	background: var(--ah-surface-subtle, #fafbfc);
}
.pane-title-flex {
	display: flex;
	align-items: center;
	justify-content: space-between;
}
.facet-list {
	flex: 1;
	overflow-y: auto;
	padding: 6px;
	display: flex;
	flex-direction: column;
	gap: 4px;
}
.facet-btn {
	display: flex;
	justify-content: space-between;
	align-items: center;
	width: 100%;
	padding: 5px 6px 5px 8px;
	border: 1px solid transparent;
	border-radius: 5px;
	background: transparent;
	cursor: pointer;
	font-size: 11px;
	color: var(--ah-ink-secondary, #374151);
	text-align: left;
	box-sizing: border-box;
	&:hover {
		background: var(--ah-surface-subtle, #f3f4f6);
	}
	&.active {
		background: var(--ah-tint-info-bg, #eff6ff);
		border-color: var(--ah-tint-info-border, #93c5fd);
		color: var(--ah-tint-info-fg, #1d4ed8);
		font-weight: 600;
	}
}
.facet-left {
	display: flex;
	align-items: center;
	gap: 6px;
	min-width: 0;
	flex: 1;
}
.facet-color-dot {
	width: 7px;
	height: 7px;
	border-radius: 50%;
	flex-shrink: 0;
}
.facet-text-stack {
	display: flex;
	flex-direction: column;
	min-width: 0;
}
.facet-kv {
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.facet-sub {
	font-size: 10px;
	color: #9ca3af;
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.facet-right {
	display: flex;
	align-items: center;
	gap: 3px;
	flex-shrink: 0;
}
.facet-cnt {
	background: var(--ah-border, #e5e7eb);
	color: var(--ah-ink-secondary, #374151);
	padding: 0 5px;
	border-radius: 999px;
	font-size: 10px;
}
.facet-more-btn {
	border: none;
	background: transparent;
	color: #9ca3af;
	cursor: pointer;
	padding: 0 3px;
	font-size: 13px;
	line-height: 1;
	border-radius: 3px;
	&:hover {
		background: var(--ah-border, #e5e7eb);
		color: var(--ah-ink-strong, #111827);
	}
}
.empty-hint {
	text-align: center;
	color: #9ca3af;
	font-size: 13px;
	padding: 24px 12px;
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
</style>
