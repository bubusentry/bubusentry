<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	statusPageApi,
	type StatusDeliveryItem,
	type StatusNoticeItem,
} from '/@/api/bubusentry/statuspage';
import { useWorkspaceStore } from '/@/stores/workspace';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';

const props = defineProps<{
	canHandle: boolean;
	getPageScopeGen: () => number;
}>();

const emit = defineEmits<{
	(e: 'refresh-notices'): void;
}>();

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();

const deliveryDrawerVisible = ref(false);
const activeDeliveryNotice = ref<StatusNoticeItem | null>(null);
const deliveries = ref<StatusDeliveryItem[]>([]);
const deliveryLoading = ref(false);
const deliveryStatusFilter = ref<string>('');
const deliveryPagination = reactive({ page: 1, pageSize: 20, total: 0 });
const resolvingDeliveryId = ref<number | null>(null);
let deliveryReqGen = 0;

function subscriberChannelLabel(channelType: string): string {
	return channelType === 'email'
		? t('message.bubu.statuspage.subTypeEmail')
		: t('message.bubu.statuspage.subTypeWebhook');
}

function resolveDeliveryStatusLabel(status: string, fallback?: string): string {
	const map: Record<string, string> = {
		unknown: t('message.bubu.domain.deliveryStatus.unknown'),
		failed: t('message.bubu.domain.deliveryStatus.failed'),
		pending: t('message.bubu.domain.deliveryStatus.pending'),
		sending: t('message.bubu.statuspage.deliveryStatusSending'),
		success: t('message.bubu.domain.deliveryStatus.success'),
		skipped: t('message.bubu.domain.deliveryStatus.skipped'),
	};
	return map[status] || fallback || status;
}

function deliveryStatusTagType(st: string): 'success' | 'warning' | 'danger' | 'info' {
	if (st === 'success') return 'success';
	if (st === 'unknown' || st === 'sending' || st === 'pending') return 'warning';
	if (st === 'failed') return 'danger';
	return 'info';
}

function canReconcileDelivery(row: StatusDeliveryItem): boolean {
	if (row.status === 'unknown' || row.status === 'failed') return true;
	if (row.status === 'sending') {
		if (!row.lease_expires_at) return true;
		return new Date(row.lease_expires_at).getTime() <= Date.now();
	}
	return false;
}

async function fetchDeliveries() {
	if (!activeDeliveryNotice.value) return;
	const noticeId = activeDeliveryNotice.value.id;
	const reqWsId = workspaceStore.activeWorkspaceId;
	deliveryReqGen += 1;
	const myGen = deliveryReqGen;
	deliveryLoading.value = true;
	try {
		const res = await statusPageApi.listNoticeDeliveries(noticeId, {
			page: deliveryPagination.page,
			page_size: deliveryPagination.pageSize,
			delivery_status: deliveryStatusFilter.value || undefined,
		});
		if (
			myGen !== deliveryReqGen ||
			reqWsId !== workspaceStore.activeWorkspaceId ||
			activeDeliveryNotice.value?.id !== noticeId
		) {
			return;
		}
		deliveries.value = res.results || [];
		deliveryPagination.total = res.count || 0;
	} finally {
		if (myGen === deliveryReqGen) deliveryLoading.value = false;
	}
}

function open(n: StatusNoticeItem) {
	activeDeliveryNotice.value = n;
	deliveryStatusFilter.value = (n.delivery_summary?.unknown || 0) > 0 ? 'unknown' : '';
	deliveryPagination.page = 1;
	deliveries.value = [];
	deliveryPagination.total = 0;
	deliveryDrawerVisible.value = true;
	fetchDeliveries();
}

function reset() {
	deliveryReqGen += 1;
	deliveryDrawerVisible.value = false;
	activeDeliveryNotice.value = null;
	deliveries.value = [];
	deliveryPagination.total = 0;
}

async function handleResolveDelivery(row: StatusDeliveryItem, action: 'confirm_sent' | 'mark_failed' | 'retry') {
	if (!activeDeliveryNotice.value || !props.canHandle) return;
	const snapWsId = workspaceStore.activeWorkspaceId;
	const snapScopeGen = props.getPageScopeGen();
	const snapNoticeId = activeDeliveryNotice.value.id;
	const snapDeliveryId = row.id;
	const snapRevision = typeof row.revision === 'number' ? row.revision : undefined;
	const labelMap = {
		confirm_sent: t('message.bubu.statuspage.reconcileConfirmSent'),
		mark_failed: t('message.bubu.statuspage.reconcileMarkFailedFull'),
		retry: t('message.bubu.statuspage.reconcileRetryFull'),
	};
	await ElMessageBox.confirm(
		t('message.bubu.statuspage.reconcileConfirmMsg', {
			target: row.subscriber_target,
			version: row.publish_version,
			action: labelMap[action],
		}),
		t('message.bubu.statuspage.reconcileConfirmTitle'),
		{ type: 'warning' }
	);
	if (
		snapWsId !== workspaceStore.activeWorkspaceId ||
		snapScopeGen !== props.getPageScopeGen() ||
		activeDeliveryNotice.value?.id !== snapNoticeId
	) {
		ElMessage.warning(t('message.bubu.statuspage.reconcileScopeChanged'));
		return;
	}
	resolvingDeliveryId.value = snapDeliveryId;
	try {
		const res = await statusPageApi.resolveNoticeDelivery(snapNoticeId, {
			delivery_id: snapDeliveryId,
			action,
			expected_revision: snapRevision,
		});
		if (action === 'retry' && res.enqueued === false) {
			ElMessage.warning(res.message || t('message.bubu.statuspage.reconcileRetryPending'));
		} else {
			ElMessage.success(res.message || t('message.bubu.statuspage.reconcileUpdated'));
		}
		await fetchDeliveries();
		emit('refresh-notices');
	} catch (err: any) {
		if (err?.response?.status === 409) {
			ElMessage.warning(err?.response?.data?.detail || t('message.bubu.statuspage.reconcileConflict'));
			await fetchDeliveries();
			emit('refresh-notices');
		} else {
			throw err;
		}
	} finally {
		resolvingDeliveryId.value = null;
	}
}

defineExpose({ open, reset });
</script>

<template>
	<el-drawer
		v-model="deliveryDrawerVisible"
		:title="
			activeDeliveryNotice
				? t('message.bubu.statuspage.deliveryDrawerTitleWithNotice', { title: activeDeliveryNotice.title })
				: t('message.bubu.statuspage.deliveryDrawerTitle')
		"
		size="780px"
	>
		<div style="display: flex; gap: 8px; align-items: center; margin-bottom: 12px; flex-wrap: wrap">
			<el-select
				v-model="deliveryStatusFilter"
				clearable
				size="small"
				:placeholder="t('message.bubu.statuspage.deliveryFilterPlaceholder')"
				style="width: 220px"
				@change="
					() => {
						deliveryPagination.page = 1;
						fetchDeliveries();
					}
				"
			>
				<el-option :label="t('message.bubu.statuspage.deliveryOptUnknown')" value="unknown" />
				<el-option :label="t('message.bubu.statuspage.deliveryOptFailed')" value="failed" />
				<el-option :label="t('message.bubu.statuspage.deliveryOptPending')" value="pending" />
				<el-option :label="t('message.bubu.statuspage.deliveryOptSending')" value="sending" />
				<el-option :label="t('message.bubu.statuspage.deliveryOptSuccess')" value="success" />
				<el-option :label="t('message.bubu.statuspage.deliveryOptSkipped')" value="skipped" />
			</el-select>
			<el-button size="small" @click="fetchDeliveries">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
			<span v-if="!canHandle" style="font-size: 12px; color: var(--ah-ink-muted, #64748b)">
				{{ t('message.bubu.statuspage.deliveryReadonlyHint') }}
			</span>
		</div>

		<el-table :data="deliveries" v-loading="deliveryLoading" border size="small" stripe>
			<el-table-column :label="t('message.bubu.statuspage.colVersion')" width="72" align="center">
				<template #default="{ row }">v{{ row.publish_version }}</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.statuspage.colMethod')" width="90">
				<template #default="{ row }">
					{{ subscriberChannelLabel(row.subscriber_type) }}
				</template>
			</el-table-column>
			<el-table-column prop="subscriber_target" :label="t('message.bubu.statuspage.colTarget')" min-width="200" show-overflow-tooltip />
			<el-table-column :label="t('message.bubu.statuspage.colStatus')" width="142">
				<template #default="{ row }">
					<div style="display: flex; flex-direction: column; gap: 4px; align-items: flex-start">
						<el-tag size="small" :type="deliveryStatusTagType(row.status)">
							{{ resolveDeliveryStatusLabel(row.status, row.status_label) }}
						</el-tag>
						<el-tag v-if="row.auto_retry_disabled" size="small" type="info" effect="plain">
							{{ t('message.bubu.statuspage.autoRetryStoppedTag') }}
						</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column prop="attempt_count" :label="t('message.bubu.statuspage.colAttempts')" width="72" align="center" />
			<el-table-column prop="error_msg" :label="t('message.bubu.statuspage.colError')" min-width="150" show-overflow-tooltip />
			<el-table-column v-if="canHandle" :label="t('message.bubu.statuspage.colReconcile')" width="230" fixed="right">
				<template #default="{ row }">
					<template v-if="canReconcileDelivery(row)">
						<el-button
							link
							type="success"
							size="small"
							:loading="resolvingDeliveryId === row.id"
							@click="handleResolveDelivery(row, 'confirm_sent')"
						>
							{{ t('message.bubu.statuspage.reconcileConfirmSent') }}
						</el-button>
						<el-button
							link
							type="warning"
							size="small"
							:loading="resolvingDeliveryId === row.id"
							@click="handleResolveDelivery(row, 'mark_failed')"
						>
							{{ t('message.bubu.statuspage.reconcileMarkFailed') }}
						</el-button>
						<el-button
							link
							type="primary"
							size="small"
							:loading="resolvingDeliveryId === row.id"
							@click="handleResolveDelivery(row, 'retry')"
						>
							{{ t('message.bubu.statuspage.reconcileRetry') }}
						</el-button>
					</template>
					<span v-else style="font-size: 12px; color: #94a3b8">-</span>
				</template>
			</el-table-column>
		</el-table>

		<PaginationBar
			v-model:page="deliveryPagination.page"
			v-model:page-size="deliveryPagination.pageSize"
			:total="deliveryPagination.total"
			@change="fetchDeliveries"
		/>
	</el-drawer>
</template>
