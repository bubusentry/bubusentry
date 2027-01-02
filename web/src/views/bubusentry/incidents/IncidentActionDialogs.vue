<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { IncidentItem } from '/@/api/bubusentry/incident';
import type { TeamItem, WorkspaceMemberItem } from '/@/api/bubusentry/workspace';
import MarkdownEditor from '/@/components/bubusentry/MarkdownEditor.vue';

defineProps<{
	incidents: IncidentItem[];
	selectedIds: number[];
	teams: TeamItem[];
	members: WorkspaceMemberItem[];
	editIncVisible: boolean;
	editIncSaving: boolean;
	editIncForm: { title: string; severity: string; description: string };
	createVisible: boolean;
	createForm: { title: string; severity: string; description: string; team_id: number | null; assignee_id: number | null };
	snoozeVisible: boolean;
	snoozeMode: 'single' | 'batch';
	snoozeForm: { minutes: number; comment: string };
	mergeVisible: boolean;
	mergeForm: { target_incident_id: number | null; comment: string };
	resolveVisible: boolean;
	resolveMode: 'single' | 'batch';
	resolveForm: { comment: string; sync_close_alerts: boolean };
	reassignVisible: boolean;
	reassignMode: 'single' | 'batch';
	reassignForm: { assignee_id: number | null; team_id: number | null; comment: string };
	editTimelineVisible: boolean;
	editTimelineSaving: boolean;
	editTimelineContent: string;
}>();

const emit = defineEmits<{
	(e: 'update:editIncVisible', val: boolean): void;
	(e: 'submit-edit-inc'): void;
	(e: 'update:createVisible', val: boolean): void;
	(e: 'submit-create'): void;
	(e: 'update:snoozeVisible', val: boolean): void;
	(e: 'submit-snooze'): void;
	(e: 'update:mergeVisible', val: boolean): void;
	(e: 'submit-merge'): void;
	(e: 'update:resolveVisible', val: boolean): void;
	(e: 'submit-resolve'): void;
	(e: 'update:reassignVisible', val: boolean): void;
	(e: 'submit-reassign'): void;
	(e: 'update:editTimelineVisible', val: boolean): void;
	(e: 'update:editTimelineContent', val: string): void;
	(e: 'submit-edit-timeline'): void;
}>();

const { t } = useI18n();
</script>

<template>
	<div>
		<el-dialog
			:model-value="editIncVisible"
			:title="t('message.bubu.incidents.dialogs.editIncident.title')"
			width="540px"
			destroy-on-close
			@update:model-value="(v) => emit('update:editIncVisible', v)"
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.incidents.dialogs.editIncident.fieldTitle')" required>
					<el-input
						v-model="editIncForm.title"
						maxlength="255"
						show-word-limit
						:placeholder="t('message.bubu.incidents.dialogs.editIncident.titlePlaceholder')"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.incidents.dialogs.editIncident.fieldSeverity')">
					<el-select v-model="editIncForm.severity" style="width: 160px">
						<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="s" :value="s" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.incidents.dialogs.editIncident.fieldDesc')">
					<MarkdownEditor
						v-model="editIncForm.description"
						mode="compact"
						:rows="4"
						:placeholder="t('message.bubu.incidents.dialogs.editIncident.descPlaceholder')"
					/>
					<div class="field-help">{{ t('message.bubu.incidents.dialogs.editIncident.descHelp') }}</div>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:editIncVisible', false)">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="editIncSaving" @click="emit('submit-edit-inc')">
					{{ t('message.bubu.incidents.dialogs.editIncident.saveBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<el-dialog
			:model-value="createVisible"
			:title="t('message.bubu.incidents.dialogs.createIncident.title')"
			width="520px"
			@update:model-value="(v) => emit('update:createVisible', v)"
		>
			<el-form label-position="top">
				<el-row :gutter="12">
					<el-col :span="17">
						<el-form-item :label="t('message.bubu.incidents.dialogs.createIncident.fieldTitle')" required>
							<el-input
								v-model="createForm.title"
								:placeholder="t('message.bubu.incidents.dialogs.createIncident.titlePlaceholder')"
							/>
						</el-form-item>
					</el-col>
					<el-col :span="7">
						<el-form-item :label="t('message.bubu.incidents.dialogs.createIncident.fieldSeverity')">
							<el-select v-model="createForm.severity" style="width: 100%">
								<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="s" :value="s" />
							</el-select>
						</el-form-item>
					</el-col>
				</el-row>
				<el-row :gutter="12">
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.incidents.dialogs.createIncident.fieldTeam')">
							<el-select
								v-model="createForm.team_id"
								clearable
								:placeholder="t('message.bubu.incidents.dialogs.createIncident.teamPlaceholder')"
								style="width: 100%"
							>
								<el-option v-for="team in teams" :key="team.id" :label="team.name" :value="team.id" />
							</el-select>
						</el-form-item>
					</el-col>
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.incidents.dialogs.createIncident.fieldAssignee')">
							<el-select
								v-model="createForm.assignee_id"
								clearable
								filterable
								:placeholder="t('message.bubu.incidents.dialogs.createIncident.assigneePlaceholder')"
								style="width: 100%"
							>
								<el-option
									v-for="m in members"
									:key="m.user_info.id"
									:label="m.user_info.name || m.user_info.username"
									:value="m.user_info.id"
								/>
							</el-select>
						</el-form-item>
					</el-col>
				</el-row>
				<el-form-item :label="t('message.bubu.incidents.dialogs.createIncident.fieldDesc')">
					<MarkdownEditor
						v-model="createForm.description"
						mode="compact"
						:rows="3"
						:placeholder="t('message.bubu.incidents.dialogs.createIncident.descPlaceholder')"
					/>
					<div class="field-help">{{ t('message.bubu.incidents.dialogs.createIncident.descHelp') }}</div>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:createVisible', false)">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="emit('submit-create')">
					{{ t('message.bubu.incidents.dialogs.createIncident.submitBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<el-dialog
			:model-value="snoozeVisible"
			:title="
				snoozeMode === 'batch'
					? t('message.bubu.workbench.batch.snoozeBatchTitle', { count: selectedIds.length })
					: t('message.bubu.incidents.dialogs.snooze.title')
			"
			width="440px"
			@update:model-value="(v) => emit('update:snoozeVisible', v)"
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.incidents.dialogs.snooze.durationLabel')">
					<el-radio-group v-model="snoozeForm.minutes" size="small" style="margin-bottom: 8px">
						<el-radio-button :value="30">{{ t('message.bubu.incidents.dialogs.snooze.preset30m') }}</el-radio-button>
						<el-radio-button :value="60">{{ t('message.bubu.incidents.dialogs.snooze.preset1h') }}</el-radio-button>
						<el-radio-button :value="120">{{ t('message.bubu.incidents.dialogs.snooze.preset2h') }}</el-radio-button>
						<el-radio-button :value="240">{{ t('message.bubu.incidents.dialogs.snooze.preset4h') }}</el-radio-button>
						<el-radio-button :value="1440">{{ t('message.bubu.incidents.dialogs.snooze.preset24h') }}</el-radio-button>
					</el-radio-group>
					<el-input-number v-model="snoozeForm.minutes" :min="1" :max="10080" style="width: 100%" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.incidents.dialogs.snooze.reasonLabel')">
					<el-input
						v-model="snoozeForm.comment"
						:placeholder="t('message.bubu.incidents.dialogs.snooze.reasonPlaceholder')"
					/>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:snoozeVisible', false)">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="emit('submit-snooze')">
					{{ t('message.bubu.incidents.dialogs.snooze.confirmBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<el-dialog
			:model-value="mergeVisible"
			:title="t('message.bubu.incidents.dialogs.merge.title')"
			width="480px"
			@update:model-value="(v) => emit('update:mergeVisible', v)"
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.incidents.dialogs.merge.targetLabel')" required>
					<el-select v-model="mergeForm.target_incident_id" style="width: 100%">
						<el-option
							v-for="id in selectedIds"
							:key="id"
							:label="`${incidents.find((i) => i.id === id)?.incident_no || id} — ${incidents.find((i) => i.id === id)?.title || ''}`"
							:value="id"
						/>
					</el-select>
					<div class="field-help">{{ t('message.bubu.incidents.dialogs.merge.targetHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.incidents.dialogs.merge.commentLabel')">
					<el-input
						v-model="mergeForm.comment"
						:placeholder="t('message.bubu.incidents.dialogs.merge.commentPlaceholder')"
					/>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:mergeVisible', false)">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="emit('submit-merge')">
					{{ t('message.bubu.incidents.dialogs.merge.confirmBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<el-dialog
			:model-value="resolveVisible"
			:title="
				resolveMode === 'single'
					? t('message.bubu.incidents.dialogs.resolve.singleTitle')
					: t('message.bubu.incidents.dialogs.resolve.batchTitle')
			"
			width="560px"
			@update:model-value="(v) => emit('update:resolveVisible', v)"
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.incidents.dialogs.resolve.commentLabel')">
					<MarkdownEditor
						v-model="resolveForm.comment"
						mode="compact"
						:rows="3"
						:placeholder="t('message.bubu.incidents.dialogs.resolve.commentPlaceholder')"
					/>
					<div class="field-help">{{ t('message.bubu.incidents.dialogs.resolve.commentHelp') }}</div>
				</el-form-item>
				<el-form-item>
					<el-checkbox v-model="resolveForm.sync_close_alerts">
						{{ t('message.bubu.incidents.dialogs.resolve.syncCloseAlerts') }}
					</el-checkbox>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:resolveVisible', false)">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="success" @click="emit('submit-resolve')">
					{{ t('message.bubu.incidents.dialogs.resolve.confirmBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<el-dialog
			:model-value="reassignVisible"
			:title="
				reassignMode === 'batch'
					? t('message.bubu.workbench.batch.reassignBatchTitle', { count: selectedIds.length })
					: t('message.bubu.incidents.dialogs.reassign.title')
			"
			width="540px"
			@update:model-value="(v) => emit('update:reassignVisible', v)"
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.incidents.dialogs.reassign.assigneeLabel')">
					<el-select
						v-model="reassignForm.assignee_id"
						clearable
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.incidents.dialogs.reassign.assigneePlaceholder')"
					>
						<el-option
							v-for="m in members"
							:key="m.user_info.id"
							:label="`${m.user_info.name || m.user_info.username} (${m.user_info.username})`"
							:value="m.user_info.id"
						/>
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.incidents.dialogs.reassign.teamLabel')">
					<el-select
						v-model="reassignForm.team_id"
						clearable
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.incidents.dialogs.reassign.teamPlaceholder')"
					>
						<el-option v-for="team in teams" :key="team.id" :label="team.name" :value="team.id" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.incidents.dialogs.reassign.commentLabel')">
					<MarkdownEditor
						v-model="reassignForm.comment"
						mode="compact"
						:rows="2"
						:placeholder="t('message.bubu.incidents.dialogs.reassign.commentPlaceholder')"
					/>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:reassignVisible', false)">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="emit('submit-reassign')">
					{{ t('message.bubu.incidents.dialogs.reassign.confirmBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<el-dialog
			:model-value="editTimelineVisible"
			:title="t('message.bubu.incidents.dialogs.editTimeline.title')"
			width="600px"
			@update:model-value="(v) => emit('update:editTimelineVisible', v)"
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.incidents.dialogs.editTimeline.contentLabel')">
					<MarkdownEditor
						:model-value="editTimelineContent"
						mode="compact"
						:rows="5"
						:placeholder="t('message.bubu.incidents.dialogs.editTimeline.contentPlaceholder')"
						@update:model-value="(v) => emit('update:editTimelineContent', v)"
					/>
				</el-form-item>
				<div class="field-help">
					{{ t('message.bubu.incidents.dialogs.editTimeline.auditHelp') }}
				</div>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:editTimelineVisible', false)">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="editTimelineSaving" @click="emit('submit-edit-timeline')">
					{{ t('message.bubu.incidents.dialogs.editTimeline.saveBtn') }}
				</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 4px;
}
</style>
