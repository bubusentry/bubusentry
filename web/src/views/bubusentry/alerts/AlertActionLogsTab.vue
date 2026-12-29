<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AlertActionLogItem } from '/@/api/bubusentry/alert';
import MarkdownView from '/@/components/bubusentry/MarkdownView.vue';
import { formatDateTime, isAiAdoptedText, isMarkdownText } from '/@/utils/bubusentryFormat';

const props = defineProps<{
	logs: AlertActionLogItem[];
	canEditLog: (row: AlertActionLogItem) => boolean;
	getActionTypeLabel: (actionType: string) => string;
}>();

const emit = defineEmits<{
	(e: 'edit-log', row: AlertActionLogItem): void;
}>();

const { t } = useI18n();
const expandedLogIds = ref<Record<number, boolean>>({});

const formatLogTime = (val?: string | null) => formatDateTime(val);
const isMarkdownComment = isMarkdownText;

function isAiAdoptedLog(row: AlertActionLogItem): boolean {
	return isAiAdoptedText(row.comment, row.meta);
}

function isLongComment(text?: string): boolean {
	if (!text) return false;
	return text.length > 220 || text.split('\n').length > 5;
}

function toggleExpandLog(id: number) {
	expandedLogIds.value[id] = !expandedLogIds.value[id];
}
</script>

<template>
	<el-table
		:data="props.logs"
		size="small"
		border
		max-height="420"
		class="action-logs-table"
		:row-class-name="({ row }: { row: AlertActionLogItem }) => (props.canEditLog(row) ? 'editable-log-row' : '')"
		@row-dblclick="(row: AlertActionLogItem) => emit('edit-log', row)"
	>
		<el-table-column :label="t('message.bubu.alerts.logsTable.time')" width="172">
			<template #default="{ row }">
				<span class="mono" style="white-space: nowrap">{{ formatLogTime(row.created_at) }}</span>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.alerts.logsTable.actor')" width="102">
			<template #default="{ row }">
				<span>{{ row.actor_name || 'system' }}</span>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.alerts.logsTable.action')" width="142">
			<template #default="{ row }">
				<el-tag v-if="isAiAdoptedLog(row)" size="small" type="success" effect="light">
					{{ t('message.bubu.alerts.logsTable.aiAdoptedAction') }}
				</el-tag>
				<el-tag v-else size="small" type="info" effect="plain">
					{{ props.getActionTypeLabel(row.action_type) }}
				</el-tag>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.alerts.logsTable.comment')" min-width="260">
			<template #default="{ row }">
				<div class="log-comment-cell">
					<div
						class="log-body-wrap"
						:class="{ 'is-collapsed': isLongComment(row.comment) && !expandedLogIds[row.id] }"
					>
						<MarkdownView
							v-if="row.comment && isMarkdownComment(row.comment)"
							:content="row.comment"
							compact
						/>
						<span v-else :class="{ 'muted-comment': !row.comment }" style="white-space: pre-wrap">
							{{ row.comment || t('message.bubu.alerts.logsTable.emptyComment') }}
						</span>
					</div>
					<div class="log-comment-actions">
						<el-button
							v-if="isLongComment(row.comment)"
							link
							type="primary"
							size="small"
							@click.stop="toggleExpandLog(row.id)"
						>
							{{
								expandedLogIds[row.id]
									? t('message.bubu.alerts.logsTable.collapse')
									: t('message.bubu.alerts.logsTable.expand')
							}}
						</el-button>
						<el-tooltip
							v-if="row.meta?.edited && Array.isArray(row.meta?.edit_history) && row.meta.edit_history.length > 0"
							placement="top"
						>
							<template #content>
								<div style="max-width: 320px; line-height: 1.5">
									<div style="font-weight: 600; margin-bottom: 4px">
										{{ t('message.bubu.alerts.logsTable.editHistoryTitle', { count: row.meta.edit_history.length }) }}
									</div>
									<div
										v-for="(h, idx) in row.meta.edit_history"
										:key="idx"
										style="font-size: 12px; margin-bottom: 4px"
									>
										<div>#{{ idx + 1 }} {{ h.edited_by_name || h.edited_by || '-' }} · {{ h.edited_at }}</div>
										<div>
											{{
												t('message.bubu.alerts.logsTable.originalComment', {
													content: h.old_comment || t('message.bubu.alerts.logsTable.emptyShort'),
												})
											}}
										</div>
									</div>
								</div>
							</template>
							<el-tag size="small" type="info" effect="plain">
								{{ t('message.bubu.alerts.logsTable.editedBadge') }}
							</el-tag>
						</el-tooltip>
						<el-button
							v-if="props.canEditLog(row)"
							link
							type="primary"
							size="small"
							class="log-edit-btn"
							@click.stop="emit('edit-log', row)"
						>
							{{ t('message.bubu.domain.actions.edit') }}
						</el-button>
					</div>
				</div>
			</template>
		</el-table-column>
	</el-table>
</template>

<style scoped lang="scss">
:deep(.editable-log-row) {
	cursor: pointer;
}
.log-comment-cell {
	display: flex;
	flex-direction: column;
	gap: 4px;
}
.log-body-wrap.is-collapsed {
	max-height: 112px;
	overflow: hidden;
	position: relative;
}
.log-comment-actions {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.muted-comment {
	color: #9ca3af;
	font-style: italic;
}
.log-edit-btn {
	margin-left: auto;
	opacity: 0.7;
	&:hover {
		opacity: 1;
	}
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
</style>
