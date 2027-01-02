<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { IncidentItem, IncidentMySummary } from '/@/api/bubusentry/incident';

export type IncidentScope = 'mine' | 'my_teams' | 'unclaimed' | 'all';

const props = defineProps<{
	scope: IncidentScope;
	mySummary: IncidentMySummary;
	canHandle: boolean;
	selectedIds: number[];
	incidents?: IncidentItem[];
}>();

const selectedItems = computed(() => {
	if (!props.incidents?.length || !props.selectedIds.length) return [];
	const idSet = new Set(props.selectedIds);
	return props.incidents.filter((item) => idSet.has(item.id));
});

const allSelectedResolved = computed(
	() => selectedItems.value.length > 0 && selectedItems.value.every((item) => item.status === 'resolved')
);

const emit = defineEmits<{
	(e: 'set-scope', next: IncidentScope): void;
	(e: 'view-related-alerts'): void;
	(e: 'batch-ack'): void;
	(e: 'batch-snooze'): void;
	(e: 'batch-reassign'): void;
	(e: 'batch-resolve'): void;
	(e: 'batch-merge'): void;
	(e: 'clear-selection'): void;
}>();

const { t } = useI18n();
</script>

<template>
	<div class="scope-wrap">
		<div class="scope-bar">
			<div class="scope-tabs">
				<button
					type="button"
					class="scope-tab"
					:class="{ active: scope === 'mine', urgent: mySummary.mine_open > 0 }"
					@click="emit('set-scope', 'mine')"
				>
					<span>{{ t('message.bubu.incidents.scope.mine') }}</span>
					<span class="scope-badge" :class="{ hot: mySummary.mine_open > 0 }">{{ mySummary.mine_open }}</span>
				</button>
				<button
					type="button"
					class="scope-tab"
					:class="{ active: scope === 'my_teams' }"
					@click="emit('set-scope', 'my_teams')"
				>
					<span>{{ t('message.bubu.incidents.scope.myTeams') }}</span>
					<span class="scope-badge">{{ mySummary.my_teams_open }}</span>
				</button>
				<button
					type="button"
					class="scope-tab"
					:class="{ active: scope === 'unclaimed' }"
					@click="emit('set-scope', 'unclaimed')"
				>
					<span>{{ t('message.bubu.incidents.scope.unclaimed') }}</span>
					<span class="scope-badge" :class="{ warn: mySummary.unclaimed_open > 0 }">{{ mySummary.unclaimed_open }}</span>
				</button>
				<button
					type="button"
					class="scope-tab"
					:class="{ active: scope === 'all' }"
					@click="emit('set-scope', 'all')"
				>
					<span>{{ t('message.bubu.incidents.scope.all') }}</span>
					<span class="scope-badge">{{ mySummary.all_open }}</span>
				</button>
			</div>
			<div v-if="mySummary.mine_open > 0" class="scope-hint">
				<span>
					{{
						t('message.bubu.incidents.scope.mineSummary', {
							open: mySummary.mine_open,
							alerts: mySummary.mine_alert_count,
						})
					}}
				</span>
				<el-button link type="primary" size="small" @click="emit('view-related-alerts')">
					{{ t('message.bubu.incidents.scope.viewRelatedAlerts') }}
				</el-button>
			</div>
		</div>

		<div v-if="canHandle && selectedIds.length > 0" class="batch-strip">
			<span>{{ t('message.bubu.incidents.batch.selectedCount', { count: selectedIds.length }) }}</span>
			<div class="batch-actions">
				<el-tooltip
					:disabled="!allSelectedResolved"
					:content="t('message.bubu.workbench.batch.allSelectedResolvedTip')"
					placement="top"
				>
					<span class="batch-btn-wrap">
						<el-button size="small" type="warning" :disabled="allSelectedResolved" @click="emit('batch-ack')">
							{{ t('message.bubu.incidents.batch.ack') }}
						</el-button>
					</span>
				</el-tooltip>
				<el-tooltip
					:disabled="!allSelectedResolved"
					:content="t('message.bubu.workbench.batch.allSelectedResolvedTip')"
					placement="top"
				>
					<span class="batch-btn-wrap">
						<el-button size="small" :disabled="allSelectedResolved" @click="emit('batch-snooze')">
							{{ t('message.bubu.workbench.batch.snoozeBtn') }}
						</el-button>
					</span>
				</el-tooltip>
				<el-tooltip
					:disabled="!allSelectedResolved"
					:content="t('message.bubu.workbench.batch.allSelectedResolvedTip')"
					placement="top"
				>
					<span class="batch-btn-wrap">
						<el-button size="small" :disabled="allSelectedResolved" @click="emit('batch-reassign')">
							{{ t('message.bubu.workbench.batch.reassignBtn') }}
						</el-button>
					</span>
				</el-tooltip>
				<el-tooltip
					:disabled="!allSelectedResolved"
					:content="t('message.bubu.workbench.batch.allSelectedResolvedTip')"
					placement="top"
				>
					<span class="batch-btn-wrap">
						<el-button size="small" type="success" :disabled="allSelectedResolved" @click="emit('batch-resolve')">
							{{ t('message.bubu.incidents.batch.resolve') }}
						</el-button>
					</span>
				</el-tooltip>
				<el-button v-if="selectedIds.length >= 2" size="small" type="primary" plain @click="emit('batch-merge')">
					{{ t('message.bubu.incidents.batch.merge') }}
				</el-button>
				<el-button size="small" text @click="emit('clear-selection')">
					{{ t('message.bubu.incidents.batch.clear') }}
				</el-button>
			</div>
		</div>
	</div>
</template>

<style scoped lang="scss">
.scope-wrap {
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-3, 12px);
}
.batch-strip {
	display: flex;
	align-items: center;
	justify-content: space-between;
	background: var(--ah-accent-soft, #eff6ff);
	border: 1px solid var(--ah-border-strong, #bfdbfe);
	border-radius: 8px;
	padding: 8px 14px;
	font-size: 13px;
	color: var(--ah-ink-strong, #1e3a8a);
}
.batch-actions {
	display: inline-flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.batch-btn-wrap {
	display: inline-flex;
}
.scope-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	flex-wrap: wrap;
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: 8px;
	padding: 6px 12px;
}
.scope-tabs {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.scope-tab {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 5px 12px;
	border-radius: 6px;
	border: 1px solid transparent;
	background: transparent;
	color: var(--ah-ink-secondary, #4b5563);
	font-size: 13px;
	font-weight: 500;
	cursor: pointer;
	transition: all 0.14s ease;
	&:hover {
		background: var(--ah-surface-subtle, #f3f4f6);
		color: var(--ah-ink-strong, #111827);
	}
	&.active {
		background: #18181b;
		color: #ffffff;
		.scope-badge {
			background: rgba(255, 255, 255, 0.2);
			color: #ffffff;
			&.hot {
				background: #ef4444;
				color: #ffffff;
			}
			&.warn {
				background: #f59e0b;
				color: #ffffff;
			}
		}
	}
}
.scope-badge {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	min-width: 20px;
	height: 18px;
	padding: 0 6px;
	border-radius: 999px;
	font-size: 11px;
	font-weight: 600;
	background: var(--ah-surface-subtle, #f3f4f6);
	color: var(--ah-ink-secondary, #4b5563);
	&.hot {
		background: var(--ah-tint-danger-pill, #fee2e2);
		color: var(--ah-tint-danger-fg, #b91c1c);
	}
	&.warn {
		background: var(--ah-tint-warn-pill, #fef3c7);
		color: var(--ah-tint-warn-fg, #b45309);
	}
}
.scope-hint {
	display: inline-flex;
	align-items: center;
	gap: 8px;
	font-size: 12.5px;
	color: var(--ah-ink-secondary, #4b5563);
}
</style>
