<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { IncidentTimelineItem } from '/@/api/bubusentry/incident';
import MarkdownEditor from '/@/components/bubusentry/MarkdownEditor.vue';
import MarkdownView from '/@/components/bubusentry/MarkdownView.vue';

defineProps<{
	timelines: IncidentTimelineItem[];
	canHandle: boolean;
	commentInput: string;
	commentSubmitting: boolean;
	expandedTimelineIds: Record<number, boolean>;
	canEditTimeline: (item: IncidentTimelineItem) => boolean;
	isAiAdoptedTimeline: (item: IncidentTimelineItem) => boolean;
	formatTimelineEventType: (ev: string) => string;
	formatTime: (val?: string | null) => string;
	isLongTimeline: (content?: string) => boolean;
	isMarkdownTimeline: (content?: string) => boolean;
}>();

const emit = defineEmits<{
	(e: 'update:commentInput', val: string): void;
	(e: 'submit-comment'): void;
	(e: 'edit-timeline', item: IncidentTimelineItem): void;
	(e: 'toggle-expand', id: number): void;
}>();

const { t } = useI18n();
</script>

<template>
	<div>
		<div v-if="canHandle" class="comment-box">
			<MarkdownEditor
				:model-value="commentInput"
				mode="compact"
				:rows="3"
				:placeholder="t('message.bubu.incidents.timeline.commentPlaceholder')"
				@update:model-value="(v) => emit('update:commentInput', v)"
			/>
			<div class="field-help">{{ t('message.bubu.incidents.timeline.commentHelp') }}</div>
			<div class="comment-bar">
				<el-button type="primary" size="small" :loading="commentSubmitting" @click="emit('submit-comment')">
					{{ t('message.bubu.incidents.timeline.submitComment') }}
				</el-button>
			</div>
		</div>
		<el-timeline class="ah-timeline">
			<el-timeline-item
				v-for="item in timelines"
				:key="item.id"
				:timestamp="formatTime(item.created_at)"
				placement="top"
				:type="item.event_type === 'resolved' ? 'success' : item.event_type === 'escalated' ? 'danger' : 'primary'"
			>
				<div
					class="tl-card"
					:style="canEditTimeline(item) ? 'cursor: pointer' : ''"
					:title="canEditTimeline(item) ? t('message.bubu.incidents.timeline.editCardTooltip') : ''"
					@dblclick="canEditTimeline(item) && emit('edit-timeline', item)"
				>
					<div class="tl-head">
						<el-tag v-if="isAiAdoptedTimeline(item)" size="small" type="success" effect="light">
							{{ t('message.bubu.incidents.timeline.aiAdoptedTag') }}
						</el-tag>
						<el-tag v-else size="small" effect="plain">
							{{ formatTimelineEventType(item.event_type) }}
						</el-tag>
						<span class="tl-actor">
							{{ item.actor_name || t('message.bubu.incidents.timeline.systemActor') }}
						</span>
						<div style="margin-left: auto; display: flex; align-items: center; gap: 6px">
							<el-tooltip
								v-if="item.meta?.edited && Array.isArray(item.meta?.edit_history) && item.meta.edit_history.length > 0"
								placement="top"
							>
								<template #content>
									<div style="max-width: 340px; line-height: 1.5">
										<div style="font-weight: 600; margin-bottom: 4px">
											{{
												t('message.bubu.incidents.timeline.editHistoryTitle', {
													count: item.meta.edit_history.length,
												})
											}}
										</div>
										<div
											v-for="(h, idx) in item.meta.edit_history"
											:key="idx"
											style="font-size: 12px; margin-bottom: 4px"
										>
											<div>#{{ idx + 1 }} {{ h.edited_by_name || h.edited_by || '-' }} · {{ formatTime(h.edited_at) }}</div>
											<div>
												{{
													t('message.bubu.incidents.timeline.originalContent', {
														content: h.old_content || t('message.bubu.incidents.timeline.emptyContent'),
													})
												}}
											</div>
										</div>
									</div>
								</template>
								<el-tag size="small" type="info" effect="plain">
									{{ t('message.bubu.incidents.timeline.editedTag') }}
								</el-tag>
							</el-tooltip>
							<el-button
								v-if="canEditTimeline(item)"
								link
								type="primary"
								size="small"
								@click.stop="emit('edit-timeline', item)"
							>
								{{ t('message.bubu.incidents.timeline.editBtn') }}
							</el-button>
						</div>
					</div>
					<div
						class="tl-content"
						:class="{ 'is-collapsed': isLongTimeline(item.content) && !expandedTimelineIds[item.id] }"
					>
						<MarkdownView
							v-if="item.content && isMarkdownTimeline(item.content)"
							:content="item.content"
							compact
						/>
						<span v-else style="white-space: pre-wrap">{{ item.content }}</span>
					</div>
					<div v-if="isLongTimeline(item.content)" style="margin-top: 4px">
						<el-button link type="primary" size="small" @click="emit('toggle-expand', item.id)">
							{{
								expandedTimelineIds[item.id]
									? t('message.bubu.incidents.timeline.collapse')
									: t('message.bubu.incidents.timeline.expand')
							}}
						</el-button>
					</div>
				</div>
			</el-timeline-item>
		</el-timeline>
	</div>
</template>

<style scoped lang="scss">
.comment-box {
	margin-bottom: 14px;
}
.comment-bar {
	display: flex;
	justify-content: flex-end;
	margin-top: 8px;
}
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 4px;
}
.ah-timeline {
	padding-left: 6px;
}
.tl-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #fafbfc);
}
.tl-head {
	display: flex;
	align-items: center;
	gap: 8px;
	margin-bottom: 6px;
}
.tl-actor {
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.tl-content {
	font-size: 13px;
	color: var(--ah-ink, #1f2937);
	line-height: 1.55;
	&.is-collapsed {
		max-height: 150px;
		overflow: hidden;
		position: relative;
		&::after {
			content: '';
			position: absolute;
			left: 0;
			right: 0;
			bottom: 0;
			height: 36px;
			background: linear-gradient(180deg, transparent 0%, var(--ah-surface-subtle, #fafbfc) 95%);
			pointer-events: none;
		}
	}
}
</style>
