<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import {
	openplatformApi,
	type OutboundAuditCounts,
	type OutboundAuditItem,
	type OutboundDeliveryItem,
} from '/@/api/bubusentry/openplatform';
import MarkdownView from '/@/components/bubusentry/MarkdownView.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { formatDateTime } from '/@/utils/bubusentryFormat';

defineProps<{
	eventLabelMap: Record<string, string>;
	canConfigure: boolean;
}>();

const emit = defineEmits<{
	(e: 'update:total', total: number): void;
	(e: 'refresh-connectors'): void;
}>();

const { t } = useI18n();
const router = useRouter();

const delLoading = ref(false);
const auditRows = ref<OutboundAuditItem[]>([]);
const auditTotal = ref(0);
const auditCounts = reactive<OutboundAuditCounts>({
	total: 0,
	connector: 0,
	ai_model: 0,
	failed: 0,
});
const delPage = ref(1);
const delPageSize = ref(20);
const auditPreset = ref<'all' | 'connector' | 'ai_model' | 'failed'>('all');
const delFilters = reactive({
	status: '',
	search: '',
});
const deliveryDrawerVisible = ref(false);
const activeAuditItem = ref<OutboundAuditItem | null>(null);
const replayingUid = ref<string | null>(null);

const formatTime = (val?: string | null) => formatDateTime(val);

function auditCategoryLabel(item: OutboundAuditItem): string {
	if (item.category === 'connector') return t('message.bubu.openplatform.auditCatConnector');
	if (item.category === 'ai_model') return t('message.bubu.openplatform.auditCatAiModel');
	return item.category_label || item.category;
}

function auditStatusLabel(item: OutboundAuditItem): string {
	const map: Record<string, string> = {
		succeeded: t('message.bubu.openplatform.auditStatusSucceeded'),
		accepted: t('message.bubu.openplatform.auditStatusAccepted'),
		failed: t('message.bubu.openplatform.auditStatusFailed'),
		unknown: t('message.bubu.openplatform.auditStatusUnknown'),
		pending: t('message.bubu.openplatform.auditStatusPending'),
		skipped: t('message.bubu.openplatform.auditStatusSkipped'),
	};
	return map[item.status] || item.status_label || item.status;
}

function wrapDeliveryAsAudit(del: OutboundDeliveryItem): OutboundAuditItem {
	const normStatus =
		del.status === 'success'
			? 'succeeded'
			: del.status === 'accepted'
				? 'accepted'
				: del.status === 'failed'
					? 'failed'
					: del.status === 'unknown'
						? 'unknown'
						: del.status === 'skipped'
							? 'skipped'
							: 'pending';
	const statusLabel =
		del.status_label ||
		(del.status === 'success'
			? t('message.bubu.openplatform.auditStatusSucceeded')
			: del.status === 'accepted'
				? t('message.bubu.openplatform.auditStatusAccepted')
				: del.status === 'failed'
					? t('message.bubu.openplatform.auditStatusFailed')
					: del.status === 'unknown'
						? t('message.bubu.openplatform.auditStatusUnknown')
						: del.status === 'skipped'
							? t('message.bubu.openplatform.auditStatusSkipped')
							: t('message.bubu.openplatform.auditStatusPending'));
	return {
		uid: `connector:${del.id}`,
		category: 'connector',
		category_label: t('message.bubu.openplatform.auditCatConnector'),
		source_id: del.id,
		target_name: del.connector_name || t('message.bubu.openplatform.auditDefaultConnectorName'),
		target_sub: del.target_url || del.plugin_type,
		event_label: del.event_type,
		status: normStatus,
		raw_status: del.status,
		status_label: statusLabel,
		http_status: del.http_status,
		latency_ms: del.latency_ms,
		attempt_count: del.attempt_count,
		redacted_count: 0,
		used_fallback: false,
		total_tokens: null,
		adopted: false,
		alert_id: del.resource_type === 'alert' ? del.resource_id : null,
		incident_id: del.resource_type === 'incident' ? del.resource_id : null,
		incident_no: '',
		external_ref: del.external_ref || '',
		actor_name: 'system',
		error_msg: del.error_msg || '',
		summary: del.external_ref || del.target_url || del.event_type,
		detail: {
			event_id: del.event_id,
			event_type: del.event_type,
			target_url: del.target_url,
			http_status: del.http_status,
			external_ref: del.external_ref,
			external_url: del.external_url,
			request_headers: del.request_headers,
			request_body: del.request_body,
			response_body: del.response_body,
			error_msg: del.error_msg,
		},
		created_at: del.created_at,
	};
}

async function fetchDeliveries(resetPage = false) {
	if (resetPage) delPage.value = 1;
	delLoading.value = true;
	try {
		const params: Record<string, any> = { page: delPage.value, page_size: delPageSize.value };
		if (auditPreset.value === 'connector' || auditPreset.value === 'ai_model') {
			params.category = auditPreset.value;
		}
		if (auditPreset.value === 'failed') {
			params.status = 'failed';
		} else if (delFilters.status) {
			params.status = delFilters.status;
		}
		if (delFilters.search.trim()) params.search = delFilters.search.trim();
		const res = await openplatformApi.listOutboundAudit(params);
		auditRows.value = res.results || [];
		auditTotal.value = res.count || 0;
		if (res.counts) Object.assign(auditCounts, res.counts);
		emit('update:total', auditCounts.total);
	} finally {
		delLoading.value = false;
	}
}

function selectAuditPreset(preset: 'all' | 'connector' | 'ai_model' | 'failed') {
	auditPreset.value = preset;
	if (preset === 'failed') delFilters.status = 'failed';
	else if (delFilters.status === 'failed' && preset !== 'all') delFilters.status = '';
	fetchDeliveries(true);
}

function resetAuditFilters() {
	auditPreset.value = 'all';
	delFilters.status = '';
	delFilters.search = '';
	fetchDeliveries(true);
}

function filterByConnector(connectorName: string) {
	auditPreset.value = 'connector';
	delFilters.status = '';
	delFilters.search = connectorName;
	fetchDeliveries(true);
}

function openAuditDetail(row: OutboundAuditItem) {
	activeAuditItem.value = row;
	deliveryDrawerVisible.value = true;
}

function showDeliveryAudit(del: OutboundDeliveryItem) {
	activeAuditItem.value = wrapDeliveryAsAudit(del);
	deliveryDrawerVisible.value = true;
}

async function handleReplayAudit(row: OutboundAuditItem) {
	if (row.category !== 'connector') return;
	replayingUid.value = row.uid;
	try {
		const replayed = await openplatformApi.replayDelivery(row.source_id);
		activeAuditItem.value = wrapDeliveryAsAudit(replayed);
		deliveryDrawerVisible.value = true;
		if (replayed.status === 'success') {
			ElMessage.success(
				t('message.bubu.openplatform.replaySuccess', {
					status: replayed.http_status,
					ms: replayed.latency_ms,
				})
			);
		} else {
			ElMessage.error(
				t('message.bubu.openplatform.replayFailed', {
					reason: replayed.error_msg || `HTTP ${replayed.http_status}`,
				})
			);
		}
		await fetchDeliveries();
		emit('refresh-connectors');
	} finally {
		replayingUid.value = null;
	}
}

defineExpose({ fetchDeliveries, filterByConnector, showDeliveryAudit });
</script>

<template>
	<div>
		<div class="audit-kpi-strip">
			<button type="button" class="audit-kpi-pill" :class="{ active: auditPreset === 'all' }" @click="selectAuditPreset('all')">
				<span class="audit-kpi-label">{{ t('message.bubu.openplatform.kpiAllOutbound') }}</span>
				<span class="audit-kpi-val mono">{{ auditCounts.total }}</span>
			</button>
			<button type="button" class="audit-kpi-pill" :class="{ active: auditPreset === 'connector' }" @click="selectAuditPreset('connector')">
				<span class="audit-kpi-label">{{ t('message.bubu.openplatform.kpiConnector') }}</span>
				<span class="audit-kpi-val mono">{{ auditCounts.connector }}</span>
			</button>
			<button type="button" class="audit-kpi-pill is-ai" :class="{ active: auditPreset === 'ai_model' }" @click="selectAuditPreset('ai_model')">
				<span class="audit-kpi-label">{{ t('message.bubu.openplatform.kpiAiModel') }}</span>
				<span class="audit-kpi-val mono">{{ auditCounts.ai_model }}</span>
			</button>
			<button type="button" class="audit-kpi-pill is-fail" :class="{ active: auditPreset === 'failed' }" @click="selectAuditPreset('failed')">
				<span class="audit-kpi-label">{{ t('message.bubu.openplatform.kpiFailed') }}</span>
				<span class="audit-kpi-val mono">{{ auditCounts.failed }}</span>
			</button>
		</div>

		<div class="filter-strip">
			<el-select
				v-model="delFilters.status"
				clearable
				:placeholder="t('message.bubu.openplatform.filterStatusPlaceholder')"
				size="small"
				style="width: 145px"
				@change="fetchDeliveries(true)"
			>
				<el-option :label="t('message.bubu.openplatform.auditStatusSucceeded')" value="succeeded" />
				<el-option :label="t('message.bubu.openplatform.auditStatusAccepted')" value="accepted" />
				<el-option :label="t('message.bubu.openplatform.auditStatusFailed')" value="failed" />
				<el-option :label="t('message.bubu.openplatform.auditStatusUnknown')" value="unknown" />
				<el-option :label="t('message.bubu.openplatform.auditStatusPending')" value="pending" />
				<el-option :label="t('message.bubu.openplatform.auditStatusSkipped')" value="skipped" />
			</el-select>
			<TableSearchInput
				v-model="delFilters.search"
				size="small"
				:placeholder="t('message.bubu.openplatform.auditSearchPlaceholder')"
				width="300px"
				@search="fetchDeliveries(true)"
			/>
			<el-button size="small" type="primary" @click="fetchDeliveries(true)">{{ t('message.bubu.domain.actions.search') }}</el-button>
			<el-button size="small" @click="resetAuditFilters">{{ t('message.bubu.domain.actions.reset') }}</el-button>
			<span class="section-sub" style="margin-left: auto">
				{{ t('message.bubu.openplatform.auditScopeHint') }}
			</span>
		</div>

		<el-table
			:data="auditRows"
			v-loading="delLoading"
			border
			size="small"
			row-class-name="dblclick-row"
			@row-dblclick="openAuditDetail"
		>
			<el-table-column :label="t('message.bubu.openplatform.colTime')" width="172">
				<template #default="{ row }">
					<span class="mono">{{ formatTime(row.created_at) }}</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.openplatform.colOutboundType')" width="124" align="center">
				<template #default="{ row }">
					<el-tag
						size="small"
						:type="row.category === 'ai_model' ? 'primary' : row.category === 'connector' ? 'warning' : 'info'"
						effect="light"
					>
						{{ auditCategoryLabel(row) }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.openplatform.colTargetModel')" min-width="180">
				<template #default="{ row }">
					<div style="font-weight: 600; color: var(--ah-ink-strong, #111827)">{{ row.target_name }}</div>
					<div class="mono" style="font-size: 11.5px; color: var(--ah-ink-muted, #6b7280); overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
						{{ row.target_sub || '—' }}
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.openplatform.colEventResource')" min-width="175">
				<template #default="{ row }">
					<div>{{ eventLabelMap[row.event_label] || row.event_label }}</div>
					<div style="display: flex; gap: 6px; margin-top: 2px; flex-wrap: wrap">
						<el-button
							v-if="row.incident_id"
							link
							type="primary"
							size="small"
							style="padding: 0; font-size: 11.5px"
							@click.stop="router.push({ path: '/bubusentry/incidents', query: { incident_id: String(row.incident_id) } })"
						>
							{{ row.incident_no || t('message.bubu.openplatform.incidentLinkFallback', { id: row.incident_id }) }} ↗
						</el-button>
						<el-button
							v-if="row.alert_id"
							link
							type="info"
							size="small"
							style="padding: 0; font-size: 11.5px"
							@click.stop="router.push({ path: '/bubusentry/alerts', query: { alert_id: String(row.alert_id) } })"
						>
							{{ t('message.bubu.openplatform.alertLinkLabel', { id: row.alert_id }) }} ↗
						</el-button>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.openplatform.colStatusCompliance')" width="165">
				<template #default="{ row }">
					<div style="display: flex; align-items: center; gap: 4px; flex-wrap: wrap">
						<el-tag
							size="small"
							:type="
								row.status === 'succeeded'
									? 'success'
									: row.status === 'accepted'
										? 'primary'
										: row.status === 'failed'
											? 'danger'
											: row.status === 'unknown'
												? 'warning'
												: 'info'
							"
						>
							{{ auditStatusLabel(row) }}
						</el-tag>
						<el-tag v-if="row.redacted_count > 0" size="small" type="success" effect="plain">
							{{ t('message.bubu.openplatform.tagRedacted', { count: row.redacted_count }) }}
						</el-tag>
						<el-tag v-if="row.used_fallback" size="small" type="warning" effect="plain">
							{{ t('message.bubu.openplatform.tagFallback') }}
						</el-tag>
						<el-tag v-if="row.adopted" size="small" type="success" effect="dark">
							✓ {{ t('message.bubu.openplatform.tagAdopted') }}
						</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.openplatform.colLatencyMetric')" width="130" align="center">
				<template #default="{ row }">
					<div class="mono">
						<span v-if="row.http_status">HTTP {{ row.http_status }}</span>
						<span v-else-if="row.total_tokens">{{ row.total_tokens }} tok</span>
						<span v-else>—</span>
					</div>
					<div v-if="row.latency_ms !== null" class="mono" style="font-size: 11px; color: var(--ah-ink-muted, #6b7280)">
						{{ row.latency_ms }}ms
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.openplatform.colSummaryError')" min-width="190" show-overflow-tooltip>
				<template #default="{ row }">
					<span v-if="row.error_msg" style="color: #dc2626">{{ row.error_msg }}</span>
					<span v-else style="color: var(--ah-ink-secondary, #4b5563)">{{ row.summary || '—' }}</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.openplatform.colActions')" width="145" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openAuditDetail(row)">{{ t('message.bubu.openplatform.btnAuditDetail') }}</el-button>
					<el-button
						v-if="canConfigure && row.category === 'connector'"
						link
						type="warning"
						:loading="replayingUid === row.uid"
						@click.stop="handleReplayAudit(row)"
					>
						{{ t('message.bubu.openplatform.btnReplay') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>
		<PaginationBar
			v-model:page="delPage"
			v-model:page-size="delPageSize"
			:total="auditTotal"
			@change="fetchDeliveries()"
		/>

		<el-drawer
			v-model="deliveryDrawerVisible"
			:title="
				activeAuditItem
					? t('message.bubu.openplatform.auditDrawerTitle', {
							category: auditCategoryLabel(activeAuditItem),
							id: activeAuditItem.source_id,
						})
					: t('message.bubu.openplatform.auditDrawerTitleFallback')
			"
			size="640px"
			destroy-on-close
		>
			<template v-if="activeAuditItem">
				<el-descriptions :column="2" border size="small" style="margin-bottom: 14px">
					<el-descriptions-item :label="t('message.bubu.openplatform.descOutboundType')">
						<el-tag
							size="small"
							:type="activeAuditItem.category === 'ai_model' ? 'primary' : activeAuditItem.category === 'connector' ? 'warning' : 'info'"
						>
							{{ auditCategoryLabel(activeAuditItem) }}
						</el-tag>
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.openplatform.descStatus')">
						<el-tag
							size="small"
							:type="
								activeAuditItem.status === 'succeeded'
									? 'success'
									: activeAuditItem.status === 'accepted'
										? 'primary'
										: activeAuditItem.status === 'failed'
											? 'danger'
											: activeAuditItem.status === 'unknown'
												? 'warning'
												: 'info'
							"
						>
							{{ auditStatusLabel(activeAuditItem) }}
							<template v-if="activeAuditItem.http_status"> (HTTP {{ activeAuditItem.http_status }})</template>
						</el-tag>
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.openplatform.descTarget')">{{ activeAuditItem.target_name }}</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.openplatform.descTriggeredAt')">
						<span class="mono">{{ formatTime(activeAuditItem.created_at) }}</span>
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.openplatform.descEventScene')">{{ eventLabelMap[activeAuditItem.event_label] || activeAuditItem.event_label }}</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.openplatform.descLatencyAttempt')">
						{{
							t('message.bubu.openplatform.attemptMeta', {
								ms: activeAuditItem.latency_ms ?? '-',
								count: activeAuditItem.attempt_count,
							})
						}}
						<span v-if="activeAuditItem.total_tokens" class="mono"> · {{ activeAuditItem.total_tokens }} tok</span>
					</el-descriptions-item>
					<el-descriptions-item
						v-if="activeAuditItem.category === 'ai_model'"
						:label="t('message.bubu.openplatform.descAiRedactionRoute')"
						:span="2"
					>
						<div style="display: flex; gap: 6px; flex-wrap: wrap">
							<el-tag size="small" :type="activeAuditItem.redacted_count > 0 ? 'success' : 'info'" effect="plain">
								{{ t('message.bubu.openplatform.tagAiRedactedCount', { count: activeAuditItem.redacted_count }) }}
							</el-tag>
							<el-tag v-if="activeAuditItem.used_fallback" size="small" type="warning">
								{{ t('message.bubu.openplatform.tagAiFallbackModel') }}
							</el-tag>
							<el-tag v-if="activeAuditItem.adopted" size="small" type="success" effect="dark">
								✓ {{ t('message.bubu.openplatform.tagAiAdopted') }}
							</el-tag>
							<span class="mono" style="color: var(--ah-ink-muted, #6b7280)">{{ activeAuditItem.target_sub }}</span>
						</div>
					</el-descriptions-item>
					<el-descriptions-item
						v-if="activeAuditItem.category === 'connector' && activeAuditItem.detail?.target_url"
						:label="t('message.bubu.openplatform.descTargetUrl')"
						:span="2"
					>
						<span class="mono" style="word-break: break-all">{{ activeAuditItem.detail.target_url }}</span>
					</el-descriptions-item>
					<el-descriptions-item v-if="activeAuditItem.error_msg" :label="t('message.bubu.openplatform.descErrorMsg')" :span="2">
						<span style="color: #dc2626">{{ activeAuditItem.error_msg }}</span>
					</el-descriptions-item>
				</el-descriptions>

				<template v-if="activeAuditItem.category === 'connector'">
					<div class="code-label">{{ t('message.bubu.openplatform.codeHeadersLabel') }}</div>
					<pre class="code-block mono">{{ JSON.stringify(activeAuditItem.detail?.request_headers || {}, null, 2) }}</pre>

					<div class="code-label">{{ t('message.bubu.openplatform.codePayloadLabel') }}</div>
					<pre class="code-block mono">{{ activeAuditItem.detail?.request_body || t('message.bubu.openplatform.emptyContent') }}</pre>

					<div class="code-label">{{ t('message.bubu.openplatform.codeResponseLabel') }}</div>
					<pre class="code-block mono">{{ activeAuditItem.detail?.response_body || t('message.bubu.openplatform.emptyContent') }}</pre>

					<div v-if="canConfigure" style="margin-top: 14px; display: flex; justify-content: flex-end">
						<el-button
							type="warning"
							:loading="replayingUid === activeAuditItem.uid"
							@click="handleReplayAudit(activeAuditItem)"
						>
							{{ t('message.bubu.openplatform.replayEventBtn') }}
						</el-button>
					</div>
				</template>

				<template v-else-if="activeAuditItem.category === 'ai_model'">
					<div style="display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px">
						<el-button
							v-if="activeAuditItem.incident_id"
							size="small"
							type="primary"
							plain
							@click="router.push({ path: '/bubusentry/incidents', query: { incident_id: String(activeAuditItem.incident_id) } })"
						>
							{{
								t('message.bubu.openplatform.gotoIncidentBtn', {
									ref: activeAuditItem.incident_no || `#${activeAuditItem.incident_id}`,
								})
							}}
						</el-button>
						<el-button
							v-if="activeAuditItem.alert_id"
							size="small"
							plain
							@click="router.push({ path: '/bubusentry/alerts', query: { alert_id: String(activeAuditItem.alert_id) } })"
						>
							{{ t('message.bubu.openplatform.gotoAlertBtn', { id: activeAuditItem.alert_id }) }}
						</el-button>
						<el-button size="small" plain @click="router.push('/bubusentry/aiops/runs')">
							{{ t('message.bubu.openplatform.gotoRunsBtn') }}
						</el-button>
					</div>

					<div class="code-label">{{ t('message.bubu.openplatform.codeAiContextLabel') }}</div>
					<pre class="code-block mono">{{ activeAuditItem.detail?.context_snapshot?.user_prompt || t('message.bubu.openplatform.emptySnapshot') }}</pre>

					<div class="code-label" style="margin-top: 12px">{{ t('message.bubu.openplatform.codeAiReportLabel') }}</div>
					<div v-if="activeAuditItem.detail?.output_markdown" class="ai-audit-md">
						<MarkdownView :content="activeAuditItem.detail.output_markdown" compact />
					</div>
					<div v-else class="code-block mono">{{ activeAuditItem.error_msg || t('message.bubu.openplatform.emptyOutput') }}</div>
				</template>
			</template>
		</el-drawer>
	</div>
</template>

<style scoped lang="scss">
.audit-kpi-strip {
	display: flex;
	gap: 10px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.audit-kpi-pill {
	display: flex;
	align-items: center;
	gap: 10px;
	padding: 7px 13px;
	border-radius: 9px;
	border: 1px solid var(--ah-border, #e2e8f0);
	background: var(--ah-surface, #ffffff);
	cursor: pointer;
	transition: all 0.15s;
	&:hover {
		border-color: var(--ah-tint-info-border, #93c5fd);
		background: var(--ah-surface-subtle, #f8fafc);
	}
	&.active {
		border-color: #2563eb;
		background: var(--ah-tint-info-bg, #eff6ff);
	}
	&.is-ai.active {
		border-color: #6d28d9;
		background: var(--ah-tint-purple-bg, #f5f3ff);
	}
	&.is-fail.active {
		border-color: #dc2626;
		background: var(--ah-tint-danger-bg, #fef2f2);
	}
}
.audit-kpi-label {
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #475569);
}
.audit-kpi-val {
	font-size: 15px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.ai-audit-md {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface, #ffffff);
}
.section-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.filter-strip {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.code-label {
	font-size: 12px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #374151);
	margin: 10px 0 4px;
}
.code-block {
	background: #0f172a;
	color: #e2e8f0;
	padding: 10px 12px;
	border-radius: 6px;
	font-size: 12px;
	max-height: 200px;
	overflow: auto;
	margin: 0;
	white-space: pre-wrap;
	word-break: break-all;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
