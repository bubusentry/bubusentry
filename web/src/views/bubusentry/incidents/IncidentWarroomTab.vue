<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { IncidentCardReceiptItem, IncidentWarRoomItem } from '/@/api/bubusentry/incident';
import type { NotificationChannelItem } from '/@/api/bubusentry/oncall';
import IncidentCardReceiptsPanel from './IncidentCardReceiptsPanel.vue';

defineProps<{
	incidentWarRoom: IncidentWarRoomItem | null;
	cardReceipts: IncidentCardReceiptItem[];
	canHandle: boolean;
	warroomChannelId: number | null;
	warroomEligibleChannels: NotificationChannelItem[];
	warroomChannelOptionLabel: (c: NotificationChannelItem) => string;
	warroomCreating: boolean;
	warroomNotifying: boolean;
	cardSyncing: boolean;
	warroomCmdInput: string;
	warroomCmdSending: boolean;
	warroomLastReply: string;
	formatTime: (val?: string | null) => string;
	isWarRoomUnbound: (wr: IncidentWarRoomItem) => boolean;
}>();

const emit = defineEmits<{
	(e: 'update:warroomChannelId', val: number | null): void;
	(e: 'update:warroomCmdInput', val: string): void;
	(e: 'create'): void;
	(e: 'recover', mode: 'retry_create_group' | 'fallback_to_bound_chat'): void;
	(e: 'notify'): void;
	(e: 'sync-cards'): void;
	(e: 'send-cmd', cmd?: string): void;
	(e: 'archive'): void;
}>();

const { t } = useI18n();
</script>

<template>
	<div>
	<div v-if="!incidentWarRoom" style="padding: 12px 0">
		<el-alert
			type="info"
			:closable="false"
			show-icon
			:title="t('message.bubu.incidents.warroom.notStartedTitle')"
			:description="t('message.bubu.incidents.warroom.notStartedDesc')"
			style="margin-bottom: 12px"
		/>
		<div v-if="canHandle" style="display: flex; flex-direction: column; gap: 6px">
			<div style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap">
				<el-select
					:model-value="warroomChannelId"
					clearable
					:placeholder="t('message.bubu.incidents.warroom.channelPlaceholder')"
					style="width: 360px"
					@update:model-value="(v) => emit('update:warroomChannelId', v ?? null)"
				>
					<el-option
						v-for="c in warroomEligibleChannels"
						:key="c.id"
						:label="warroomChannelOptionLabel(c)"
						:value="c.id"
					/>
				</el-select>
				<el-button type="primary" :loading="warroomCreating" @click="emit('create')">
					{{ t('message.bubu.incidents.warroom.launchBtn') }}
				</el-button>
			</div>
			<div class="field-help">{{ t('message.bubu.incidents.warroom.channelHelp') }}</div>
		</div>
	</div>
	<div v-else style="display: flex; flex-direction: column; gap: 12px">
		<el-alert
			v-if="incidentWarRoom.status === 'active' && incidentWarRoom.scheduled_archive_at"
			type="info"
			:closable="false"
			show-icon
			:title="
				t('message.bubu.incidents.warroom.scheduledArchiveTitle', {
					time: formatTime(incidentWarRoom.scheduled_archive_at),
				})
			"
			:description="t('message.bubu.incidents.warroom.scheduledArchiveDesc')"
		/>
		<el-alert
			v-if="incidentWarRoom.gateway_required && !incidentWarRoom.gateway_online"
			type="warning"
			:closable="false"
			show-icon
			:title="t('message.bubu.incidents.warroom.gatewayOfflineTitle')"
			:description="t('message.bubu.incidents.warroom.gatewayOfflineDesc')"
		/>
		<el-alert
			v-if="incidentWarRoom.meta?.im_push_ok === false"
			type="warning"
			:closable="false"
			show-icon
			:title="
				t('message.bubu.incidents.warroom.pushFailedTitle', {
					reason: incidentWarRoom.meta?.im_push_error || t('message.bubu.incidents.warroom.pushFailedFallback'),
				})
			"
			:description="incidentWarRoom.meta?.create_note || ''"
		/>
		<el-alert
			v-else-if="incidentWarRoom.meta?.create_note"
			:type="incidentWarRoom.meta?.im_push_ok === true ? 'success' : 'info'"
			:closable="false"
			show-icon
			:title="
				incidentWarRoom.meta?.im_push_ok === true
					? t('message.bubu.incidents.warroom.pushOkTitle')
					: t('message.bubu.incidents.warroom.statusNoteTitle')
			"
			:description="incidentWarRoom.meta.create_note"
		/>
		<el-descriptions :column="2" border size="small">
			<el-descriptions-item :label="t('message.bubu.incidents.warroom.nameLabel')">
				{{ incidentWarRoom.chat_name }}
			</el-descriptions-item>
			<el-descriptions-item :label="t('message.bubu.incidents.warroom.statusLabel')">
				<el-tag size="small" :type="incidentWarRoom.status === 'active' ? 'danger' : 'info'">
					{{
						incidentWarRoom.status === 'active'
							? t('message.bubu.incidents.warroom.statusActive')
							: t('message.bubu.incidents.warroom.statusArchived')
					}}
				</el-tag>
			</el-descriptions-item>
			<el-descriptions-item :label="t('message.bubu.incidents.warroom.platformLabel')">
				{{ incidentWarRoom.platform }} {{ incidentWarRoom.channel_name ? `(${incidentWarRoom.channel_name})` : '' }}
			</el-descriptions-item>
			<el-descriptions-item :label="t('message.bubu.incidents.warroom.chatIdLabel')">
				<code class="mono">{{ incidentWarRoom.chat_id }}</code>
			</el-descriptions-item>
		</el-descriptions>

		<div v-if="canHandle && incidentWarRoom.status === 'active'" style="display: flex; flex-direction: column; gap: 8px">
			<div style="display: flex; gap: 6px; flex-wrap: wrap">
				<template v-if="isWarRoomUnbound(incidentWarRoom)">
					<el-button
						size="small"
						type="primary"
						plain
						:loading="warroomCreating"
						@click="emit('recover', 'retry_create_group')"
					>
						{{ t('message.bubu.incidents.warroom.retryCreateGroup') }}
					</el-button>
					<el-button
						size="small"
						type="warning"
						plain
						:loading="warroomCreating"
						@click="emit('recover', 'fallback_to_bound_chat')"
					>
						{{ t('message.bubu.incidents.warroom.fallbackBoundChat') }}
					</el-button>
				</template>
				<el-button
					v-else-if="incidentWarRoom.channel"
					size="small"
					type="danger"
					plain
					:loading="warroomNotifying"
					@click="emit('notify')"
				>
					{{ t('message.bubu.incidents.warroom.resendNotification') }}
				</el-button>
				<el-button size="small" @click="emit('send-cmd', '/status')">
					{{ t('message.bubu.incidents.warroom.cmdStatus') }}
				</el-button>
				<el-button size="small" type="primary" plain @click="emit('send-cmd', '/ack')">
					{{ t('message.bubu.incidents.warroom.cmdAck') }}
				</el-button>
				<el-button
					size="small"
					type="success"
					plain
					@click="emit('send-cmd', `/resolve ${t('message.bubu.incidents.warroom.quickResolveNote')}`)"
				>
					{{ t('message.bubu.incidents.warroom.cmdResolve') }}
				</el-button>
				<el-button size="small" type="warning" plain @click="emit('archive')">
					{{ t('message.bubu.incidents.warroom.archiveBtn') }}
				</el-button>
			</div>
			<div style="display: flex; gap: 8px">
				<el-input
					:model-value="warroomCmdInput"
					:placeholder="t('message.bubu.incidents.warroom.cmdPlaceholder')"
					@update:model-value="(v) => emit('update:warroomCmdInput', v)"
					@keyup.enter="emit('send-cmd')"
				/>
				<el-button type="primary" :loading="warroomCmdSending" @click="emit('send-cmd')">
					{{ t('message.bubu.incidents.warroom.sendBtn') }}
				</el-button>
			</div>
			<div class="field-help">{{ t('message.bubu.incidents.warroom.cmdHelp') }}</div>
			<el-alert v-if="warroomLastReply" type="success" :closable="false" :title="warroomLastReply" />
		</div>
		<div v-else-if="canHandle && incidentWarRoom.status === 'archived'" style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap">
			<el-select
				:model-value="warroomChannelId"
				clearable
				:placeholder="t('message.bubu.incidents.warroom.reactivatePlaceholder')"
				style="width: 340px"
				@update:model-value="(v) => emit('update:warroomChannelId', v ?? null)"
			>
				<el-option
					v-for="c in warroomEligibleChannels"
					:key="c.id"
					:label="warroomChannelOptionLabel(c)"
					:value="c.id"
				/>
			</el-select>
			<el-button size="small" type="primary" plain :loading="warroomCreating" @click="emit('create')">
				{{ t('message.bubu.incidents.warroom.reactivateBtn') }}
			</el-button>
		</div>
	</div>

	<IncidentCardReceiptsPanel
		:receipts="cardReceipts"
		:can-handle="canHandle"
		:syncing="cardSyncing"
		:format-time="formatTime"
		@sync-cards="emit('sync-cards')"
	/>
	</div>
</template>

<style scoped lang="scss">
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 2px;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
