<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	notificationApi,
	type NotificationChannelItem,
	type NotificationLogItem,
} from '/@/api/bubusentry/oncall';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { deliveryStatusLabel } from '/@/utils/bubuDomainI18n';

defineProps<{
	channels: NotificationChannelItem[];
	canHandle: boolean;
}>();

const emit = defineEmits<{
	(e: 'logs-updated', total: number): void;
	(e: 'clear-action-focus'): void;
}>();

const { t } = useI18n();

const logs = ref<NotificationLogItem[]>([]);
const logsTotal = ref(0);
const logsPage = ref(1);
const logsPageSize = ref(20);
const logStatusFilter = ref('');
const logChannelFilter = ref<number | null>(null);
const logActionItemId = ref<number | null>(null);
const logActionTitle = ref('');
const logSearch = ref('');
const retryingId = ref<number | null>(null);

const LOG_STATUS_OPTIONS = ['success', 'accepted', 'unknown', 'skipped', 'failed', 'pending'] as const;
const LOG_STATUS_TAG_TYPE: Record<string, 'success' | 'primary' | 'warning' | 'danger' | 'info'> = {
	success: 'success',
	accepted: 'primary',
	unknown: 'warning',
	skipped: 'info',
	failed: 'danger',
	pending: 'info',
};

const verifyDialogVisible = ref(false);
const verifyingLog = ref<NotificationLogItem | null>(null);
const verifySubmitting = ref(false);
const verifyForm = reactive({
	outcome: 'delivered' as 'delivered' | 'failed',
	note: '',
	trigger_retry: false,
});

async function fetchLogs(resetPage = false) {
	if (resetPage) logsPage.value = 1;
	const params: Record<string, any> = { page: logsPage.value, page_size: logsPageSize.value };
	if (logStatusFilter.value) params.status = logStatusFilter.value;
	if (logChannelFilter.value) params.channel = logChannelFilter.value;
	if (logActionItemId.value) params.action_item_id = logActionItemId.value;
	if (logSearch.value.trim()) params.search = logSearch.value.trim();
	const res = await notificationApi.listLogs(params);
	logs.value = res.results || [];
	logsTotal.value = res.count || 0;
	emit('logs-updated', logsTotal.value);
}

function setDeepLinkFilters(opts: {
	channel?: number | null;
	actionItemId?: number | null;
	actionTitle?: string;
	search?: string;
}) {
	if ('channel' in opts) logChannelFilter.value = opts.channel ?? null;
	if ('actionItemId' in opts) logActionItemId.value = opts.actionItemId ?? null;
	if ('actionTitle' in opts) logActionTitle.value = opts.actionTitle ?? '';
	if ('search' in opts) logSearch.value = opts.search ?? '';
}

function clearActionFocus() {
	logActionItemId.value = null;
	logActionTitle.value = '';
	emit('clear-action-focus');
	fetchLogs(true);
}

async function handleRetryLog(row: NotificationLogItem) {
	retryingId.value = row.id;
	try {
		const res = await notificationApi.retryLog(row.id);
		ElMessage.info(
			t('message.bubu.notifications.retryResult', {
				status: deliveryStatusLabel(res.status) || res.status_label || res.status,
			})
		);
		await fetchLogs();
	} finally {
		retryingId.value = null;
	}
}

function openVerifyDialog(row: NotificationLogItem) {
	verifyingLog.value = row;
	verifyForm.outcome = row.status === 'failed' ? 'failed' : 'delivered';
	verifyForm.note = row.verification_note || '';
	verifyForm.trigger_retry = false;
	verifyDialogVisible.value = true;
}

async function submitVerifyLog() {
	if (!verifyingLog.value) return;
	verifySubmitting.value = true;
	try {
		const res = await notificationApi.verifyLog(verifyingLog.value.id, {
			outcome: verifyForm.outcome,
			note: verifyForm.note.trim(),
			trigger_retry: verifyForm.outcome === 'failed' && verifyForm.trigger_retry,
		});
		ElMessage.success(
			res.retried_log
				? t('message.bubu.notifications.verifyRetriedSuccess', {
						id: res.retried_log.id,
						status: deliveryStatusLabel(res.retried_log.status) || res.retried_log.status_label || res.retried_log.status,
					})
				: t('message.bubu.notifications.verifySuccess', {
						status: deliveryStatusLabel(res.log.status) || res.log.status_label || res.log.status,
					})
		);
		verifyDialogVisible.value = false;
		await fetchLogs();
	} finally {
		verifySubmitting.value = false;
	}
}

defineExpose({ fetchLogs, setDeepLinkFilters });
</script>

<template>
	<div>
		<el-alert
			v-if="logActionItemId"
			type="info"
			:closable="false"
			show-icon
			style="margin-bottom: 10px"
		>
			<template #title>
				<div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
					<span>
						{{ t('message.bubu.notifications.actionItemFocusPrefix') }}
						<b>#{{ logActionItemId }}</b>
						<template v-if="logActionTitle"> · {{ logActionTitle }}</template>
						{{ t('message.bubu.notifications.actionItemFocusSuffix') }}
					</span>
					<el-button size="small" link type="primary" @click="clearActionFocus">
						{{ t('message.bubu.notifications.clearFocusBtn') }}
					</el-button>
				</div>
			</template>
		</el-alert>

		<div class="log-toolbar">
			<TableSearchInput
				v-model="logSearch"
				:placeholder="t('message.bubu.notifications.logSearchPlaceholder')"
				width="280px"
				@search="fetchLogs(true)"
			/>
			<el-select
				v-model="logChannelFilter"
				clearable
				filterable
				:placeholder="t('message.bubu.notifications.logChannelPlaceholder')"
				style="width: 210px"
				@change="fetchLogs(true)"
			>
				<el-option v-for="ch in channels" :key="ch.id" :label="ch.name" :value="ch.id" />
			</el-select>
			<el-select
				v-model="logStatusFilter"
				clearable
				:placeholder="t('message.bubu.notifications.logStatusPlaceholder')"
				style="width: 170px"
				@change="fetchLogs(true)"
			>
				<el-option
					v-for="st in LOG_STATUS_OPTIONS"
					:key="st"
					:label="deliveryStatusLabel(st)"
					:value="st"
				/>
			</el-select>
			<el-button @click="fetchLogs()">{{ t('message.bubu.notifications.refreshLogsBtn') }}</el-button>
		</div>

		<el-card shadow="never" class="table-card">
			<el-table :data="logs" size="small" stripe>
				<el-table-column prop="incident_no" :label="t('message.bubu.notifications.colLogIncident')" width="145" />
				<el-table-column prop="channel_name" :label="t('message.bubu.notifications.colLogChannel')" width="150" />
				<el-table-column
					prop="recipient"
					:label="t('message.bubu.notifications.colLogRecipient')"
					width="160"
					show-overflow-tooltip
				/>
				<el-table-column :label="t('message.bubu.notifications.colLogStatus')" width="145">
					<template #default="{ row }">
						<el-tag
							size="small"
							:type="LOG_STATUS_TAG_TYPE[row.status] || 'info'"
							effect="light"
						>
							{{ deliveryStatusLabel(row.status) || row.status_label || row.status }}
						</el-tag>
						<div v-if="row.verified_by_name" style="font-size: 11px; color: #64748b; margin-top: 2px">
							{{ t('message.bubu.notifications.verifiedByLabel', { name: row.verified_by_name }) }}
						</div>
					</template>
				</el-table-column>
				<el-table-column
					prop="retry_count"
					:label="t('message.bubu.notifications.colLogRetryCount')"
					width="84"
					align="center"
				/>
				<el-table-column :label="t('message.bubu.notifications.colLogResponse')" min-width="240" show-overflow-tooltip>
					<template #default="{ row }">
						<span v-if="row.external_message_id" style="font-family: monospace; color: #475569; margin-right: 6px">
							[{{ row.external_message_id }}]
						</span>
						<span>{{ row.response_body || '-' }}</span>
					</template>
				</el-table-column>
				<el-table-column v-if="canHandle" :label="t('message.bubu.notifications.colActions')" width="130">
					<template #default="{ row }">
						<el-button
							v-if="row.can_verify"
							link
							type="primary"
							@click="openVerifyDialog(row)"
						>
							{{ t('message.bubu.notifications.verifyBtn') }}
						</el-button>
						<el-button
							v-if="row.status === 'failed'"
							link
							type="warning"
							:loading="retryingId === row.id"
							@click="handleRetryLog(row)"
						>
							{{ t('message.bubu.domain.actions.retry') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				v-model:page="logsPage"
				v-model:page-size="logsPageSize"
				:total="logsTotal"
				@change="fetchLogs()"
			/>
		</el-card>

		<el-dialog v-model="verifyDialogVisible" :title="t('message.bubu.notifications.verifyDialogTitle')" width="520px">
			<template v-if="verifyingLog">
				<el-descriptions :column="1" size="small" border style="margin-bottom: 12px">
					<el-descriptions-item :label="t('message.bubu.notifications.verifyLogChannelLabel')">
						#{{ verifyingLog.id }} · {{ verifyingLog.channel_name }} ({{ verifyingLog.channel_type }})
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.notifications.verifyCurrentStatusLabel')">
						{{ deliveryStatusLabel(verifyingLog.status) || verifyingLog.status_label || verifyingLog.status }}
					</el-descriptions-item>
					<el-descriptions-item
						v-if="verifyingLog.external_message_id"
						:label="t('message.bubu.notifications.verifyExternalIdLabel')"
					>
						<code>{{ verifyingLog.external_message_id }}</code>
					</el-descriptions-item>
					<el-descriptions-item :label="t('message.bubu.notifications.verifyEvidenceLabel')">
						<div style="word-break: break-all; font-size: 12px">
							{{ verifyingLog.response_body || t('message.bubu.notifications.verifyNoResponseBody') }}
						</div>
					</el-descriptions-item>
				</el-descriptions>

				<el-form label-position="top">
					<el-form-item :label="t('message.bubu.notifications.verifyOutcomeLabel')">
						<el-radio-group v-model="verifyForm.outcome">
							<el-radio value="delivered">{{ t('message.bubu.notifications.verifyOutcomeDelivered') }}</el-radio>
							<el-radio value="failed">{{ t('message.bubu.notifications.verifyOutcomeFailed') }}</el-radio>
						</el-radio-group>
					</el-form-item>
					<el-form-item v-if="verifyForm.outcome === 'failed'">
						<el-checkbox v-model="verifyForm.trigger_retry">
							{{ t('message.bubu.notifications.verifyTriggerRetry') }}
						</el-checkbox>
					</el-form-item>
					<el-form-item :label="t('message.bubu.notifications.verifyNoteLabel')">
						<el-input
							v-model="verifyForm.note"
							type="textarea"
							:rows="2"
							:placeholder="t('message.bubu.notifications.verifyNotePlaceholder')"
						/>
						<div class="field-help">{{ t('message.bubu.notifications.verifyNoteHelp') }}</div>
					</el-form-item>
				</el-form>
			</template>
			<template #footer>
				<el-button @click="verifyDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="verifySubmitting" @click="submitVerifyLog">
					{{ t('message.bubu.notifications.verifySubmitBtn') }}
				</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.table-card {
	border-radius: 12px;
}
.log-toolbar {
	display: flex;
	gap: 10px;
	margin-bottom: 10px;
}
.field-help {
	font-size: 11.5px;
	color: #71717a;
	line-height: 1.45;
	margin-top: 4px;
}
</style>
