<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { CardSyncStatusCode, IncidentCardReceiptItem } from '/@/api/bubusentry/incident';

defineProps<{
	receipts: IncidentCardReceiptItem[];
	canHandle: boolean;
	syncing: boolean;
	formatTime: (val?: string | null) => string;
}>();

const emit = defineEmits<{
	(e: 'sync-cards'): void;
}>();

const { t } = useI18n();

function statusTagType(status: CardSyncStatusCode): 'success' | 'info' | 'warning' | 'danger' {
	switch (status) {
		case 'synced':
			return 'success';
		case 'skipped':
			return 'warning';
		case 'failed':
			return 'danger';
		default:
			return 'info';
	}
}

function statusLabel(status: CardSyncStatusCode): string {
	switch (status) {
		case 'synced':
			return t('message.bubu.incidents.warroom.cardStatusSynced');
		case 'skipped':
			return t('message.bubu.incidents.warroom.cardStatusSkipped');
		case 'expired':
			return t('message.bubu.incidents.warroom.cardStatusExpired');
		case 'failed':
			return t('message.bubu.incidents.warroom.cardStatusFailed');
		default:
			return t('message.bubu.incidents.warroom.cardStatusActive');
	}
}
</script>

<template>
	<section class="card-receipts-section">
		<div class="receipts-head">
			<div class="receipts-title-wrap">
				<span class="receipts-title">{{ t('message.bubu.incidents.warroom.cardReceiptsTitle') }}</span>
				<el-tag size="small" type="info" effect="plain">
					{{ t('message.bubu.incidents.warroom.cardReceiptsCount', { count: receipts.length }) }}
				</el-tag>
			</div>
			<el-button
				v-if="canHandle"
				size="small"
				type="primary"
				plain
				:loading="syncing"
				:disabled="receipts.length === 0"
				@click="emit('sync-cards')"
			>
				{{ t('message.bubu.incidents.warroom.cardReceiptsSyncBtn') }}
			</el-button>
		</div>

		<el-empty
			v-if="receipts.length === 0"
			:image-size="48"
			:description="t('message.bubu.incidents.warroom.cardReceiptsEmpty')"
			class="receipts-empty"
		/>
		<el-table v-else :data="receipts" size="small" border style="width: 100%">
			<el-table-column
				:label="t('message.bubu.incidents.warroom.cardReceiptsColChannel')"
				min-width="150"
				show-overflow-tooltip
			>
				<template #default="{ row }">
					<div class="channel-cell">
						<span class="channel-name">{{ row.channel_name || row.platform }}</span>
						<el-tag size="small" type="info" effect="plain">{{ row.platform }}</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column
				:label="t('message.bubu.incidents.warroom.cardReceiptsColTarget')"
				min-width="130"
				show-overflow-tooltip
			>
				<template #default="{ row }">
					<code class="mono">{{ row.target_id || row.external_message_id }}</code>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.incidents.warroom.cardReceiptsColStatus')" width="106">
				<template #default="{ row }">
					<el-tag size="small" :type="statusTagType(row.sync_status)">
						{{ statusLabel(row.sync_status) }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.incidents.warroom.cardReceiptsColUpdated')" width="152">
				<template #default="{ row }">
					<span class="time-text">{{ formatTime(row.last_synced_at || row.updated_at) }}</span>
				</template>
			</el-table-column>
			<el-table-column
				:label="t('message.bubu.incidents.warroom.cardReceiptsColNote')"
				min-width="160"
				show-overflow-tooltip
			>
				<template #default="{ row }">
					<span class="note-text">{{ row.last_sync_error || '—' }}</span>
				</template>
			</el-table-column>
		</el-table>
	</section>
</template>

<style scoped lang="scss">
.card-receipts-section {
	margin-top: 14px;
	padding-top: 12px;
	border-top: 1px solid var(--ah-border, #e5e7eb);
	display: flex;
	flex-direction: column;
	gap: 10px;
}
.receipts-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	flex-wrap: wrap;
}
.receipts-title-wrap {
	display: flex;
	align-items: center;
	gap: 8px;
}
.receipts-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.receipts-empty {
	padding: 12px 0;
}
.channel-cell {
	display: flex;
	align-items: center;
	gap: 6px;
	min-width: 0;
}
.channel-name {
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.time-text {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.note-text {
	font-size: 12px;
	color: var(--ah-ink-secondary, #475569);
}
</style>
