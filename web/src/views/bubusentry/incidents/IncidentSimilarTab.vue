<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import type { SimilarIncidentItem } from '/@/api/bubusentry/insights';
import { SEVERITY_COLORS } from '/@/constants/bubusentry';
import { formatDateTime, formatDuration } from '/@/utils/bubusentryFormat';

defineProps<{
	similarIncidents: SimilarIncidentItem[];
}>();

const emit = defineEmits<{
	(e: 'jump-incident', incidentId: number): void;
}>();

const { t } = useI18n();
const router = useRouter();
const sevColor = SEVERITY_COLORS;
const formatTime = (val?: string | null) => formatDateTime(val);
</script>

<template>
	<div class="incident-similar-list">
		<div class="sim-section-title">
			{{ t('message.bubu.incidents.similar.sectionTitle') }}
		</div>
		<el-empty
			v-if="similarIncidents.length === 0"
			:description="t('message.bubu.incidents.similar.empty')"
			:image-size="60"
		/>
		<div v-else class="sim-list">
			<div v-for="sim in similarIncidents" :key="sim.id" class="sim-card">
				<div class="sim-top">
					<div class="sim-id-group">
						<span class="score-pill">
							{{ t('message.bubu.incidents.similar.scoreBadge', { score: sim.score }) }}
						</span>
						<span class="sev-badge" :style="{ backgroundColor: sevColor[sim.severity] || '#64748B' }">
							{{ sim.severity }}
						</span>
						<el-button link type="primary" class="mono" @click="emit('jump-incident', sim.id)">
							{{ sim.incident_no }}
						</el-button>
						<span class="sim-title">{{ sim.title }}</span>
					</div>
					<div class="sim-meta mono">
						MTTR: {{ formatDuration(sim.mttr_seconds) }} · {{ formatTime(sim.triggered_at) }}
					</div>
				</div>
				<div class="sim-reasons">
					<el-tag v-for="(r, idx) in sim.reasons" :key="idx" size="small" effect="plain" type="info">
						{{ r }}
					</el-tag>
				</div>
				<div v-if="sim.resolution_note" class="sim-note">
					<b>{{ t('message.bubu.incidents.similar.resolutionNoteLabel') }}</b>{{ sim.resolution_note }}
				</div>
				<div v-if="sim.postmortem" class="sim-pm-box">
					<div class="sim-pm-head">
						<span>
							{{ t('message.bubu.incidents.similar.linkedPostmortemPrefix') }}<b>{{ sim.postmortem.title }}</b>
						</span>
						<el-button
							link
							type="primary"
							size="small"
							@click="router.push({ path: '/bubusentry/postmortems', query: { postmortem_id: String(sim.postmortem.id) } })"
						>
							{{ t('message.bubu.incidents.similar.openPostmortem') }}
						</el-button>
					</div>
					<div v-if="sim.postmortem.root_cause" class="sim-pm-line">
						<b>{{ t('message.bubu.incidents.similar.rootCauseLabel') }}</b>{{ sim.postmortem.root_cause }}
					</div>
					<div v-if="sim.postmortem.resolution_steps" class="sim-pm-line">
						<b>{{ t('message.bubu.incidents.similar.resolutionStepsLabel') }}</b>{{ sim.postmortem.resolution_steps }}
					</div>
				</div>
			</div>
		</div>
	</div>
</template>

<style scoped>
.sim-section-title {
	font-size: 13.5px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	margin-bottom: 10px;
}
.sim-list {
	display: flex;
	flex-direction: column;
	gap: 10px;
}
.sim-card {
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 12px 14px;
	background: var(--ah-surface, #ffffff);
}
.sim-top {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.sim-id-group {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.score-pill {
	background: var(--ah-tint-info-pill, #dbeafe);
	color: var(--ah-tint-info-fg, #1d4ed8);
	font-size: 11.5px;
	font-weight: 700;
	padding: 2px 7px;
	border-radius: 999px;
}
.sev-badge {
	color: #fff;
	font-size: 11px;
	font-weight: 700;
	padding: 2px var(--ah-space-2, 8px);
	border-radius: var(--ah-radius-xs, 4px);
}
.sim-title {
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.sim-meta {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.sim-reasons {
	margin-top: 8px;
	display: flex;
	gap: 6px;
	flex-wrap: wrap;
}
.sim-note {
	margin-top: 8px;
	font-size: 12.5px;
	color: var(--ah-ink, #334155);
	background: var(--ah-surface-subtle, #f8fafc);
	padding: 8px 10px;
	border-radius: 6px;
}
.sim-pm-box {
	margin-top: 8px;
	background: var(--ah-tint-success-bg, #f0fdf4);
	border: 1px solid var(--ah-tint-success-border, #bbf7d0);
	border-radius: 6px;
	padding: 8px 10px;
	font-size: 12.5px;
	color: var(--ah-tint-success-fg, #166534);
}
.sim-pm-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 8px;
}
.sim-pm-line {
	margin-top: 4px;
	color: var(--ah-ink, #1e293b);
	line-height: 1.5;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
