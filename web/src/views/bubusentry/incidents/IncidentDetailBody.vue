<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AlertItem } from '/@/api/bubusentry/alert';
import type {
	IncidentCardReceiptItem,
	IncidentItem,
	IncidentTimelineItem,
	IncidentTopologySummary,
	IncidentWarRoomItem,
} from '/@/api/bubusentry/incident';
import type { CorrelatedChangeItem, SimilarIncidentItem } from '/@/api/bubusentry/insights';
import type { NotificationChannelItem } from '/@/api/bubusentry/oncall';
import AiDiagnosisPanel from '/@/components/bubusentry/AiDiagnosisPanel.vue';
import MarkdownView from '/@/components/bubusentry/MarkdownView.vue';
import IncidentChangesTab from './IncidentChangesTab.vue';
import IncidentSimilarTab from './IncidentSimilarTab.vue';
import IncidentTimelineTab from './IncidentTimelineTab.vue';
import IncidentTopologyTab from './IncidentTopologyTab.vue';
import IncidentWarroomTab from './IncidentWarroomTab.vue';
import { formatDuration } from '/@/utils/bubusentryFormat';
import { alertStatusLabel, handlingStatusLabel } from '/@/utils/bubuDomainI18n';

defineProps<{
	activeIncident: IncidentItem;
	canHandle: boolean;
	canConfigure: boolean;
	detailTab: 'timeline' | 'alerts' | 'topology' | 'changes' | 'similar' | 'labels' | 'warroom';
	postmortemGenerating: boolean;
	timelines: IncidentTimelineItem[];
	linkedAlerts: AlertItem[];
	correlatedChanges: CorrelatedChangeItem[];
	changeWindowBefore: number;
	changeWindowAfter: number;
	incidentTopology: IncidentTopologySummary | null;
	similarIncidents: SimilarIncidentItem[];
	incidentWarRoom: IncidentWarRoomItem | null;
	incidentCardReceipts: IncidentCardReceiptItem[];
	commentInput: string;
	commentSubmitting: boolean;
	expandedTimelineIds: Record<number, boolean>;
	canEditTimeline: (item: IncidentTimelineItem) => boolean;
	isAiAdoptedTimeline: (item: IncidentTimelineItem) => boolean;
	formatTimelineEventType: (ev: string) => string;
	formatTime: (val?: string | null) => string;
	isLongTimeline: (content?: string) => boolean;
	isMarkdownTimeline: (content?: string) => boolean;
	warroomChannelId: number | null;
	warroomEligibleChannels: NotificationChannelItem[];
	warroomChannelOptionLabel: (c: NotificationChannelItem) => string;
	warroomCreating: boolean;
	warroomNotifying: boolean;
	cardSyncing: boolean;
	warroomCmdInput: string;
	warroomCmdSending: boolean;
	warroomLastReply: string;
	isWarRoomUnbound: (wr: IncidentWarRoomItem) => boolean;
}>();

const emit = defineEmits<{
	(e: 'update:detailTab', val: 'timeline' | 'alerts' | 'topology' | 'changes' | 'similar' | 'labels' | 'warroom'): void;
	(e: 'update:commentInput', val: string): void;
	(e: 'update:warroomChannelId', val: number | null): void;
	(e: 'update:warroomCmdInput', val: string): void;
	(e: 'ack', inc: IncidentItem): void;
	(e: 'unack', inc: IncidentItem): void;
	(e: 'open-snooze'): void;
	(e: 'wake', inc: IncidentItem): void;
	(e: 'open-reassign', inc: IncidentItem): void;
	(e: 'open-resolve'): void;
	(e: 'reopen', inc: IncidentItem): void;
	(e: 'open-postmortem', inc: IncidentItem): void;
	(e: 'open-status-publish'): void;
	(e: 'focus-warroom'): void;
	(e: 'open-edit', inc: IncidentItem): void;
	(e: 'submit-comment'): void;
	(e: 'edit-timeline', item: IncidentTimelineItem): void;
	(e: 'toggle-expand', id: number): void;
	(e: 'jump-alert', alertId: number): void;
	(e: 'change-window', val: number): void;
	(e: 'record-clue', chg: CorrelatedChangeItem): void;
	(e: 'ai-diagnosed', incId: number): void;
	(e: 'ai-adopted', incId: number): void;
	(e: 'title-applied', payload: { incident_id: number; incident_title: string }): void;
	(e: 'jump-similar', incId: number): void;
	(e: 'warroom-create'): void;
	(e: 'warroom-recover', mode: 'retry_create_group' | 'fallback_to_bound_chat'): void;
	(e: 'warroom-notify'): void;
	(e: 'warroom-sync-cards'): void;
	(e: 'warroom-send-cmd', cmd?: string): void;
	(e: 'warroom-archive'): void;
}>();

const { t } = useI18n();
const aiPanelRef = ref<InstanceType<typeof AiDiagnosisPanel> | null>(null);
const detailTabsWrapRef = ref<HTMLElement | null>(null);

function refreshAiPanel() {
	aiPanelRef.value?.refresh();
}

function scrollTabsIntoView() {
	detailTabsWrapRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

defineExpose({ refreshAiPanel, scrollTabsIntoView });
</script>

<template>
	<div>
		<div class="detail-header">
			<div class="detail-head-top">
				<div v-if="canHandle" class="detail-actions">
					<el-button v-if="activeIncident.status === 'triggered'" type="warning" @click="emit('ack', activeIncident)">
						{{ t('message.bubu.incidents.detail.ack') }}
					</el-button>
					<el-button v-if="activeIncident.status === 'acknowledged'" plain @click="emit('unack', activeIncident)">
						{{ t('message.bubu.incidents.detail.unack') }}
					</el-button>
					<el-button
						v-if="activeIncident.status !== 'resolved' && !activeIncident.is_snoozed"
						plain
						@click="emit('open-snooze')"
					>
						{{ t('message.bubu.incidents.detail.snooze') }}
					</el-button>
					<el-button
						v-if="activeIncident.status !== 'resolved' && activeIncident.is_snoozed"
						type="primary"
						plain
						@click="emit('wake', activeIncident)"
					>
						{{ t('message.bubu.incidents.detail.wake') }}
					</el-button>
					<el-button v-if="activeIncident.status !== 'resolved'" @click="emit('open-reassign', activeIncident)">
						{{ t('message.bubu.incidents.detail.reassign') }}
					</el-button>
					<el-button v-if="activeIncident.status !== 'resolved'" type="success" @click="emit('open-resolve')">
						{{ t('message.bubu.incidents.detail.resolve') }}
					</el-button>
					<el-button v-if="activeIncident.status === 'resolved'" type="warning" plain @click="emit('reopen', activeIncident)">
						{{ t('message.bubu.incidents.detail.reopen') }}
					</el-button>
					<el-button
						:type="activeIncident.postmortem_id ? 'primary' : activeIncident.status === 'resolved' ? 'primary' : undefined"
						:plain="!activeIncident.postmortem_id && activeIncident.status !== 'resolved'"
						:loading="postmortemGenerating"
						@click="emit('open-postmortem', activeIncident)"
					>
						{{
							activeIncident.postmortem_id
								? t('message.bubu.incidents.detail.viewPostmortem')
								: t('message.bubu.incidents.detail.generatePostmortem')
						}}
					</el-button>
					<el-button plain type="warning" @click="emit('open-status-publish')">
						{{ t('message.bubu.incidents.detail.publishStatusNotice') }}
					</el-button>
					<el-button :type="incidentWarRoom?.status === 'active' ? 'danger' : undefined" plain @click="emit('focus-warroom')">
						{{
							incidentWarRoom?.status === 'active'
								? t('message.bubu.incidents.detail.enterWarRoom')
								: t('message.bubu.incidents.detail.launchWarRoom')
						}}
					</el-button>
				</div>
				<div v-else class="detail-actions">
					<el-button
						v-if="incidentWarRoom"
						:type="incidentWarRoom.status === 'active' ? 'danger' : 'info'"
						plain
						size="small"
						@click="emit('focus-warroom')"
					>
						{{
							incidentWarRoom.status === 'active'
								? t('message.bubu.incidents.detail.viewWarRoom')
								: t('message.bubu.incidents.list.warroomArchived')
						}}
					</el-button>
					<el-tag size="small" type="info" effect="plain">
						{{ t('message.bubu.incidents.detail.readOnlyMode') }}
					</el-tag>
				</div>
			</div>

			<div class="detail-title-row">
				<h3
					class="detail-title"
					:class="{ 'is-editable': canHandle }"
					:title="canHandle ? t('message.bubu.incidents.detail.editTitleTooltip') : undefined"
					@dblclick="canHandle && emit('open-edit', activeIncident)"
				>
					{{ activeIncident.title }}
				</h3>
				<el-button v-if="canHandle" link type="primary" size="small" @click="emit('open-edit', activeIncident)">
					{{ t('message.bubu.incidents.detail.editTitleBtn') }}
				</el-button>
			</div>
			<div v-if="activeIncident.description" class="detail-desc">
				<MarkdownView :content="activeIncident.description" compact />
			</div>

			<div class="metric-grid">
				<div class="metric-box">
					<span class="metric-label">{{ t('message.bubu.incidents.detail.assignee') }}</span>
					<span class="metric-val">
						{{ activeIncident.assignee_name || t('message.bubu.domain.actions.unassigned') }}
					</span>
				</div>
				<div class="metric-box">
					<span class="metric-label">{{ t('message.bubu.incidents.detail.teamAndRule') }}</span>
					<span class="metric-val">
						{{ activeIncident.team_name || '—' }}
						<small v-if="activeIncident.routing_rule_name">({{ activeIncident.routing_rule_name }})</small>
					</span>
				</div>
				<div class="metric-box">
					<span class="metric-label">{{ t('message.bubu.incidents.detail.mtta') }}</span>
					<span class="metric-val mono">{{ formatDuration(activeIncident.mtta_seconds) }}</span>
				</div>
				<div class="metric-box">
					<span class="metric-label">{{ t('message.bubu.incidents.detail.mttr') }}</span>
					<span class="metric-val mono">{{ formatDuration(activeIncident.mttr_seconds) }}</span>
				</div>
			</div>

			<!-- Smart Insight Banner -->
			<div
				v-if="
					incidentWarRoom?.status === 'active' ||
					correlatedChanges.length > 0 ||
					similarIncidents.length > 0 ||
					incidentTopology?.has_topology
				"
				class="insight-banner"
			>
				<button
					v-if="incidentWarRoom?.status === 'active'"
					type="button"
					class="insight-chip chip-warroom"
					@click="emit('focus-warroom')"
				>
					<span>
						{{ t('message.bubu.incidents.insightBanner.warroomActivePrefix') }}<b>{{ incidentWarRoom.chat_name }}</b>
					</span>
					<span class="insight-sub">{{ t('message.bubu.incidents.insightBanner.warroomActiveSub') }}</span>
				</button>
				<button
					v-if="incidentTopology?.has_topology"
					type="button"
					class="insight-chip chip-change"
					@click="emit('update:detailTab', 'topology')"
				>
					<span>
						{{ t('message.bubu.incidents.insightBanner.topologyPrefix') }}<b>{{
							incidentTopology.root_cause_nodes.join(t('message.bubu.incidents.insightBanner.listSeparator')) ||
							t('message.bubu.incidents.insightBanner.topologyLinked')
						}}</b>
					</span>
					<span class="insight-sub">
						{{
							incidentTopology.affected_graphs?.length
								? t('message.bubu.incidents.insightBanner.topologyAffectedGraphs', {
										graphs: incidentTopology.affected_graphs
											.map((g) => g.name)
											.join(t('message.bubu.incidents.insightBanner.listSeparator')),
								  })
								: t('message.bubu.incidents.insightBanner.topologyNodeEdgeStats', {
										nodes: incidentTopology.nodes.length,
										edges: incidentTopology.edges.length,
								  })
						}}
					</span>
				</button>
				<button
					v-if="correlatedChanges.length > 0"
					type="button"
					class="insight-chip chip-change"
					@click="emit('update:detailTab', 'changes')"
				>
					<span>
						{{ t('message.bubu.incidents.insightBanner.changesPrefix') }}<b>{{ correlatedChanges.length }}</b>{{ t('message.bubu.incidents.insightBanner.changesSuffix') }}
					</span>
					<span class="insight-sub">
						{{
							t('message.bubu.incidents.insightBanner.changesSub', {
								delta: correlatedChanges[0].delta_label,
								title: correlatedChanges[0].title,
							})
						}}
					</span>
				</button>
				<button
					v-if="similarIncidents.length > 0"
					type="button"
					class="insight-chip chip-similar"
					@click="emit('update:detailTab', 'similar')"
				>
					<span>
						{{ t('message.bubu.incidents.insightBanner.similarPrefix') }}<b>{{ similarIncidents.length }}</b>{{ t('message.bubu.incidents.insightBanner.similarSuffix') }}
					</span>
					<span class="insight-sub">
						{{ t('message.bubu.incidents.insightBanner.similarSub', { score: similarIncidents[0].score }) }}
					</span>
				</button>
			</div>
		</div>

		<div ref="detailTabsWrapRef">
			<el-tabs
				:model-value="detailTab"
				class="detail-tabs"
				@update:model-value="(v) => emit('update:detailTab', v as any)"
			>
				<el-tab-pane :label="t('message.bubu.incidents.tabs.timeline', { count: timelines.length })" name="timeline">
					<IncidentTimelineTab
						:comment-input="commentInput"
						:timelines="timelines"
						:can-handle="canHandle"
						:comment-submitting="commentSubmitting"
						:expanded-timeline-ids="expandedTimelineIds"
						:can-edit-timeline="canEditTimeline"
						:is-ai-adopted-timeline="isAiAdoptedTimeline"
						:format-timeline-event-type="formatTimelineEventType"
						:format-time="formatTime"
						:is-long-timeline="isLongTimeline"
						:is-markdown-timeline="isMarkdownTimeline"
						@update:comment-input="(v) => emit('update:commentInput', v)"
						@submit-comment="emit('submit-comment')"
						@edit-timeline="(item) => emit('edit-timeline', item)"
						@toggle-expand="(id) => emit('toggle-expand', id)"
					/>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.incidents.tabs.alerts', { count: linkedAlerts.length })" name="alerts">
					<el-table :data="linkedAlerts" size="small" stripe style="cursor: pointer" @row-click="(row: any) => emit('jump-alert', row.id)">
						<el-table-column prop="severity" :label="t('message.bubu.incidents.alertsTable.severity')" width="66" />
						<el-table-column prop="title" :label="t('message.bubu.incidents.alertsTable.title')" min-width="220" show-overflow-tooltip />
						<el-table-column prop="host" :label="t('message.bubu.incidents.alertsTable.host')" width="140" />
						<el-table-column prop="status" :label="t('message.bubu.incidents.alertsTable.sourceStatus')" width="96">
							<template #default="{ row }">{{ alertStatusLabel(row.status) }}</template>
						</el-table-column>
						<el-table-column prop="handling_status" :label="t('message.bubu.incidents.alertsTable.handlingStatus')" width="110">
							<template #default="{ row }">{{ handlingStatusLabel(row.handling_status) }}</template>
						</el-table-column>
						<el-table-column prop="trigger_count" :label="t('message.bubu.incidents.alertsTable.triggerCount')" width="84" />
						<el-table-column :label="t('message.bubu.incidents.alertsTable.actions')" width="100">
							<template #default="{ row }">
								<el-button link type="primary" @click.stop="emit('jump-alert', row.id)">
									{{ t('message.bubu.incidents.alertsTable.viewAlert') }}
								</el-button>
							</template>
						</el-table-column>
					</el-table>
				</el-tab-pane>

				<el-tab-pane
					v-if="incidentTopology?.has_topology"
					:label="t('message.bubu.incidents.tabs.topology', { count: incidentTopology.nodes.length })"
					name="topology"
				>
					<IncidentTopologyTab :topology="incidentTopology" />
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.incidents.tabs.changes', { count: correlatedChanges.length })" name="changes">
					<IncidentChangesTab
						:changes="correlatedChanges"
						:window-before="changeWindowBefore"
						:window-after="changeWindowAfter"
						:can-handle="canHandle"
						@change-window="(val) => emit('change-window', val)"
						@record-clue="(chg) => emit('record-clue', chg)"
					/>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.incidents.tabs.similar', { count: similarIncidents.length })" name="similar">
					<div style="margin-bottom: 14px">
						<AiDiagnosisPanel
							ref="aiPanelRef"
							target-type="incident"
							:target-id="activeIncident.id"
							scenario="incident_triage"
							:can-handle="canHandle"
							:can-configure="canConfigure"
							@diagnosed="emit('ai-diagnosed', activeIncident.id)"
							@adopted="emit('ai-adopted', activeIncident.id)"
							@title-applied="(p) => emit('title-applied', p)"
						/>
					</div>
					<IncidentSimilarTab
						:similar-incidents="similarIncidents"
						@jump-incident="(id) => emit('jump-similar', id)"
					/>
				</el-tab-pane>

				<el-tab-pane :label="t('message.bubu.incidents.tabs.labels')" name="labels">
					<div class="kv-grid">
						<div v-for="(val, key) in activeIncident.labels_json" :key="key" class="kv-chip">
							<span class="kv-k">{{ key }}</span>
							<span class="kv-v">{{ val }}</span>
						</div>
						<el-empty
							v-if="Object.keys(activeIncident.labels_json || {}).length === 0"
							:description="t('message.bubu.incidents.labels.empty')"
						/>
					</div>
					<div class="group-key-line">
						<span>{{ t('message.bubu.incidents.labels.groupKey') }}</span>
						<code class="mono">{{ activeIncident.group_key }}</code>
					</div>
				</el-tab-pane>

				<el-tab-pane
					:label="
						incidentWarRoom?.status === 'active'
							? t('message.bubu.incidents.tabs.warroomActive')
							: incidentWarRoom
								? t('message.bubu.incidents.tabs.warroomArchived')
								: t('message.bubu.incidents.tabs.warroom')
					"
					name="warroom"
				>
					<IncidentWarroomTab
						:warroom-channel-id="warroomChannelId"
						:warroom-cmd-input="warroomCmdInput"
						:incident-war-room="incidentWarRoom"
						:card-receipts="incidentCardReceipts"
						:can-handle="canHandle"
						:warroom-eligible-channels="warroomEligibleChannels"
						:warroom-channel-option-label="warroomChannelOptionLabel"
						:warroom-creating="warroomCreating"
						:warroom-notifying="warroomNotifying"
						:card-syncing="cardSyncing"
						:warroom-cmd-sending="warroomCmdSending"
						:warroom-last-reply="warroomLastReply"
						:format-time="formatTime"
						:is-war-room-unbound="isWarRoomUnbound"
						@update:warroom-channel-id="(v) => emit('update:warroomChannelId', v)"
						@update:warroom-cmd-input="(v) => emit('update:warroomCmdInput', v)"
						@create="emit('warroom-create')"
						@recover="(m) => emit('warroom-recover', m)"
						@notify="emit('warroom-notify')"
						@sync-cards="emit('warroom-sync-cards')"
						@send-cmd="(c) => emit('warroom-send-cmd', c)"
						@archive="emit('warroom-archive')"
					/>
				</el-tab-pane>
			</el-tabs>
		</div>
	</div>
</template>

<style scoped lang="scss">
.detail-header {
	border-bottom: 1px solid var(--ah-border, #e5e7eb);
	padding-bottom: 14px;
	margin-bottom: 12px;
}
.detail-head-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	flex-wrap: wrap;
	gap: 8px;
	margin-bottom: 8px;
}
.detail-actions {
	display: flex;
	align-items: center;
	flex-wrap: wrap;
	gap: 8px;
}
.detail-title-row {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
	margin: 4px 0 6px;
}
.detail-title {
	margin: 0;
	font-size: 17px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	line-height: 1.4;
	&.is-editable {
		cursor: text;
		&:hover {
			color: var(--ah-tint-info-fg, #1d4ed8);
		}
	}
}
.detail-desc {
	margin: 0 0 10px;
	font-size: 13px;
	color: var(--ah-ink-secondary, #4b5563);
	white-space: pre-wrap;
}
.metric-grid {
	display: grid;
	grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
	gap: 10px;
}
.metric-box {
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 8px 10px;
	display: flex;
	flex-direction: column;
	gap: 4px;
}
.metric-label {
	font-size: 11px;
	color: var(--ah-ink-muted, #64748b);
}
.metric-val {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.kv-grid {
	display: flex;
	flex-wrap: wrap;
	gap: 8px;
	margin-bottom: 14px;
}
.kv-chip {
	display: inline-flex;
	border: 1px solid var(--ah-border-strong, #d1d5db);
	border-radius: 6px;
	overflow: hidden;
	font-size: 12px;
}
.kv-k {
	background: var(--ah-surface-subtle, #f3f4f6);
	color: var(--ah-ink-secondary, #374151);
	padding: 3px 8px;
	font-weight: 600;
}
.kv-v {
	background: var(--ah-surface, #ffffff);
	color: var(--ah-ink-strong, #111827);
	padding: 3px 8px;
}
.group-key-line {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	display: flex;
	align-items: center;
	gap: 8px;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.insight-banner {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
	margin-top: 12px;
}
.insight-chip {
	display: inline-flex;
	align-items: center;
	gap: 4px;
	padding: 6px 12px;
	border-radius: 8px;
	font-size: 12.5px;
	cursor: pointer;
	border: 1px solid transparent;
	transition: all 0.15s;
	text-align: left;
}
.insight-chip.chip-change {
	background: var(--ah-tint-orange-bg, #fff7ed);
	border-color: var(--ah-tint-orange-border, #fed7aa);
	color: var(--ah-tint-orange-fg, #9a3412);
}
.insight-chip.chip-change:hover {
	background: var(--ah-tint-orange-pill, #ffedd5);
}
.insight-chip.chip-similar {
	background: var(--ah-tint-info-bg, #eff6ff);
	border-color: var(--ah-tint-info-border, #bfdbfe);
	color: var(--ah-tint-info-fg, #1e40af);
}
.insight-chip.chip-similar:hover {
	background: var(--ah-tint-info-pill, #dbeafe);
}
.chip-warroom {
	background: var(--ah-tint-danger-bg, #fef2f2) !important;
	border-color: var(--ah-tint-danger-border, #fecaca) !important;
	color: var(--ah-tint-danger-fg, #991b1b) !important;
	&:hover {
		background: var(--ah-tint-danger-pill, #fee2e2) !important;
	}
}
.insight-sub {
	font-size: 12px;
	opacity: 0.85;
	max-width: 280px;
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
</style>
