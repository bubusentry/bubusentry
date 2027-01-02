<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { CopyDocument } from '@element-plus/icons-vue';
import type { SimulatedEventResult } from '/@/api/bubusentry/pipeline';
import { pluginName } from '/@/utils/pluginI18n';

const props = defineProps<{
	event: SimulatedEventResult;
}>();

const { t } = useI18n();

const verdictMeta = computed<{ label: string; type: 'success' | 'warning' | 'danger' | 'info' | 'primary' }>(() => {
	const v = props.event.verdict;
	const map: Record<string, { label: string; type: 'success' | 'warning' | 'danger' | 'info' | 'primary' }> = {
		dropped: { label: t('message.bubu.simulator.verdictDropped'), type: 'info' },
		silenced: { label: t('message.bubu.simulator.verdictSilenced'), type: 'info' },
		inhibited: { label: t('message.bubu.simulator.verdictInhibited'), type: 'warning' },
		resolved_event: { label: t('message.bubu.simulator.verdictResolved'), type: 'success' },
		unrouted: { label: t('message.bubu.simulator.verdictUnrouted'), type: 'warning' },
		create_new: { label: t('message.bubu.simulator.verdictCreateNew'), type: 'danger' },
		create_new_linked: { label: t('message.bubu.simulator.verdictCreateNewLinked'), type: 'danger' },
		merge_by_group_key: { label: t('message.bubu.simulator.verdictMergeGroup'), type: 'primary' },
		merge_by_topology: { label: t('message.bubu.simulator.verdictMergeTopology'), type: 'primary' },
		reopen_recent: { label: t('message.bubu.simulator.verdictReopen'), type: 'warning' },
	};
	return map[v] || { label: t('message.bubu.simulator.verdictUnrouted'), type: 'info' };
});

const addedLabelEntries = computed(() => Object.entries(props.event.stage_2_enrichment.diff_added_or_updated || {}));
const cmdbEntries = computed(() => Object.entries(props.event.stage_6_card_preview?.cmdb_summary || {}));

const stage1StatusMeta = computed<{ label: string; type: 'danger' | 'success' | 'info' }>(() => {
	const s = String(props.event.stage_1_normalize.status || '').toLowerCase();
	if (s === 'resolved') {
		return { label: t('message.bubu.simulator.statusResolvedShort'), type: 'success' };
	}
	if (s === 'firing') {
		return { label: t('message.bubu.simulator.statusFiringShort'), type: 'danger' };
	}
	return { label: s || '-', type: 'info' };
});

function formatTraceStatus(status: string): { label: string; type: 'success' | 'warning' | 'danger' | 'info' } {
	const map: Record<string, { key: string; type: 'success' | 'warning' | 'danger' | 'info' }> = {
		matched: { key: 'message.bubu.simulator.traceStatusMatched', type: 'success' },
		miss: { key: 'message.bubu.simulator.traceStatusMiss', type: 'info' },
		no_key: { key: 'message.bubu.simulator.traceStatusNoKey', type: 'info' },
		skipped: { key: 'message.bubu.simulator.traceStatusSkipped', type: 'info' },
		skipped_http_disabled: { key: 'message.bubu.simulator.traceStatusSkippedHttpDisabled', type: 'warning' },
		skipped_non_readonly_method: { key: 'message.bubu.simulator.traceStatusSkippedNonReadonly', type: 'warning' },
		cache_hit: { key: 'message.bubu.simulator.traceStatusCacheHit', type: 'success' },
		cache_miss_cached: { key: 'message.bubu.simulator.traceStatusCacheMissCached', type: 'info' },
		http_hit: { key: 'message.bubu.simulator.traceStatusHttpHit', type: 'success' },
		not_found: { key: 'message.bubu.simulator.traceStatusNotFound', type: 'info' },
		circuit_open: { key: 'message.bubu.simulator.traceStatusCircuitOpen', type: 'warning' },
		degraded: { key: 'message.bubu.simulator.traceStatusDegraded', type: 'danger' },
	};
	const hit = map[status];
	return hit ? { label: t(hit.key), type: hit.type } : { label: status || '-', type: 'info' };
}

function formatTraceReason(tr: Record<string, any>): string {
	if (tr.status === 'skipped_http_disabled') {
		return t('message.bubu.simulator.traceReasonSkippedHttpDisabled');
	}
	return String(tr.reason || '');
}

const noiseOutcomeLabel = computed(() => {
	const map: Record<string, string> = {
		passed: t('message.bubu.simulator.noiseOutcomePassed'),
		dropped: t('message.bubu.simulator.noiseOutcomeDropped'),
		silenced: t('message.bubu.simulator.noiseOutcomeSilenced'),
		inhibited: t('message.bubu.simulator.noiseOutcomeInhibited'),
	};
	return map[props.event.stage_3_noise_reduction.outcome] || props.event.stage_3_noise_reduction.outcome;
});

function truncateMiddleOrHead(val: string, head = 12): string {
	if (!val || val.length <= head + 4) return val;
	return `${val.slice(0, head)}…`;
}

async function copyFullValue(val: string) {
	if (!val) return;
	try {
		await navigator.clipboard?.writeText(val);
		ElMessage.success(t('message.bubu.simulator.copiedHint'));
	} catch {
		// ignore clipboard permission errors
	}
}
</script>

<template>
	<div class="sim-result">
		<!-- Verdict Header -->
		<div class="verdict-card">
			<div class="verdict-top">
				<span class="verdict-title">{{ t('message.bubu.simulator.verdictTitle') }}</span>
				<el-tag :type="verdictMeta.type" effect="dark">{{ verdictMeta.label }}</el-tag>
			</div>
			<div class="verdict-sub">
				<el-tag size="small" effect="plain">{{ event.normalized.severity || 'P2' }}</el-tag>
				<span class="verdict-alert-title">{{ event.normalized.title }}</span>
			</div>
		</div>

		<!-- Warnings -->
		<el-alert
			v-if="event.warnings.length > 0"
			type="warning"
			show-icon
			:closable="false"
			:title="t('message.bubu.simulator.warningsTitle', { count: event.warnings.length })"
			class="sim-alert"
		>
			<ul class="warn-list">
				<li v-for="(w, idx) in event.warnings" :key="idx">{{ w }}</li>
			</ul>
		</el-alert>

		<!-- Stage 1: Normalize -->
		<section class="stage-card">
			<header class="stage-head">
				<span>{{ t('message.bubu.simulator.stage1Title') }}</span>
				<el-tag size="small" :type="stage1StatusMeta.type" effect="light">{{ stage1StatusMeta.label }}</el-tag>
			</header>
			<p v-if="!event.stage_1_normalize.executed" class="muted-hint">
				{{ t('message.bubu.simulator.skippedNormalizeHint') }}
			</p>
			<div class="kv-grid">
				<div>
					<span class="kv-k">{{ t('message.bubu.simulator.hostLabel') }}:</span>
					<code class="mono">{{ event.stage_1_normalize.host || '-' }}</code>
				</div>
				<div>
					<span class="kv-k">{{ t('message.bubu.simulator.dedupKeyLabel') }}:</span>
					<code class="mono">{{ event.stage_1_normalize.dedup_key || '-' }}</code>
				</div>
				<div class="kv-wide">
					<span class="kv-k">{{ t('message.bubu.simulator.fingerprintLabel') }}:</span>
					<code class="mono">{{ event.stage_1_normalize.fingerprint }}</code>
				</div>
			</div>
		</section>

		<!-- Stage 2: Enrichment & Tag Rules -->
		<section class="stage-card">
			<header class="stage-head">
				<span>{{ t('message.bubu.simulator.stage2Title') }}</span>
				<el-tag size="small" type="info" effect="plain">
					+{{ addedLabelEntries.length }} / -{{ event.stage_2_enrichment.diff_removed.length }}
				</el-tag>
			</header>
			<div v-if="addedLabelEntries.length > 0" class="stage-row">
				<span class="row-label">{{ t('message.bubu.simulator.addedLabelsLabel') }}</span>
				<div class="tag-wrap">
					<el-tag v-for="[k, v] in addedLabelEntries" :key="k" size="small" type="success" effect="light">
						{{ k }}={{ v }}
					</el-tag>
				</div>
			</div>
			<div v-if="event.stage_2_enrichment.diff_removed.length > 0" class="stage-row">
				<span class="row-label">{{ t('message.bubu.simulator.removedLabelsLabel') }}</span>
				<div class="tag-wrap">
					<el-tag v-for="k in event.stage_2_enrichment.diff_removed" :key="k" size="small" type="danger" effect="plain">
						{{ k }}
					</el-tag>
				</div>
			</div>
			<p v-if="addedLabelEntries.length === 0 && event.stage_2_enrichment.diff_removed.length === 0" class="muted-hint">
				{{ t('message.bubu.simulator.noLabelDiff') }}
			</p>
			<div v-if="event.stage_2_enrichment.source_traces.length > 0" class="stage-row">
				<span class="row-label">{{ t('message.bubu.simulator.enrichmentSourcesLabel') }}</span>
				<div class="trace-list">
					<div v-for="(tr, idx) in event.stage_2_enrichment.source_traces" :key="idx" class="trace-item">
						<span class="trace-name">{{ tr.name || tr.source_type }}</span>
						<el-tag size="small" :type="formatTraceStatus(tr.status).type" effect="light">
							{{ formatTraceStatus(tr.status).label }}
						</el-tag>
						<span v-if="formatTraceReason(tr)" class="trace-reason">{{ formatTraceReason(tr) }}</span>
					</div>
				</div>
			</div>
			<div v-if="event.stage_2_enrichment.tag_rules.length > 0" class="stage-row">
				<span class="row-label">{{ t('message.bubu.simulator.tagRulesLabel') }}</span>
				<div class="tag-wrap">
					<el-tag v-for="r in event.stage_2_enrichment.tag_rules" :key="r.rule_id" size="small" type="primary" effect="plain">
						{{ r.name }}
					</el-tag>
				</div>
			</div>
		</section>

		<!-- Stage 3: Noise Reduction -->
		<section class="stage-card">
			<header class="stage-head">
				<span>{{ t('message.bubu.simulator.stage3Title') }}</span>
				<el-tag
					size="small"
					:type="event.stage_3_noise_reduction.blocked_routing ? 'warning' : 'success'"
					effect="light"
				>
					{{ noiseOutcomeLabel }}
				</el-tag>
			</header>
			<p class="stage-text">
				<template v-if="event.stage_3_noise_reduction.drop_match">
					{{ t('message.bubu.simulator.noiseDropped', { name: event.stage_3_noise_reduction.drop_match.name }) }}
				</template>
				<template v-else-if="event.stage_3_noise_reduction.silence_match">
					{{ t('message.bubu.simulator.noiseSilenced', { name: event.stage_3_noise_reduction.silence_match.name }) }}
				</template>
				<template v-else-if="event.stage_3_noise_reduction.inhibit_match">
					{{
						t('message.bubu.simulator.noiseInhibited', {
							name: event.stage_3_noise_reduction.inhibit_match.name,
							id: event.stage_3_noise_reduction.inhibit_match.source_alert_id,
						})
					}}
				</template>
				<template v-else>
					{{ t('message.bubu.simulator.noisePassed') }}
				</template>
			</p>
		</section>

		<!-- Stage 4: Routing & Topology -->
		<section class="stage-card">
			<header class="stage-head">
				<span>{{ t('message.bubu.simulator.stage4Title') }}</span>
				<el-tag v-if="event.stage_4_routing" size="small" type="primary" effect="plain">
					{{ event.stage_4_routing.rule_name }}
				</el-tag>
			</header>
			<template v-if="event.stage_4_routing">
				<p class="stage-text">{{ event.stage_4_routing.merge_reason }}</p>
				<div class="kv-grid">
					<div>
						<span class="kv-k">{{ t('message.bubu.simulator.routeRuleLabel') }}:</span>
						<span>{{ event.stage_4_routing.rule_name }}</span>
					</div>
					<div>
						<span class="kv-k">{{ t('message.bubu.simulator.effectiveOwnerLabel') }}:</span>
						<span>{{ event.stage_4_routing.effective_assignee || event.stage_4_routing.effective_team || t('message.bubu.simulator.unassignedLabel') }}</span>
					</div>
					<div v-if="event.stage_4_routing.group_key" class="kv-wide kv-copy-row">
						<span class="kv-k">{{ t('message.bubu.simulator.groupKeyLabel') }}:</span>
						<el-tooltip :content="event.stage_4_routing.group_key" placement="top">
							<code class="mono mono-hash">{{ truncateMiddleOrHead(event.stage_4_routing.group_key, 12) }}</code>
						</el-tooltip>
						<el-button
							link
							size="small"
							type="primary"
							:title="t('message.bubu.simulator.copyValueBtn')"
							@click="copyFullValue(event.stage_4_routing.group_key)"
						>
							<el-icon><CopyDocument /></el-icon>
						</el-button>
					</div>
					<div v-if="event.stage_4_routing.target_incident">
						<span class="kv-k">{{ t('message.bubu.simulator.targetIncidentLabel') }}:</span>
						<code class="mono">{{ event.stage_4_routing.target_incident.incident_no }}</code>
					</div>
					<div v-if="event.stage_4_routing.linked_incident">
						<span class="kv-k">{{ t('message.bubu.simulator.linkedIncidentLabel') }}:</span>
						<code class="mono">{{ event.stage_4_routing.linked_incident.incident_no }}</code>
					</div>
					<div v-if="event.stage_4_routing.topology_correlation?.path" class="kv-wide">
						<span class="kv-k">{{ t('message.bubu.simulator.topologyPathLabel') }}:</span>
						<code class="mono">{{ event.stage_4_routing.topology_correlation.path }}</code>
					</div>
				</div>
			</template>
			<p v-else class="muted-hint">
				{{ event.stage_3_noise_reduction.blocked_routing ? event.stage_3_noise_reduction.reason : t('message.bubu.simulator.unroutedHint') }}
			</p>
		</section>

		<!-- Stage 5: On-Call & Channels -->
		<section class="stage-card">
			<header class="stage-head">
				<span>{{ t('message.bubu.simulator.stage5Title') }}</span>
				<el-tag v-if="event.stage_5_oncall.evaluated" size="small" type="info" effect="plain">
					{{
						t('message.bubu.simulator.deliverableSummary', {
							deliverable: event.stage_5_oncall.deliverable_channel_count,
							total: event.stage_5_oncall.channels.length,
						})
					}}
				</el-tag>
			</header>
			<template v-if="event.stage_5_oncall.evaluated">
				<div class="stage-row">
					<span class="row-label">{{ t('message.bubu.simulator.oncallRecipientsLabel') }}</span>
					<div v-if="event.stage_5_oncall.recipients.length > 0" class="tag-wrap">
						<el-tag v-for="u in event.stage_5_oncall.recipients" :key="u.id" size="small" effect="plain">
							{{ u.name }}
						</el-tag>
					</div>
					<span v-else class="muted-hint">{{ t('message.bubu.simulator.noRecipientsHint') }}</span>
				</div>
				<div v-if="event.stage_5_oncall.channels.length > 0" class="channel-list">
					<div v-for="ch in event.stage_5_oncall.channels" :key="ch.channel_id" class="channel-item">
						<div class="channel-head">
							<span class="channel-name">{{ ch.channel_name }}</span>
							<el-tag v-if="ch.channel_type" size="small" effect="plain">
								{{ pluginName('notifications', ch.channel_type, ch.channel_type) }}
							</el-tag>
							<el-tag v-if="!ch.is_active" size="small" type="danger" effect="light">
								{{ t('message.bubu.simulator.channelDisabledTag') }}
							</el-tag>
							<el-tag v-else-if="ch.will_deliver" size="small" type="success" effect="light">
								{{ t('message.bubu.simulator.channelDeliverTag') }}
							</el-tag>
							<el-tag v-else size="small" type="warning" effect="light">
								{{ t('message.bubu.simulator.channelSkipTag') }}
							</el-tag>
						</div>
						<div v-if="ch.allowed_recipients.length > 0" class="channel-meta">
							<span class="kv-k">{{ t('message.bubu.simulator.allowedRecipientsLabel') }}:</span>
							{{ ch.allowed_recipients.join(', ') }}
						</div>
						<div v-if="ch.skipped_by_preferences.length > 0" class="channel-meta warn-text">
							<span class="kv-k">{{ t('message.bubu.simulator.skippedPrefsLabel') }}:</span>
							{{ ch.skipped_by_preferences.map((s) => `${s.user} (${s.reason})`).join('; ') }}
						</div>
						<div v-if="ch.missing_external_identities.length > 0" class="channel-meta warn-text">
							<span class="kv-k">{{ t('message.bubu.simulator.missingIdentityLabel') }}:</span>
							{{ ch.missing_external_identities.join(', ') }}
						</div>
						<div v-if="ch.skip_reason" class="channel-meta muted-hint">{{ ch.skip_reason }}</div>
					</div>
				</div>
			</template>
			<p v-else class="muted-hint">{{ event.stage_5_oncall.reason }}</p>
		</section>

		<!-- Stage 6: IM Rich Card Preview -->
		<section v-if="event.stage_6_card_preview" class="stage-card card-preview-box">
			<header class="stage-head">
				<span>{{ t('message.bubu.simulator.stage6Title') }}</span>
				<div class="tag-wrap">
					<el-tag v-if="event.stage_6_card_preview.preview_channel_name" size="small" type="info" effect="plain">
						{{ t('message.bubu.simulator.cardPreviewChannelTag', { name: event.stage_6_card_preview.preview_channel_name }) }}
					</el-tag>
					<el-tag size="small" type="primary" effect="plain">
						{{
							event.stage_6_card_preview.is_existing_incident
								? t('message.bubu.simulator.cardExistingTag')
								: t('message.bubu.simulator.cardVirtualTag')
						}}
					</el-tag>
				</div>
			</header>
			<div class="im-card-mock">
				<div class="im-card-header">
					<el-tag size="small" type="danger" effect="dark">{{ event.stage_6_card_preview.severity }}</el-tag>
					<code class="mono">{{ event.stage_6_card_preview.incident_no }}</code>
					<span class="im-card-title">{{ event.stage_6_card_preview.title }}</span>
				</div>
				<div class="im-card-meta">
					<span>{{ event.stage_6_card_preview.status_display }}</span>
					<span>·</span>
					<span>{{ event.stage_6_card_preview.assignee_name || t('message.bubu.simulator.unassignedLabel') }}</span>
					<template v-if="event.stage_6_card_preview.team_name">
						<span>·</span>
						<span>{{ event.stage_6_card_preview.team_name }}</span>
					</template>
				</div>
				<div v-if="cmdbEntries.length > 0" class="stage-row">
					<span class="row-label">{{ t('message.bubu.simulator.cardCmdbLabel') }}</span>
					<div class="tag-wrap">
						<el-tag v-for="[k, v] in cmdbEntries" :key="k" size="small" type="info" effect="plain">
							{{ k }}={{ v }}
						</el-tag>
					</div>
				</div>
				<div v-if="event.stage_6_card_preview.recent_change" class="stage-row">
					<span class="row-label">{{ t('message.bubu.simulator.cardChangeLabel') }}</span>
					<div class="stage-text">
						{{ event.stage_6_card_preview.recent_change.title }}
						<span v-if="event.stage_6_card_preview.recent_change.version" class="mono">
							({{ event.stage_6_card_preview.recent_change.version }})
						</span>
					</div>
				</div>
				<div v-if="event.stage_6_card_preview.allowed_actions.length > 0" class="stage-row">
					<span class="row-label">{{ t('message.bubu.simulator.cardActionsLabel') }}</span>
					<div class="tag-wrap">
						<el-tag
							v-for="act in event.stage_6_card_preview.allowed_actions"
							:key="act.action_type"
							size="small"
							:type="act.style === 'danger' ? 'danger' : act.style === 'primary' ? 'primary' : 'info'"
							effect="plain"
						>
							{{ act.label }}
						</el-tag>
					</div>
				</div>
			</div>
		</section>
	</div>
</template>

<style scoped lang="scss">
.sim-result {
	display: flex;
	flex-direction: column;
	gap: 12px;
}
.verdict-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	background: var(--ah-surface-subtle, #f8fafc);
	border-radius: 8px;
	padding: 12px 14px;
}
.verdict-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin-bottom: 6px;
}
.verdict-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.verdict-sub {
	display: flex;
	align-items: center;
	gap: 8px;
	min-width: 0;
}
.verdict-alert-title {
	font-size: 13px;
	color: var(--ah-ink, #1f2937);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.sim-alert {
	margin: 0;
	border: 1px solid #f59e0b;
	background: #fffbeb;
	--el-alert-title-font-size: 13px;
	:deep(.el-alert__title) {
		color: #92400e;
		font-weight: 600;
	}
	:deep(.el-alert__icon) {
		color: #d97706;
	}
	:deep(.el-alert__description) {
		color: #78350f;
	}
}
:global(html.dark) .sim-alert {
	border-color: rgba(245, 158, 11, 0.45);
	background: rgba(245, 158, 11, 0.14);
	:deep(.el-alert__title) {
		color: #fde68a;
	}
	:deep(.el-alert__description) {
		color: #fef3c7;
	}
}
.kv-copy-row {
	display: inline-flex;
	align-items: center;
	gap: 4px;
}
.mono-hash {
	padding: 1px 6px;
	border-radius: 4px;
	background: var(--ah-surface-subtle, #f3f4f6);
	border: 1px solid var(--ah-border, #e5e7eb);
}
.warn-list {
	margin: 4px 0 0;
	padding-left: 18px;
	font-size: 12px;
}
.stage-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	background: var(--ah-surface, #ffffff);
	border-radius: 8px;
	padding: 12px 14px;
}
.stage-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	margin-bottom: 8px;
}
.stage-row {
	margin-top: 8px;
}
.row-label {
	display: block;
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-bottom: 4px;
}
.stage-text {
	margin: 0;
	font-size: 12.5px;
	color: var(--ah-ink, #1f2937);
	line-height: 1.5;
}
.muted-hint {
	margin: 0;
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.kv-grid {
	display: grid;
	grid-template-columns: repeat(2, minmax(0, 1fr));
	gap: 6px 12px;
	font-size: 12px;
}
.kv-wide {
	grid-column: 1 / -1;
}
.kv-k {
	color: var(--ah-ink-muted, #6b7280);
	margin-right: 4px;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 11.5px;
	word-break: break-all;
}
.tag-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
}
.trace-list,
.channel-list {
	display: flex;
	flex-direction: column;
	gap: 8px;
	margin-top: 6px;
}
.trace-item {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	font-size: 12px;
}
.trace-name {
	font-weight: 500;
	color: var(--ah-ink, #1f2937);
}
.trace-reason {
	color: var(--ah-ink-muted, #6b7280);
}
.channel-item {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 8px 10px;
	background: var(--ah-surface-subtle, #f9fafb);
}
.channel-head {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.channel-name {
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.channel-meta {
	margin-top: 4px;
	font-size: 12px;
	color: var(--ah-ink, #1f2937);
}
.warn-text {
	color: var(--el-color-warning-dark-2, #b45309);
}
.im-card-mock {
	border-left: 3px solid var(--el-color-danger, #ef4444);
	background: var(--ah-surface-subtle, #f8fafc);
	border-radius: 6px;
	padding: 10px 12px;
}
.im-card-header {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.im-card-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.im-card-meta {
	display: flex;
	align-items: center;
	gap: 6px;
	margin-top: 4px;
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
</style>
