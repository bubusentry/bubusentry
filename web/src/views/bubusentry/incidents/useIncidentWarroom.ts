import { computed, ref, type Ref } from 'vue';
import { ElMessage } from 'element-plus';
import {
	incidentApi,
	type IncidentCardReceiptItem,
	type IncidentItem,
	type IncidentWarRoomItem,
} from '/@/api/bubusentry/incident';
import type { NotificationChannelItem } from '/@/api/bubusentry/oncall';

export function hasChannelCapability(c: NotificationChannelItem, cap: string): boolean {
	return Array.isArray(c.plugin_capabilities) && c.plugin_capabilities.includes(cap);
}

export function isWarRoomUnbound(warroom: IncidentWarRoomItem | null | undefined) {
	if (!warroom || !warroom.channel) return false;
	return String(warroom.chat_id || '').trim().startsWith('wr_');
}

export function buildWarRoomRecoveryPayload(
	warroom: IncidentWarRoomItem | null | undefined,
	mode: 'retry_create_group' | 'fallback_to_bound_chat'
) {
	return {
		channel_id: warroom?.channel ?? null,
		retry_create_group: mode === 'retry_create_group',
		fallback_to_bound_chat: mode === 'fallback_to_bound_chat',
	};
}

export function useIncidentWarroom(deps: {
	t: (key: string, params?: Record<string, any>) => string;
	activeIncident: Ref<IncidentItem | null>;
	incidentWarRoom: Ref<IncidentWarRoomItem | null>;
	incidentCardReceipts: Ref<IncidentCardReceiptItem[]>;
	imChannels: Ref<NotificationChannelItem[]>;
	loadDetail: (incidentId: number) => Promise<void>;
	fetchIncidents: (silent?: boolean, append?: boolean) => Promise<void>;
}) {
	const {
		t,
		activeIncident,
		incidentWarRoom,
		incidentCardReceipts,
		imChannels,
		loadDetail,
		fetchIncidents,
	} = deps;

	const warroomCreating = ref(false);
	const warroomNotifying = ref(false);
	const cardSyncing = ref(false);
	const warroomChannelId = ref<number | null>(null);
	const warroomCmdInput = ref('');
	const warroomCmdSending = ref(false);
	const warroomLastReply = ref('');

	const warroomEligibleChannels = computed(() =>
		imChannels.value.filter((c) => c.is_active && hasChannelCapability(c, 'warroom'))
	);

	function warroomChannelOptionLabel(c: NotificationChannelItem) {
		const cap = hasChannelCapability(c, 'warroom_create_group')
			? t('message.bubu.incidents.warroom.channelCapCreateGroup')
			: t('message.bubu.incidents.warroom.channelCapBoundChat');
		return `${c.name} (${c.channel_type} · ${cap})`;
	}

	async function handleRecoverWarRoom(mode: 'retry_create_group' | 'fallback_to_bound_chat') {
		if (!activeIncident.value || !incidentWarRoom.value) return;
		warroomCreating.value = true;
		try {
			const res = await incidentApi.createWarRoom(
				activeIncident.value.id,
				buildWarRoomRecoveryPayload(incidentWarRoom.value, mode)
			);
			incidentWarRoom.value = res.warroom;
			if (Array.isArray(res.card_receipts)) {
				incidentCardReceipts.value = res.card_receipts;
			}
			const meta = res.warroom?.meta || {};
			if (meta.im_push_ok === true) {
				ElMessage.success(
					mode === 'retry_create_group'
						? t('message.bubu.incidents.messages.warroomRetryGroupSuccess')
						: t('message.bubu.incidents.messages.warroomFallbackSuccess')
				);
			} else {
				ElMessage.warning(
					t('message.bubu.incidents.messages.warroomRecoverIncomplete', {
						reason:
							meta.im_push_error ||
							meta.create_note ||
							t('message.bubu.incidents.messages.warroomRecoverFallbackReason'),
					})
				);
			}
			await Promise.all([loadDetail(activeIncident.value.id), fetchIncidents(true)]);
		} finally {
			warroomCreating.value = false;
		}
	}

	async function handleCreateWarRoom() {
		if (!activeIncident.value) return;
		warroomCreating.value = true;
		try {
			const res = await incidentApi.createWarRoom(activeIncident.value.id, {
				channel_id: warroomChannelId.value,
			});
			incidentWarRoom.value = res.warroom;
			if (Array.isArray(res.card_receipts)) {
				incidentCardReceipts.value = res.card_receipts;
			}
			const meta = res.warroom?.meta || {};
			if (res.warroom?.channel) {
				if (meta.im_push_ok === true) {
					ElMessage.success(
						meta.remote_group_created
							? t('message.bubu.incidents.messages.warroomCreatedRemoteGroup')
							: t('message.bubu.incidents.messages.warroomCreatedBoundPush')
					);
				} else if (meta.im_push_ok === false) {
					ElMessage.warning(
						t('message.bubu.incidents.messages.warroomCreatedPushFailed', {
							reason: meta.im_push_error || t('message.bubu.incidents.messages.warroomCheckChannelConfig'),
						})
					);
				} else {
					ElMessage.success(t('message.bubu.incidents.messages.warroomLaunched'));
				}
			} else {
				ElMessage.success(t('message.bubu.incidents.messages.warroomCreatedLocal'));
			}
			await Promise.all([loadDetail(activeIncident.value.id), fetchIncidents(true)]);
		} finally {
			warroomCreating.value = false;
		}
	}

	async function handleNotifyWarRoom() {
		if (!activeIncident.value) return;
		warroomNotifying.value = true;
		try {
			const res = await incidentApi.notifyWarRoom(activeIncident.value.id);
			if (res.ok) {
				ElMessage.success(t('message.bubu.incidents.messages.warroomNotifyResent'));
			} else {
				ElMessage.warning(
					t('message.bubu.incidents.messages.warroomNotifyFailed', {
						reason: res.error || t('message.bubu.domain.actions.unknown'),
					})
				);
			}
			await loadDetail(activeIncident.value.id);
		} finally {
			warroomNotifying.value = false;
		}
	}

	async function handleArchiveWarRoom() {
		if (!activeIncident.value) return;
		const res = await incidentApi.archiveWarRoom(activeIncident.value.id);
		if (res.archive_push_ok === true) {
			ElMessage.success(t('message.bubu.incidents.messages.warroomArchivedPushed'));
		} else if (res.archive_push_ok === false) {
			ElMessage.warning(
				t('message.bubu.incidents.messages.warroomArchivedPushFailed', {
					reason: res.archive_push_error || t('message.bubu.incidents.messages.warroomCheckChannelStatus'),
				})
			);
		} else {
			ElMessage.success(t('message.bubu.incidents.messages.warroomArchivedLocal'));
		}
		await Promise.all([loadDetail(activeIncident.value.id), fetchIncidents(true)]);
	}

	async function handleSendWarRoomCmd(customText?: string) {
		if (!activeIncident.value) return;
		const text = (customText ?? warroomCmdInput.value).trim();
		if (!text) return;
		warroomCmdSending.value = true;
		try {
			const res = await incidentApi.sendWarRoomCommand(activeIncident.value.id, text);
			warroomLastReply.value = res.reply || '';
			if (!customText) warroomCmdInput.value = '';
			ElMessage.success(t('message.bubu.incidents.messages.warroomCmdExecuted'));
			await loadDetail(activeIncident.value.id);
			await fetchIncidents();
		} finally {
			warroomCmdSending.value = false;
		}
	}

	async function handleSyncWarRoomCards() {
		const targetIncId = activeIncident.value?.id;
		if (!targetIncId || cardSyncing.value) return;
		cardSyncing.value = true;
		try {
			const res = await incidentApi.syncWarRoomCards(targetIncId);
			if (activeIncident.value?.id !== targetIncId) return;
			incidentCardReceipts.value = res.card_receipts || [];
			const s = res.summary || { synced: 0, skipped: 0, expired: 0, failed: 0 };
			const total = (s.synced || 0) + (s.skipped || 0) + (s.expired || 0) + (s.failed || 0);
			if (total === 0) {
				ElMessage.info(t('message.bubu.incidents.messages.warroomCardsSyncEmpty'));
			} else if ((s.failed || 0) > 0 && (s.synced || 0) === 0) {
				ElMessage.warning(
					t('message.bubu.incidents.messages.warroomCardsSynced', {
						synced: s.synced || 0,
						skipped: s.skipped || 0,
						expired: s.expired || 0,
						failed: s.failed || 0,
					})
				);
			} else {
				ElMessage.success(
					t('message.bubu.incidents.messages.warroomCardsSynced', {
						synced: s.synced || 0,
						skipped: s.skipped || 0,
						expired: s.expired || 0,
						failed: s.failed || 0,
					})
				);
			}
		} finally {
			cardSyncing.value = false;
		}
	}

	return {
		warroomCreating,
		warroomNotifying,
		cardSyncing,
		warroomChannelId,
		warroomCmdInput,
		warroomCmdSending,
		warroomLastReply,
		warroomEligibleChannels,
		warroomChannelOptionLabel,
		isWarRoomUnbound,
		handleRecoverWarRoom,
		handleCreateWarRoom,
		handleNotifyWarRoom,
		handleArchiveWarRoom,
		handleSendWarRoomCmd,
		handleSyncWarRoomCards,
	};
}
