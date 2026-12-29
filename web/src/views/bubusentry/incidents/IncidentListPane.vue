<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { IncidentItem, IncidentStatus } from '/@/api/bubusentry/incident';
import { SEVERITY_COLORS } from '/@/constants/bubusentry';
import { formatDateTime } from '/@/utils/bubusentryFormat';
import { incidentStatusLabel } from '/@/utils/bubuDomainI18n';

defineProps<{
	incidents: IncidentItem[];
	totalCount: number;
	loading: boolean;
	loadingMore: boolean;
	hasMoreIncidents: boolean;
	selectedIds: number[];
	activeIncident: IncidentItem | null;
	detailDrawerVisible: boolean;
	currentUserId: number | null;
	canHandle: boolean;
}>();

const emit = defineEmits<{
	(e: 'scroll', ev: Event): void;
	(e: 'select', inc: IncidentItem): void;
	(e: 'toggle-select', id: number, checked: boolean): void;
	(e: 'open-warroom', inc: IncidentItem): void;
	(e: 'ack', inc: IncidentItem): void;
	(e: 'quick-resolve', inc: IncidentItem): void;
	(e: 'load-more'): void;
}>();

const { t } = useI18n();
const listPaneRef = ref<HTMLElement | null>(null);
const sevColor: Record<string, string> = SEVERITY_COLORS;
const statusTagType: Record<IncidentStatus, 'danger' | 'warning' | 'success'> = {
	triggered: 'danger',
	acknowledged: 'warning',
	resolved: 'success',
};
const formatTime = (val?: string | null) => formatDateTime(val);

function scrollIncidentIntoView(incId: number, behavior: ScrollBehavior = 'smooth') {
	const el = listPaneRef.value?.querySelector<HTMLElement>(`[data-incident-id="${incId}"]`);
	el?.scrollIntoView({ block: 'center', behavior });
}

defineExpose({ scrollIncidentIntoView });
</script>

<template>
	<div class="list-shell">
		<section ref="listPaneRef" class="list-pane" v-loading="loading" @scroll="(ev) => emit('scroll', ev)">
			<el-empty v-if="!loading && incidents.length === 0" :description="t('message.bubu.incidents.list.empty')" />
			<div
				v-for="inc in incidents"
				:key="inc.id"
				:data-incident-id="inc.id"
				class="inc-card"
				:class="{
					active: activeIncident?.id === inc.id,
					'drawer-open': detailDrawerVisible && activeIncident?.id === inc.id,
					'assigned-me': Boolean(currentUserId && inc.assignee === currentUserId),
				}"
				@click="emit('select', inc)"
			>
				<span class="sev-strip" :style="{ backgroundColor: sevColor[inc.severity] || '#64748B' }" />
				<div v-if="canHandle" class="inc-check" @click.stop>
					<el-checkbox
						:model-value="selectedIds.includes(inc.id)"
						@change="(val: boolean) => emit('toggle-select', inc.id, val)"
					/>
				</div>
				<div class="inc-main">
					<div class="inc-top">
						<span class="sev-badge" :style="{ backgroundColor: sevColor[inc.severity] || '#64748B' }">
							{{ inc.severity }}
						</span>
						<span class="mono inc-no">{{ inc.incident_no }}</span>
						<span class="inc-title">{{ inc.title }}</span>
					</div>
					<div class="inc-meta">
						<span class="lvl-pill">L{{ inc.current_escalation_level }}</span>
						<span class="alert-pill">{{ t('message.bubu.incidents.list.alertCount', { count: inc.alert_count }) }}</span>
						<span v-if="inc.has_ai_adopted" class="ai-adopted-pill">{{ t('message.bubu.incidents.list.aiAdopted') }}</span>
						<span v-else-if="inc.has_ai_diagnosis" class="ai-diag-pill">{{ t('message.bubu.incidents.list.aiDiagnosed') }}</span>
						<span
							v-if="inc.warroom_status === 'active'"
							class="warroom-pill is-active"
							:title="t('message.bubu.incidents.list.warroomActiveTitle')"
							@click.stop="emit('open-warroom', inc)"
						>
							{{ t('message.bubu.incidents.list.warroomActive') }}
						</span>
						<span
							v-else-if="inc.warroom_status === 'archived'"
							class="warroom-pill is-archived"
							:title="t('message.bubu.incidents.list.warroomArchivedTitle')"
							@click.stop="emit('open-warroom', inc)"
						>
							{{ t('message.bubu.incidents.list.warroomArchived') }}
						</span>
						<span v-if="currentUserId && inc.assignee === currentUserId" class="mine-pill">
							{{ t('message.bubu.incidents.list.assignedToMe') }}
						</span>
						<span class="inc-meta-sep">
							{{ t('message.bubu.incidents.list.assigneeLabel') }}<b>{{ inc.assignee_name || t('message.bubu.incidents.list.unassignedShort') }}</b>
						</span>
						<span v-if="inc.team_name">{{ t('message.bubu.incidents.list.teamLabel') }}{{ inc.team_name }}</span>
						<span class="mono">{{ formatTime(inc.triggered_at) }}</span>
					</div>
				</div>
				<div class="inc-right-col" @click.stop>
					<el-tag size="small" :type="statusTagType[inc.status] || 'info'" effect="light" class="status-tag">
						{{ incidentStatusLabel(inc.status) }}
					</el-tag>
					<div v-if="canHandle" class="inc-quick-ops">
						<el-button
							v-if="inc.status === 'triggered'"
							size="small"
							type="warning"
							plain
							@click="emit('ack', inc)"
						>
							{{ t('message.bubu.incidents.detail.ack') }}
						</el-button>
						<el-button
							v-if="inc.status !== 'resolved'"
							size="small"
							type="success"
							plain
							@click="emit('quick-resolve', inc)"
						>
							{{ t('message.bubu.incidents.detail.resolve') }}
						</el-button>
					</div>
				</div>
			</div>
			<div v-if="incidents.length > 0" class="waterfall-footer">
				<span v-if="loadingMore" class="waterfall-muted">{{ t('message.bubu.incidents.list.loadingMore') }}</span>
				<el-button
					v-else-if="hasMoreIncidents"
					link
					type="primary"
					size="small"
					@click="emit('load-more')"
				>
					{{ t('message.bubu.incidents.list.loadMore', { loaded: incidents.length, total: totalCount }) }}
				</el-button>
				<span v-else class="waterfall-muted">
					{{ t('message.bubu.incidents.list.allLoaded', { count: incidents.length }) }}
				</span>
			</div>
		</section>
	</div>
</template>

<style scoped lang="scss">
.list-shell {
	display: flex;
	flex-direction: column;
	flex: 1;
	min-height: 0;
}
.list-pane {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: var(--ah-radius-card, 12px);
	overflow-y: auto;
	padding: var(--ah-space-3, 12px);
	min-width: 0;
	flex: 1;
}
.inc-card {
	position: relative;
	display: flex;
	align-items: center;
	gap: var(--ah-space-3, 12px);
	padding: var(--ah-space-3, 12px) var(--ah-space-4, 16px);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: var(--ah-radius-card-inner, 8px);
	margin-bottom: var(--ah-space-2, 8px);
	cursor: pointer;
	transition: border-color 0.15s, background-color 0.15s;
}
.inc-card:hover {
	border-color: var(--el-color-primary);
	background: var(--ah-surface-subtle, #fafcff);
}
.inc-card.assigned-me {
	background: var(--ah-tint-indigo-bg, #f8faff);
}
.inc-card.active,
.inc-card.assigned-me.active {
	border-color: var(--el-color-primary);
	background: var(--ah-accent-soft, #eff6ff);
	box-shadow: 0 0 0 1px var(--el-color-primary);
}
.sev-strip {
	position: absolute;
	left: 0;
	top: 0;
	bottom: 0;
	width: 4px;
	border-radius: var(--ah-radius-card-inner, 8px) 0 0 var(--ah-radius-card-inner, 8px);
}
.inc-main {
	flex: 1;
	min-width: 0;
}
.inc-top {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-wrap: wrap;
	margin-bottom: var(--ah-space-1, 4px);
}
.inc-right-col {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	flex-shrink: 0;
	flex-wrap: wrap;
	justify-content: flex-end;
}
.inc-quick-ops {
	display: inline-flex;
	align-items: center;
	gap: var(--ah-space-1, 4px);
}
.inc-meta-sep {
	color: var(--ah-ink-secondary, #475569);
}
.status-tag {
	margin-left: 0;
}
.inc-no {
	font-size: 12px;
	color: var(--ah-ink-secondary, #4b5563);
	font-weight: 600;
}
.sev-badge {
	color: #fff;
	font-size: 11px;
	font-weight: 700;
	padding: 2px var(--ah-space-2, 8px);
	border-radius: var(--ah-radius-xs, 4px);
}
.lvl-pill,
.alert-pill {
	font-size: 11px;
	color: var(--ah-ink-secondary, #475569);
	background: var(--ah-surface-subtle, #f1f5f9);
	padding: 2px var(--ah-space-2, 8px);
	border-radius: var(--ah-radius-xs, 4px);
}
.inc-title {
	font-size: 13.5px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	line-height: 1.45;
	min-width: 0;
}
.inc-meta {
	display: flex;
	align-items: center;
	gap: var(--ah-space-2, 8px);
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	flex-wrap: wrap;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.waterfall-footer {
	text-align: center;
	padding: 10px 0 4px;
}
.waterfall-muted {
	font-size: 12px;
	color: #94a3b8;
}
.mine-pill {
	display: inline-flex;
	align-items: center;
	padding: 1px 6px;
	border-radius: 4px;
	font-size: 11px;
	font-weight: 600;
	background: var(--ah-tint-indigo-pill, #e0e7ff);
	color: var(--ah-tint-indigo-fg, #3730a3);
	border: 1px solid var(--ah-tint-indigo-border, #c7d2fe);
}
.ai-diag-pill {
	display: inline-flex;
	align-items: center;
	padding: 1px 6px;
	border-radius: 4px;
	font-size: 11px;
	font-weight: 600;
	background: var(--ah-tint-purple-bg, #f5f3ff);
	color: var(--ah-tint-purple-fg, #6d28d9);
	border: 1px solid var(--ah-tint-purple-border, #ddd6fe);
}
.ai-adopted-pill {
	display: inline-flex;
	align-items: center;
	padding: 1px 6px;
	border-radius: 4px;
	font-size: 11px;
	font-weight: 600;
	background: var(--ah-tint-success-bg, #f0fdf4);
	color: var(--ah-tint-success-fg, #15803d);
	border: 1px solid var(--ah-tint-success-border, #bbf7d0);
}
.warroom-pill {
	font-size: 11px;
	font-weight: 600;
	padding: 1px 7px;
	border-radius: 999px;
	cursor: pointer;
	transition: opacity 0.15s ease, transform 0.15s ease;
	&:hover {
		opacity: 0.88;
		transform: translateY(-0.5px);
	}
	&.is-active {
		background: var(--ah-tint-danger-pill, #fee2e2);
		color: var(--ah-tint-danger-fg, #b91c1c);
		border: 1px solid var(--ah-tint-danger-border, #fca5a5);
	}
	&.is-archived {
		background: var(--ah-surface-subtle, #f1f5f9);
		color: var(--ah-ink-secondary, #475569);
		border: 1px solid var(--ah-border-strong, #cbd5e1);
	}
}
@media (max-width: 768px) {
	.inc-card {
		flex-direction: column;
		align-items: stretch;
	}
	.inc-right-col {
		justify-content: space-between;
	}
}
</style>
