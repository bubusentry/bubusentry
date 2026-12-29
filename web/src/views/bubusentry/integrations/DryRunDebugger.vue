<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { SEVERITY_COLORS } from '/@/constants/bubusentry';
import PluginIcon from '/@/components/bubusentry/PluginIcon.vue';
import { integrationAuthModeLabel, pluginName } from '/@/utils/pluginI18n';
import {
	integrationApi,
	type AdapterMetadata,
	type DryRunResult,
	type IntegrationItem,
} from '/@/api/bubusentry/integration';

const { t } = useI18n();

const props = defineProps<{
	modelValue: boolean;
	integration: IntegrationItem | null;
	adapters: AdapterMetadata[];
}>();

const emit = defineEmits<{
	'update:modelValue': [value: boolean];
	saved: [integration: IntegrationItem];
}>();

const visible = computed({
	get: () => props.modelValue,
	set: (val: boolean) => emit('update:modelValue', val),
});

const payloadText = ref('');
const headersText = ref('');
const mappingText = ref('');
const running = ref(false);
const saving = ref(false);
const parseError = ref('');
const result = ref<DryRunResult | null>(null);

const currentAdapter = computed(() =>
	props.adapters.find((a) => a.adapter_type === props.integration?.adapter_type)
);

const severityColorMap: Record<string, string> = SEVERITY_COLORS;

function loadSamplePayload() {
	if (currentAdapter.value) {
		payloadText.value = JSON.stringify(currentAdapter.value.sample_payload, null, 2);
		const sampleHeaders = currentAdapter.value.sample_headers || {};
		headersText.value = Object.keys(sampleHeaders).length > 0 ? JSON.stringify(sampleHeaders, null, 2) : '';
		parseError.value = '';
	}
}

function resetMappingToSaved() {
	if (props.integration) {
		const cfg =
			Object.keys(props.integration.mapping_config || {}).length > 0
				? props.integration.mapping_config
				: props.integration.effective_mapping;
		mappingText.value = JSON.stringify(cfg, null, 2);
		parseError.value = '';
	}
}

watch(
	() => [props.modelValue, props.integration?.id],
	([open]) => {
		if (open && props.integration) {
			result.value = null;
			parseError.value = '';
			loadSamplePayload();
			resetMappingToSaved();
		}
	},
	{ immediate: true }
);

async function runDryRun() {
	if (!props.integration) return;
	parseError.value = '';

	let parsedPayload: any;
	let parsedHeaders: Record<string, string> = {};
	let parsedMapping: Record<string, any> | null = null;
	try {
		parsedPayload = JSON.parse(payloadText.value);
	} catch (e: any) {
		parseError.value = t('message.bubu.integrations.dryRun.errPayloadJson', { msg: e.message });
		return;
	}

	if (headersText.value.trim()) {
		try {
			const rawHeaders = JSON.parse(headersText.value);
			if (rawHeaders && typeof rawHeaders === 'object' && !Array.isArray(rawHeaders)) {
				parsedHeaders = Object.fromEntries(
					Object.entries(rawHeaders).map(([k, v]) => [String(k), String(v ?? '')])
				);
			} else {
				parseError.value = t('message.bubu.integrations.dryRun.errHeadersNotObj');
				return;
			}
		} catch (e: any) {
			parseError.value = t('message.bubu.integrations.dryRun.errHeadersJson', { msg: e.message });
			return;
		}
	}

	if (mappingText.value.trim()) {
		try {
			parsedMapping = JSON.parse(mappingText.value);
		} catch (e: any) {
			parseError.value = t('message.bubu.integrations.dryRun.errMappingJson', { msg: e.message });
			return;
		}
	}

	running.value = true;
	try {
		result.value = await integrationApi.dryRun(props.integration.id, {
			payload: parsedPayload,
			headers: parsedHeaders,
			mapping_config_override: parsedMapping,
		});
	} finally {
		running.value = false;
	}
}

async function saveMappingConfig() {
	if (!props.integration) return;
	parseError.value = '';
	let parsedMapping: Record<string, any>;
	try {
		parsedMapping = mappingText.value.trim() ? JSON.parse(mappingText.value) : {};
	} catch (e: any) {
		parseError.value = t('message.bubu.integrations.dryRun.errMappingJson', { msg: e.message });
		return;
	}

	saving.value = true;
	try {
		const updated = await integrationApi.update(props.integration.id, {
			mapping_config: parsedMapping,
		});
		ElMessage.success(t('message.bubu.integrations.dryRun.msgMappingSaved'));
		emit('saved', updated);
	} finally {
		saving.value = false;
	}
}
</script>

<template>
	<el-drawer
		v-model="visible"
		size="88%"
		:destroy-on-close="false"
		class="dryrun-drawer"
	>
		<template #header>
			<div class="drawer-head">
				<div>
					<h3 class="drawer-title" style="display: flex; align-items: center; gap: 8px">
						<span
							v-if="currentAdapter"
							style="display: inline-flex; align-items: center"
							:style="{ color: currentAdapter.accent_color || '#3B82F6' }"
						>
							<PluginIcon :icon-key="currentAdapter.icon_key" :size="18" />
						</span>
						<span>{{ t('message.bubu.integrations.dryRun.title') }}</span>
						<el-tag v-if="currentAdapter?.version" size="small" effect="plain">v{{ currentAdapter.version }}</el-tag>
						<el-tag v-if="integration?.auth_mode_label || integration?.auth_mode" size="small" type="info" effect="plain">
							{{ integrationAuthModeLabel(integration.auth_mode, integration.auth_mode_label || integration.auth_mode) }}
						</el-tag>
					</h3>
					<p class="drawer-sub" v-if="integration">
						{{
							t('message.bubu.integrations.dryRun.subtitle', {
								name: integration.name,
								adapter: pluginName('integrations', integration.adapter_type, currentAdapter?.display_name || integration.adapter_display_name || integration.adapter_type),
							})
						}}
					</p>
				</div>
				<div class="drawer-actions">
					<el-button @click="loadSamplePayload">{{ t('message.bubu.integrations.dryRun.loadSampleBtn') }}</el-button>
					<el-button @click="saveMappingConfig" :loading="saving">{{ t('message.bubu.integrations.dryRun.saveMappingBtn') }}</el-button>
					<el-button type="primary" @click="runDryRun" :loading="running">{{ t('message.bubu.integrations.dryRun.runBtn') }}</el-button>
				</div>
			</div>
		</template>

		<el-alert
			v-if="parseError"
			type="error"
			:title="parseError"
			:closable="false"
			style="margin-bottom: 12px"
		/>

		<div class="workbench">
			<section class="pane pane-inputs">
				<div class="editor-block">
					<div class="block-bar">
						<span class="block-label">{{ t('message.bubu.integrations.dryRun.payloadLabel') }}</span>
						<span class="block-hint">{{ t('message.bubu.integrations.dryRun.payloadHint') }}</span>
					</div>
					<el-input
						v-model="payloadText"
						type="textarea"
						:rows="13"
						class="mono-editor"
						:placeholder="t('message.bubu.integrations.dryRun.payloadPlaceholder')"
					/>
				</div>

				<div class="editor-block">
					<div class="block-bar">
						<span class="block-label">{{ t('message.bubu.integrations.dryRun.headersLabel') }}</span>
						<span class="block-hint">{{ t('message.bubu.integrations.dryRun.headersHint') }}</span>
					</div>
					<el-input
						v-model="headersText"
						type="textarea"
						:rows="3"
						class="mono-editor"
						:placeholder="t('message.bubu.integrations.dryRun.headersPlaceholder')"
					/>
				</div>

				<div class="editor-block">
					<div class="block-bar">
						<span class="block-label">{{ t('message.bubu.integrations.dryRun.mappingLabel') }}</span>
						<el-button link type="primary" size="small" @click="resetMappingToSaved">
							{{ t('message.bubu.integrations.dryRun.resetMappingBtn') }}
						</el-button>
					</div>
					<el-input
						v-model="mappingText"
						type="textarea"
						:rows="15"
						class="mono-editor"
						:placeholder="t('message.bubu.integrations.dryRun.mappingPlaceholder')"
					/>
				</div>
			</section>

			<section class="pane pane-output">
				<div class="block-bar">
					<span class="block-label">{{ t('message.bubu.integrations.dryRun.traceTitle') }}</span>
					<span v-if="result" class="trace-meta">
						{{ t('message.bubu.integrations.dryRun.traceMeta', { count: result.split_count, ms: result.duration_ms }) }}
					</span>
				</div>

				<div v-if="!result" class="empty-trace">
					<p>{{ t('message.bubu.integrations.dryRun.emptyTrace') }}</p>
				</div>

				<div v-else class="trace-list">
					<article v-for="ev in result.events" :key="ev.index" class="event-card">
						<div class="event-card-head">
							<span
								class="sev-pill"
								:style="{ backgroundColor: severityColorMap[ev.normalized.severity] || '#64748B' }"
							>
								{{ ev.normalized.severity }}
							</span>
							<span class="status-pill" :class="ev.normalized.status">
								{{
									ev.normalized.status === 'resolved'
										? t('message.bubu.domain.alertStatus.resolved')
										: t('message.bubu.domain.alertStatus.firing')
								}}
							</span>
							<span class="event-title">{{ ev.normalized.title }}</span>
						</div>

						<p v-if="ev.normalized.description" class="event-desc">{{ ev.normalized.description }}</p>

						<dl class="meta-grid">
							<div>
								<dt>{{ t('message.bubu.integrations.dryRun.fieldHost') }}</dt>
								<dd class="mono">{{ ev.normalized.host || '-' }}</dd>
							</div>
							<div>
								<dt>{{ t('message.bubu.integrations.dryRun.fieldDedupKey') }}</dt>
								<dd class="mono">{{ ev.dedup_key }}</dd>
							</div>
							<div class="span-2">
								<dt>{{ t('message.bubu.integrations.dryRun.fieldFingerprint') }}</dt>
								<dd class="mono fingerprint">{{ ev.fingerprint }}</dd>
							</div>
						</dl>

						<div class="label-section">
							<div class="sub-label">{{ t('message.bubu.integrations.dryRun.extractedLabels', { count: Object.keys(ev.labels).length }) }}</div>
							<div class="tag-list">
								<span v-for="(val, key) in ev.labels" :key="key" class="kv-chip mono">
									<span class="kv-k">{{ key }}</span>=<span class="kv-v">{{ val }}</span>
								</span>
							</div>
						</div>

						<div v-if="ev.enrichment && Object.keys(ev.enrichment.added_labels || {}).length > 0" class="stage-note">
							<strong>{{ t('message.bubu.integrations.dryRun.enrichmentHit') }}</strong>
							<span v-for="(val, key) in ev.enrichment.added_labels" :key="key" class="kv-chip mono" style="margin-right: 4px">
								{{ key }}={{ val }}
							</span>
						</div>

						<div v-if="ev.tag_rules && ev.tag_rules.matched_rules.length > 0" class="stage-note">
							<strong>{{ t('message.bubu.integrations.dryRun.tagRulesHit') }}</strong>
							{{ ev.tag_rules.matched_rules.map((r) => r.name).join(t('message.bubu.integrations.dryRun.listSep')) }}
						</div>

						<div v-if="ev.drop_match" class="drop-hit">
							<strong>{{ t('message.bubu.integrations.dryRun.dropHitPrefix') }}</strong>{{
								t('message.bubu.integrations.dryRun.dropHitDetail', {
									name: ev.drop_match.name,
									priority: ev.drop_match.priority,
								})
							}}
						</div>

						<div v-else-if="ev.silence_match" class="silence-hit">
							<strong>{{ t('message.bubu.integrations.dryRun.silenceHitPrefix') }}</strong>{{
								t('message.bubu.integrations.dryRun.silenceHitDetail', {
									name: ev.silence_match.name,
									mode: ev.silence_match.mode,
									reason: ev.silence_match.reason,
								})
							}}
						</div>

						<div v-else-if="ev.inhibit_match" class="silence-hit">
							<strong>{{ t('message.bubu.integrations.dryRun.inhibitHitPrefix') }}</strong>{{
								t('message.bubu.integrations.dryRun.inhibitHitDetail', {
									name: ev.inhibit_match.name,
									sourceId: ev.inhibit_match.source_alert_id,
									sourceTitle: ev.inhibit_match.source_alert_title,
								})
							}}
						</div>

						<div v-else-if="ev.routing_preview" class="stage-note">
							<div>
								<strong>{{ t('message.bubu.integrations.dryRun.routingHitPrefix') }}</strong>{{ ev.routing_preview.rule_name }}
								<span v-if="ev.routing_preview.rule_selected?.primary_assignee || ev.routing_preview.primary_assignee">
									{{
										t('message.bubu.integrations.dryRun.routingRuleSelectedAssignee', {
											name: ev.routing_preview.rule_selected?.primary_assignee || ev.routing_preview.primary_assignee,
										})
									}}
								</span>
								<span v-if="ev.routing_preview.rule_selected?.team || ev.routing_preview.team">
									{{
										t('message.bubu.integrations.dryRun.routingTeamWrap', {
											team: ev.routing_preview.rule_selected?.team || ev.routing_preview.team,
										})
									}}
								</span>
								<span v-if="ev.routing_preview.notify_channels.length > 0">
									{{
										t('message.bubu.integrations.dryRun.routingNotifyChannels', {
											channels: ev.routing_preview.notify_channels.join(t('message.bubu.integrations.dryRun.listSep')),
										})
									}}
								</span>
							</div>
							<div style="margin-top: 4px">
								<strong>{{ t('message.bubu.integrations.dryRun.effectiveOwnershipPrefix') }}</strong>
								<span v-if="ev.routing_preview.target_incident">
									{{
										ev.routing_preview.predicted_action === 'merge_by_topology'
											? t('message.bubu.integrations.dryRun.actionMergeTopology')
											: ev.routing_preview.predicted_action === 'reopen_recent'
												? t('message.bubu.integrations.dryRun.actionReopenRecent')
												: t('message.bubu.integrations.dryRun.actionMergeGroup')
									}}
									<code class="mono">{{ ev.routing_preview.target_incident.incident_no }}</code>
									{{ t('message.bubu.integrations.dryRun.finalAssigneeLabel') }}<b>{{ ev.routing_preview.effective_assignee || t('message.bubu.domain.handlingStatus.unhandled') }}</b>
									<span v-if="ev.routing_preview.effective_team"> ({{ ev.routing_preview.effective_team }})</span>
								</span>
								<span v-else-if="ev.routing_preview.predicted_action === 'create_new_linked'">
									{{ t('message.bubu.integrations.dryRun.actionCreateLinkedPrefix') }}
									<code class="mono">{{ ev.routing_preview.linked_incident?.incident_no }}</code>
									{{ t('message.bubu.integrations.dryRun.actionCreateLinkedSuffix') }}
									{{ t('message.bubu.integrations.dryRun.finalAssigneeLabel') }}<b>{{ ev.routing_preview.effective_assignee || ev.routing_preview.primary_assignee || t('message.bubu.domain.handlingStatus.unhandled') }}</b>
									<span v-if="ev.routing_preview.effective_team"> ({{ ev.routing_preview.effective_team }})</span>
								</span>
								<span v-else>
									{{ t('message.bubu.integrations.dryRun.actionCreateNew') }}
									{{ t('message.bubu.integrations.dryRun.finalAssigneeLabel') }}<b>{{ ev.routing_preview.effective_assignee || ev.routing_preview.primary_assignee || t('message.bubu.domain.handlingStatus.unhandled') }}</b>
								</span>
							</div>
							<div v-if="ev.routing_preview.merge_reason" style="margin-top: 3px; color: var(--ah-ink-secondary, #475569)">
								{{ t('message.bubu.integrations.dryRun.mergeReason', { reason: ev.routing_preview.merge_reason }) }}
							</div>
							<div
								v-if="ev.routing_preview.topology_correlation?.enabled"
								style="margin-top: 3px; color: var(--ah-ink-secondary, #475569)"
							>
								{{
									t('message.bubu.integrations.dryRun.topologyPrefix', {
										hops: ev.routing_preview.topology_correlation.max_hops,
										minutes: ev.routing_preview.topology_correlation.window_minutes,
									})
								}}
								<span v-if="ev.routing_preview.topology_cross_team_policy_label">
									{{
										t('message.bubu.integrations.dryRun.topologyCrossTeam', {
											policy: ev.routing_preview.topology_cross_team_policy_label,
										})
									}}
								</span>
								{{
									t('message.bubu.integrations.dryRun.topologySuffix', {
										reason: ev.routing_preview.topology_correlation.reason,
									})
								}}
							</div>
							<div
								v-if="ev.routing_preview.topology_candidates && ev.routing_preview.topology_candidates.length > 0"
								style="margin-top: 3px; color: var(--ah-ink-secondary, #475569)"
							>
								{{ t('message.bubu.integrations.dryRun.topologyCandidatesPrefix', { count: ev.routing_preview.topology_candidates.length }) }}
								<span v-for="(c, ci) in ev.routing_preview.topology_candidates" :key="c.incident_id">
									<span v-if="ci > 0">{{ t('message.bubu.integrations.dryRun.semiSep') }}</span>
									<code class="mono">{{ c.incident_no }}</code>{{
										t('message.bubu.integrations.dryRun.topologyCandidateMeta', {
											hops: c.hops,
											owner: c.assignee || c.team || t('message.bubu.domain.handlingStatus.unhandled'),
										})
									}}
								</span>
							</div>
							<div
								v-if="ev.routing_preview.notification_impact"
								style="margin-top: 4px; color: var(--ah-tint-info-fg, #1e3a8a)"
							>
								<strong>{{ t('message.bubu.integrations.dryRun.notificationImpactPrefix') }}</strong>{{ ev.routing_preview.notification_impact.summary }}
							</div>
							<div
								v-if="ev.routing_preview.owner_changed_by_merge && ev.routing_preview.merge_warning"
								style="margin-top: 4px; color: var(--ah-tint-warn-fg, #b45309); font-weight: 600"
							>
								⚠ {{ ev.routing_preview.merge_warning }}
							</div>
						</div>

						<div v-else class="stage-note" style="color: var(--ah-ink-muted, #64748b)">
							<strong>{{ t('message.bubu.integrations.dryRun.noRoutingPrefix') }}</strong>{{ t('message.bubu.integrations.dryRun.noRoutingDetail') }}
						</div>

						<div v-if="ev.warnings.length > 0" class="warning-box">
							<div v-for="(w, idx) in ev.warnings" :key="idx">{{ w }}</div>
						</div>
					</article>
				</div>
			</section>
		</div>
	</el-drawer>
</template>

<style scoped lang="scss">
.drawer-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 16px;
	width: 100%;
}
.drawer-title {
	margin: 0;
	font-size: 16px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.drawer-sub {
	margin: 4px 0 0;
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.drawer-actions {
	display: flex;
	gap: 8px;
}
.workbench {
	display: grid;
	grid-template-columns: 1fr 1fr;
	gap: 16px;
	height: calc(100vh - 125px);
}
.pane {
	display: flex;
	flex-direction: column;
	gap: 12px;
	min-height: 0;
	overflow-y: auto;
	background: var(--ah-bg, #f6f7f9);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: 6px;
	padding: 14px;
}
.editor-block {
	display: flex;
	flex-direction: column;
	gap: 6px;
}
.block-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
}
.block-label {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink, #1f2937);
}
.block-hint,
.trace-meta {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.mono-editor :deep(textarea) {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
	line-height: 1.5;
	background: var(--ah-surface, #ffffff);
}
.empty-trace {
	margin-top: 48px;
	text-align: center;
	color: var(--ah-ink-muted, #6b7280);
	font-size: 13px;
	padding: 0 24px;
}
.trace-list {
	display: flex;
	flex-direction: column;
	gap: 12px;
}
.event-card {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e6ec);
	border-radius: 6px;
	padding: 14px;
}
.event-card-head {
	display: flex;
	align-items: center;
	gap: 8px;
	margin-bottom: 8px;
}
.sev-pill {
	color: #ffffff;
	font-size: 11px;
	font-weight: 700;
	padding: 2px 7px;
	border-radius: 4px;
}
.status-pill {
	font-size: 11px;
	padding: 2px 7px;
	border-radius: 4px;
	font-weight: 600;
	&.firing {
		background: var(--ah-tint-danger-bg, #fef2f2);
		color: var(--ah-tint-danger-fg, #b91c1c);
	}
	&.resolved {
		background: var(--ah-tint-success-bg, #f0fdf4);
		color: var(--ah-tint-success-fg, #15803d);
	}
}
.event-title {
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	font-size: 14px;
}
.event-desc {
	margin: 0 0 10px;
	font-size: 12px;
	color: var(--ah-ink-secondary, #4b5563);
	line-height: 1.5;
}
.meta-grid {
	display: grid;
	grid-template-columns: 1fr 1fr;
	gap: 8px 12px;
	margin: 0 0 12px;
	padding: 10px;
	background: var(--ah-surface-subtle, #f9fafb);
	border-radius: 4px;
	border: 1px solid var(--ah-border, #eef0f4);
	dt {
		font-size: 11px;
		color: var(--ah-ink-muted, #6b7280);
		margin-bottom: 2px;
	}
	dd {
		margin: 0;
		font-size: 12px;
		color: var(--ah-ink-strong, #111827);
		word-break: break-all;
	}
	.span-2 {
		grid-column: span 2;
	}
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
.sub-label {
	font-size: 12px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #374151);
	margin-bottom: 6px;
}
.tag-list {
	display: flex;
	flex-wrap: wrap;
	gap: 6px;
}
.kv-chip {
	font-size: 11px;
	background: var(--ah-tint-info-bg, #eff6ff);
	border: 1px solid var(--ah-tint-info-border, #dbeafe);
	border-radius: 4px;
	padding: 2px 6px;
	color: var(--ah-tint-info-fg, #1e3a8a);
	.kv-k {
		font-weight: 600;
	}
}
.warning-box {
	margin-top: 10px;
	padding: 8px 10px;
	background: var(--ah-tint-warn-bg, #fffbeb);
	border: 1px solid var(--ah-tint-warn-border, #fde68a);
	border-radius: 4px;
	color: var(--ah-tint-warn-fg, #92400e);
	font-size: 12px;
}
.stage-note {
	margin-top: 8px;
	font-size: 12px;
	color: var(--ah-ink-secondary, #374151);
}
.drop-hit {
	margin-top: 8px;
	padding: 6px 10px;
	background: var(--ah-tint-danger-bg, #fef2f2);
	border: 1px solid var(--ah-tint-danger-border, #fecaca);
	border-radius: 4px;
	color: var(--ah-tint-danger-fg, #991b1b);
	font-size: 12px;
}
.silence-hit {
	margin-top: 8px;
	padding: 6px 10px;
	background: var(--ah-tint-warn-pill, #fef3c7);
	border: 1px solid var(--ah-tint-warn-border, #fcd34d);
	border-radius: 4px;
	color: var(--ah-tint-warn-fg, #92400e);
	font-size: 12px;
}
</style>
