<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { ArrowRight, Check } from '@element-plus/icons-vue';
import type { IncidentStatus } from '/@/api/bubusentry/incident';

export type HomeIncidentScope = 'mine' | 'unclaimed' | 'all';

export interface HomeIncidentRow {
	id: number;
	incident_no: string;
	title: string;
	severity: 'P0' | 'P1' | 'P2' | 'P3' | 'P4';
	status: IncidentStatus;
	alert_count: number;
	triggered_at: string;
	assignee_name?: string;
}

const props = defineProps<{
	loading: boolean;
	activeTab: HomeIncidentScope;
	incidents: HomeIncidentRow[];
	counts: { mine: number; unclaimed: number; all: number };
	canHandle: boolean;
	ackingIds: number[];
}>();

const emit = defineEmits<{
	(e: 'update:activeTab', scope: HomeIncidentScope): void;
	(e: 'ack', item: HomeIncidentRow): void;
	(e: 'open', id: number): void;
	(e: 'view-all'): void;
}>();

const { t } = useI18n();

const tabs = computed(() => [
	{ key: 'mine' as HomeIncidentScope, label: t('message.bubu.home.incidents.tabMine'), count: props.counts.mine },
	{
		key: 'unclaimed' as HomeIncidentScope,
		label: t('message.bubu.home.incidents.tabUnclaimed'),
		count: props.counts.unclaimed,
	},
	{ key: 'all' as HomeIncidentScope, label: t('message.bubu.home.incidents.tabAll'), count: props.counts.all },
]);

const emptyText = computed(() => {
	if (props.activeTab === 'mine') return t('message.bubu.home.incidents.emptyMine');
	if (props.activeTab === 'unclaimed') return t('message.bubu.home.incidents.emptyUnclaimed');
	return t('message.bubu.home.incidents.emptyAll');
});

function severityTagType(sev: string): 'danger' | 'warning' | 'primary' | 'info' {
	if (sev === 'P0') return 'danger';
	if (sev === 'P1') return 'warning';
	if (sev === 'P2') return 'primary';
	return 'info';
}

function formatTime(iso: string): string {
	if (!iso) return '-';
	const dt = new Date(iso);
	if (Number.isNaN(dt.getTime())) return iso;
	const pad = (n: number) => String(n).padStart(2, '0');
	return `${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}
</script>

<template>
	<el-card shadow="never" class="home-panel-card" v-loading="loading">
		<template #header>
			<div class="panel-header">
				<div class="panel-header-left">
					<span class="panel-title">{{ t('message.bubu.home.incidents.cardTitle') }}</span>
					<div class="scope-tabs" role="tablist">
						<button
							v-for="tab in tabs"
							:key="tab.key"
							type="button"
							role="tab"
							class="scope-tab-btn"
							:class="{ 'is-active': activeTab === tab.key }"
							@click="emit('update:activeTab', tab.key)"
						>
							<span>{{ tab.label }}</span>
							<span class="scope-badge" :class="{ 'is-alert': tab.key !== 'all' && tab.count > 0 }">
								{{ tab.count }}
							</span>
						</button>
					</div>
				</div>
				<el-button link type="primary" size="small" @click="emit('view-all')">
					{{ t('message.bubu.home.incidents.viewAllBtn') }}
					<el-icon class="el-icon--right"><ArrowRight /></el-icon>
				</el-button>
			</div>
		</template>

		<el-empty v-if="!loading && incidents.length === 0" :description="emptyText" :image-size="68" />

		<div v-else class="incident-list">
			<div
				v-for="item in incidents"
				:key="item.id"
				class="incident-row"
				@click="emit('open', item.id)"
			>
				<div class="row-main">
					<div class="row-title-line">
						<el-tag :type="severityTagType(item.severity)" size="small" effect="dark" class="sev-tag">
							{{ item.severity }}
						</el-tag>
						<span class="inc-no">{{ item.incident_no }}</span>
						<span class="inc-title">{{ item.title }}</span>
					</div>
					<div class="row-meta-line">
						<el-tag
							size="small"
							:type="item.status === 'triggered' ? 'danger' : 'warning'"
							effect="plain"
						>
							{{
								item.status === 'triggered'
									? t('message.bubu.home.incidents.triggeredTag')
									: t('message.bubu.home.incidents.ackedTag')
							}}
						</el-tag>
						<span class="meta-item">
							{{ t('message.bubu.home.incidents.alertCountUnit', { count: item.alert_count || 0 }) }}
						</span>
						<span class="meta-dot">·</span>
						<span class="meta-item">
							{{ item.assignee_name || t('message.bubu.home.incidents.unassigned') }}
						</span>
						<span class="meta-dot">·</span>
						<span class="meta-item">{{ formatTime(item.triggered_at) }}</span>
					</div>
				</div>

				<div class="row-actions" @click.stop>
					<el-button
						v-if="canHandle && item.status === 'triggered'"
						type="primary"
						size="small"
						plain
						:loading="ackingIds.includes(item.id)"
						@click="emit('ack', item)"
					>
						<el-icon><Check /></el-icon>
						{{ t('message.bubu.home.incidents.ackBtn') }}
					</el-button>
					<el-button link size="small" @click="emit('open', item.id)">
						{{ t('message.bubu.home.incidents.openDetailHint') }}
					</el-button>
				</div>
			</div>
		</div>
	</el-card>
</template>

<style scoped lang="scss">
.home-panel-card {
	border-radius: 10px;
	border: 1px solid var(--el-border-color-lighter);
}

.panel-header {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	flex-wrap: wrap;
}

.panel-header-left {
	display: flex;
	align-items: center;
	gap: 14px;
	flex-wrap: wrap;
}

.panel-title {
	font-size: 15px;
	font-weight: 600;
	color: var(--el-text-color-primary);
}

.scope-tabs {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	padding: 3px;
	border-radius: 8px;
	background: var(--el-fill-color-light);
}

.scope-tab-btn {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 4px 10px;
	border: none;
	border-radius: 6px;
	background: transparent;
	color: var(--el-text-color-regular);
	font-size: 12.5px;
	cursor: pointer;
	transition: background-color 0.15s ease, color 0.15s ease;

	&.is-active {
		background: var(--el-bg-color);
		color: var(--el-color-primary);
		font-weight: 600;
		box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
	}
}

.scope-badge {
	padding: 0 5px;
	min-width: 18px;
	height: 17px;
	line-height: 17px;
	text-align: center;
	border-radius: 999px;
	font-size: 11px;
	background: var(--el-fill-color);
	color: var(--el-text-color-secondary);

	&.is-alert {
		background: var(--el-color-danger-light-8);
		color: var(--el-color-danger);
	}
}

.incident-list {
	display: flex;
	flex-direction: column;
	gap: 8px;
}

.incident-row {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	padding: 12px 14px;
	border-radius: 8px;
	border: 1px solid var(--el-border-color-lighter);
	background: var(--el-fill-color-blank);
	cursor: pointer;
	transition: border-color 0.16s ease, background-color 0.16s ease;

	&:hover {
		border-color: var(--el-color-primary-light-5);
		background: var(--el-fill-color-lighter);
	}
}

.row-main {
	min-width: 0;
	flex: 1;
}

.row-title-line {
	display: flex;
	align-items: center;
	gap: 8px;
	margin-bottom: 6px;
	min-width: 0;
}

.sev-tag {
	flex-shrink: 0;
	font-weight: 700;
}

.inc-no {
	flex-shrink: 0;
	font-size: 12px;
	font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
	color: var(--el-text-color-secondary);
}

.inc-title {
	font-size: 13.5px;
	font-weight: 600;
	color: var(--el-text-color-primary);
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}

.row-meta-line {
	display: flex;
	align-items: center;
	gap: 8px;
	font-size: 12px;
	color: var(--el-text-color-secondary);
	flex-wrap: wrap;
}

.meta-dot {
	opacity: 0.5;
}

.row-actions {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-shrink: 0;
}
</style>
