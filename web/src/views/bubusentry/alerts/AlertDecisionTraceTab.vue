<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AlertDecisionTrace } from '/@/api/bubusentry/alert';
import { formatDateTime } from '/@/utils/bubusentryFormat';
import { deliveryStatusLabel } from '/@/utils/bubuDomainI18n';
import { currentLocale } from '/@/utils/appearance';

defineProps<{
	alertId?: number | null;
	trace: AlertDecisionTrace | null;
	loading: boolean;
	error: string;
}>();

const emit = defineEmits<{
	(e: 'refresh', alertId: number): void;
	(e: 'jump-incident', incidentId: number): void;
}>();

const { t } = useI18n();

const EVIDENCE_STATUS_META = computed<Record<string, { label: string; type: 'success' | 'warning' | 'info' }>>(() => {
	void currentLocale.value;
	return {
		recorded: { label: t('message.bubu.alerts.trace.evidenceRecorded'), type: 'success' },
		inferred: { label: t('message.bubu.alerts.trace.evidenceInferred'), type: 'warning' },
		missing: { label: t('message.bubu.alerts.trace.evidenceMissing'), type: 'info' },
	};
});

function traceOutcomeTagType(outcome?: string): 'success' | 'warning' | 'danger' | 'info' | 'primary' {
	switch (outcome) {
		case 'passed':
		case 'applied':
		case 'recovered':
			return 'success';
		case 'blocked':
		case 'warning':
		case 'not_routed':
		case 'skipped':
			return 'warning';
		case 'failed':
			return 'danger';
		default:
			return 'info';
	}
}

const formatLogTime = (val?: string | null) => formatDateTime(val);
</script>

<template>
	<div class="decision-trace-panel" v-loading="loading">
		<div class="trace-toolbar">
			<div class="trace-legend">
				<el-tag size="small" type="success" effect="light">{{ t('message.bubu.alerts.trace.evidenceRecorded') }}</el-tag>
				<el-tag size="small" type="warning" effect="light">{{ t('message.bubu.alerts.trace.evidenceInferred') }}</el-tag>
				<el-tag size="small" type="info" effect="plain">{{ t('message.bubu.alerts.trace.evidenceMissing') }}</el-tag>
			</div>
			<el-button
				v-if="alertId"
				size="small"
				link
				type="primary"
				@click="emit('refresh', alertId)"
			>
				{{ t('message.bubu.alerts.trace.refresh') }}
			</el-button>
		</div>

		<el-alert
			v-if="error"
			type="warning"
			:closable="false"
			show-icon
			:title="error"
			style="margin-bottom: 10px"
		/>

		<template v-if="trace">
			<el-alert
				v-if="trace.no_incident_reason"
				type="warning"
				:closable="false"
				show-icon
				:title="t('message.bubu.alerts.trace.noIncidentReason', { reason: trace.no_incident_reason })"
				style="margin-bottom: 8px"
			/>
			<el-alert
				v-if="trace.no_notification_reason"
				type="info"
				:closable="false"
				show-icon
				:title="t('message.bubu.alerts.trace.noNotificationReason', { reason: trace.no_notification_reason })"
				style="margin-bottom: 8px"
			/>
			<el-alert
				v-if="trace.re_routed_after_recovery"
				type="success"
				:closable="false"
				show-icon
				:title="
					t('message.bubu.alerts.trace.reRoutedAfterRecovery', {
						reasons: trace.re_routed_reasons.join(t('message.bubu.alerts.detail.errorSeparator')),
					})
				"
				style="margin-bottom: 8px"
			/>

			<div class="trace-stages">
				<div v-for="(stage, idx) in trace.stages" :key="stage.key" class="trace-stage-card">
					<div class="trace-stage-head">
						<div class="trace-stage-title">
							<span class="trace-step-num">{{ idx + 1 }}</span>
							<span>{{ stage.title }}</span>
						</div>
						<div class="trace-stage-tags">
							<el-tag size="small" :type="traceOutcomeTagType(stage.outcome)" effect="light">
								{{ stage.outcome_label || stage.outcome }}
							</el-tag>
							<el-tag
								size="small"
								:type="(EVIDENCE_STATUS_META[stage.evidence_status] || EVIDENCE_STATUS_META.missing).type"
								effect="plain"
							>
								{{ (EVIDENCE_STATUS_META[stage.evidence_status] || EVIDENCE_STATUS_META.missing).label }}
							</el-tag>
						</div>
					</div>
					<div class="trace-stage-summary">{{ stage.summary }}</div>
					<div v-if="stage.details?.incident_id" class="trace-stage-meta">
						<span>{{ t('message.bubu.alerts.trace.linkedIncidentLabel') }}</span>
						<el-button
							link
							type="primary"
							size="small"
							@click="emit('jump-incident', stage.details.incident_id)"
						>
							{{ stage.details.incident_no }}
						</el-button>
						<span v-if="stage.details.assignee">
							{{ t('message.bubu.alerts.trace.assignee', { name: stage.details.assignee }) }}
						</span>
						<span v-if="stage.details.team">
							{{ t('message.bubu.alerts.trace.team', { name: stage.details.team }) }}
						</span>
					</div>
					<div v-if="stage.details?.topology_path" class="trace-stage-meta mono">
						{{ t('message.bubu.alerts.trace.topologyPath', { path: stage.details.topology_path }) }}
					</div>
					<div v-if="stage.details?.routing_rule_name" class="trace-stage-meta">
						{{ t('message.bubu.alerts.trace.routingRule', { name: stage.details.routing_rule_name }) }}
					</div>
					<div
						v-if="Array.isArray(stage.details?.recent_logs) && stage.details.recent_logs.length > 0"
						class="trace-notif-list"
					>
						<div v-for="nl in stage.details.recent_logs" :key="nl.id" class="trace-notif-row">
							<el-tag
								size="small"
								:type="
									nl.status === 'success'
										? 'success'
										: nl.status === 'accepted'
											? 'primary'
											: nl.status === 'failed'
												? 'danger'
												: nl.status === 'skipped'
													? 'info'
													: 'warning'
								"
								effect="plain"
							>
								{{ deliveryStatusLabel(nl.status) }}
							</el-tag>
							<span>{{ nl.channel_name || nl.channel_type || t('message.bubu.alerts.trace.channelFallback') }}</span>
							<span class="mono">{{ formatLogTime(nl.created_at) }}</span>
							<span v-if="nl.status === 'failed' && nl.response_body" class="trace-err-text">
								{{ nl.response_body }}
							</span>
						</div>
					</div>
				</div>
			</div>
		</template>
		<el-empty v-else-if="!loading && !error" :description="t('message.bubu.alerts.trace.empty')" :image-size="60" />
	</div>
</template>

<style scoped lang="scss">
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
.decision-trace-panel {
	padding: 4px 2px 10px;
}
.trace-toolbar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	margin-bottom: 10px;
}
.trace-legend {
	display: flex;
	align-items: center;
	gap: 6px;
}
.trace-stages {
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.trace-stage-card {
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #fafcff);
}
.trace-stage-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin-bottom: 4px;
}
.trace-stage-title {
	display: flex;
	align-items: center;
	gap: 6px;
	font-weight: 600;
	font-size: 13px;
	color: var(--ah-ink-strong, #0f172a);
}
.trace-step-num {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	width: 18px;
	height: 18px;
	border-radius: 50%;
	background: #e0e7ff;
	color: var(--ah-tint-indigo-fg, #3730a3);
	font-size: 11px;
	font-weight: 700;
}
.trace-stage-tags {
	display: flex;
	align-items: center;
	gap: 6px;
}
.trace-stage-summary {
	font-size: 12.5px;
	color: var(--ah-ink, #334155);
	line-height: 1.5;
}
.trace-stage-meta {
	margin-top: 4px;
	font-size: 12px;
	color: var(--ah-ink-secondary, #475569);
	display: flex;
	align-items: center;
	flex-wrap: wrap;
	gap: 4px;
}
.trace-notif-list {
	margin-top: 6px;
	display: flex;
	flex-direction: column;
	gap: 4px;
}
.trace-notif-row {
	display: flex;
	align-items: center;
	gap: 8px;
	font-size: 12px;
	color: var(--ah-ink, #334155);
}
.trace-err-text {
	color: #dc2626;
	font-size: 11.5px;
}
</style>
