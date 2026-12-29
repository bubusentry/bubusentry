<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { AlertActionLogItem, AlertItem } from '/@/api/bubusentry/alert';
import type { IncidentItem } from '/@/api/bubusentry/incident';
import type { AlertHandleActionCode } from '/@/api/bubusentry/workspace';
import MarkdownEditor from '/@/components/bubusentry/MarkdownEditor.vue';

defineProps<{
	selectedAlert: AlertItem | null;
	minCommentLength: number;
	isCommentRequired: (action: AlertHandleActionCode) => boolean;
	getActionTypeLabel: (action: string) => string;
	handleDialogVisible: boolean;
	handleDialogTitle: string;
	handleTargetIds: number[];
	handleForm: { action: AlertHandleActionCode; comment: string };
	handleSubmitting: boolean;
	editLogDialogVisible: boolean;
	editingLog: AlertActionLogItem | null;
	editLogComment: string;
	editLogSaving: boolean;
	quickSilenceVisible: boolean;
	quickSilenceForm: { durationHours: number; reason: string };
	addLabelVisible: boolean;
	addLabelForm: { key: string; value: string };
	mergeIncidentVisible: boolean;
	mergeIncidentSaving: boolean;
	mergeIncidentAlertIds: number[];
	mergeIncidentForm: { title: string; severity: string; description: string };
	attachIncidentVisible: boolean;
	openIncidents: IncidentItem[];
	attachTargetIncidentId: number | null;
	attachAlertIds: number[];
	attachContextLabel: string;
	attachingIncident: boolean;
}>();

const emit = defineEmits<{
	(e: 'update:handleDialogVisible', val: boolean): void;
	(e: 'submit-handle'): void;
	(e: 'update:editLogDialogVisible', val: boolean): void;
	(e: 'update:editLogComment', val: string): void;
	(e: 'submit-edit-log'): void;
	(e: 'update:quickSilenceVisible', val: boolean): void;
	(e: 'submit-quick-silence'): void;
	(e: 'update:addLabelVisible', val: boolean): void;
	(e: 'submit-add-label'): void;
	(e: 'update:mergeIncidentVisible', val: boolean): void;
	(e: 'submit-merge-incident'): void;
	(e: 'update:attachIncidentVisible', val: boolean): void;
	(e: 'update:attachTargetIncidentId', val: number | null): void;
	(e: 'submit-attach-incident'): void;
}>();

const { t } = useI18n();
</script>

<template>
	<div>
		<!-- Manual Handle Dialog -->
		<el-dialog
			:model-value="handleDialogVisible"
			:title="handleDialogTitle"
			width="460px"
			@update:model-value="(v) => emit('update:handleDialogVisible', v)"
		>
			<div class="handle-policy-tip">
				<el-tag
					v-if="handleTargetIds.length > 1"
					size="small"
					type="primary"
					effect="light"
					style="margin-right: 6px"
				>
					{{ t('message.bubu.alerts.handleDialog.batchNotice', { count: handleTargetIds.length }) }}
				</el-tag>
				<el-tag
					v-if="isCommentRequired(handleForm.action)"
					size="small"
					type="warning"
					effect="plain"
				>
					{{
						minCommentLength > 0
							? t('message.bubu.alerts.handleDialog.requiredMin', { min: minCommentLength })
							: t('message.bubu.domain.actions.required')
					}}
				</el-tag>
				<el-tag v-else size="small" type="success" effect="plain">
					{{ t('message.bubu.alerts.handleDialog.optionalNote') }}
				</el-tag>
			</div>
			<MarkdownEditor
				v-model="handleForm.comment"
				mode="compact"
				:rows="4"
				:placeholder="
					isCommentRequired(handleForm.action)
						? t('message.bubu.alerts.handleDialog.placeholderRequired')
						: t('message.bubu.alerts.handleDialog.placeholderOptional')
				"
			/>
			<div class="field-help">{{ t('message.bubu.alerts.handleDialog.markdownHelp') }}</div>
			<template #footer>
				<el-button @click="emit('update:handleDialogVisible', false)">
					{{ t('message.bubu.domain.actions.cancel') }}
				</el-button>
				<el-button type="primary" :loading="handleSubmitting" @click="emit('submit-handle')">
					{{
						handleTargetIds.length > 1
							? t('message.bubu.alerts.handleDialog.submitBatch', { count: handleTargetIds.length })
							: t('message.bubu.alerts.handleDialog.submitSingle')
					}}
				</el-button>
			</template>
		</el-dialog>

		<!-- Edit Action Log Comment Dialog -->
		<el-dialog
			:model-value="editLogDialogVisible"
			:title="t('message.bubu.alerts.editLogDialog.title')"
			width="580px"
			@update:model-value="(v) => emit('update:editLogDialogVisible', v)"
		>
			<div v-if="editingLog" style="font-size: 12px; color: #6b7280; margin-bottom: 10px">
				{{
					t('message.bubu.alerts.editLogDialog.originalMeta', {
						actor: editingLog.actor_name,
						action: getActionTypeLabel(editingLog.action_type),
						time: editingLog.created_at,
					})
				}}
			</div>
			<MarkdownEditor
				:model-value="editLogComment"
				mode="compact"
				:rows="4"
				:placeholder="t('message.bubu.alerts.editLogDialog.placeholder')"
				@update:model-value="(v) => emit('update:editLogComment', v)"
			/>
			<div class="field-help">{{ t('message.bubu.alerts.editLogDialog.auditHelp') }}</div>
			<template #footer>
				<el-button @click="emit('update:editLogDialogVisible', false)">
					{{ t('message.bubu.domain.actions.cancel') }}
				</el-button>
				<el-button type="primary" :loading="editLogSaving" @click="emit('submit-edit-log')">
					{{ t('message.bubu.alerts.editLogDialog.saveBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<!-- Quick Silence Dialog -->
		<el-dialog
			:model-value="quickSilenceVisible"
			:title="t('message.bubu.alerts.quickSilence.dialogTitle')"
			width="460px"
			@update:model-value="(v) => emit('update:quickSilenceVisible', v)"
		>
			<el-form label-width="88px" v-if="selectedAlert">
				<el-form-item :label="t('message.bubu.alerts.quickSilence.alertLabel')">
					<div class="mono" style="font-size: 12px">{{ selectedAlert.title }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.alerts.quickSilence.hostLabel')" v-if="selectedAlert.host">
					<code class="mono">{{ selectedAlert.host }}</code>
				</el-form-item>
				<el-form-item :label="t('message.bubu.alerts.quickSilence.durationLabel')">
					<el-radio-group v-model="quickSilenceForm.durationHours">
						<el-radio-button :value="1">{{ t('message.bubu.domain.time.hours', { n: 1 }) }}</el-radio-button>
						<el-radio-button :value="2">{{ t('message.bubu.domain.time.hours', { n: 2 }) }}</el-radio-button>
						<el-radio-button :value="6">{{ t('message.bubu.domain.time.hours', { n: 6 }) }}</el-radio-button>
						<el-radio-button :value="24">{{ t('message.bubu.domain.time.hours', { n: 24 }) }}</el-radio-button>
					</el-radio-group>
				</el-form-item>
				<el-form-item :label="t('message.bubu.alerts.quickSilence.reasonLabel')" required>
					<el-input
						v-model="quickSilenceForm.reason"
						type="textarea"
						:rows="3"
						:placeholder="t('message.bubu.alerts.quickSilence.reasonPlaceholder')"
					/>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:quickSilenceVisible', false)">
					{{ t('message.bubu.domain.actions.cancel') }}
				</el-button>
				<el-button type="primary" @click="emit('submit-quick-silence')">
					{{ t('message.bubu.alerts.quickSilence.submitBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<!-- Add Label Dialog -->
		<el-dialog
			:model-value="addLabelVisible"
			:title="t('message.bubu.alerts.addLabel.dialogTitle')"
			width="400px"
			@update:model-value="(v) => emit('update:addLabelVisible', v)"
		>
			<el-form label-width="76px">
				<el-form-item :label="t('message.bubu.alerts.addLabel.keyLabel')" required>
					<el-input v-model="addLabelForm.key" :placeholder="t('message.bubu.alerts.addLabel.keyPlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.alerts.addLabel.valueLabel')" required>
					<el-input v-model="addLabelForm.value" :placeholder="t('message.bubu.alerts.addLabel.valuePlaceholder')" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:addLabelVisible', false)">
					{{ t('message.bubu.domain.actions.cancel') }}
				</el-button>
				<el-button type="primary" @click="emit('submit-add-label')">
					{{ t('message.bubu.alerts.addLabel.submitBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<!-- Merge Selected / Grouped Alerts into New Incident Dialog -->
		<el-dialog
			:model-value="mergeIncidentVisible"
			:title="t('message.bubu.alerts.mergeDialog.title', { count: mergeIncidentAlertIds.length })"
			width="520px"
			destroy-on-close
			@update:model-value="(v) => emit('update:mergeIncidentVisible', v)"
		>
			<el-form label-position="top">
				<el-form-item :label="t('message.bubu.alerts.mergeDialog.titleLabel')" required>
					<el-input
						v-model="mergeIncidentForm.title"
						maxlength="255"
						show-word-limit
						:placeholder="t('message.bubu.alerts.mergeDialog.titlePlaceholder')"
					/>
					<div class="field-help">{{ t('message.bubu.alerts.mergeDialog.titleHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.alerts.mergeDialog.severityLabel')">
					<el-select v-model="mergeIncidentForm.severity" style="width: 150px">
						<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="s" :value="s" />
					</el-select>
					<div class="field-help">{{ t('message.bubu.alerts.mergeDialog.severityHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.alerts.mergeDialog.descriptionLabel')">
					<MarkdownEditor
						v-model="mergeIncidentForm.description"
						mode="compact"
						:rows="4"
						:placeholder="t('message.bubu.alerts.mergeDialog.descriptionPlaceholder')"
					/>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:mergeIncidentVisible', false)">
					{{ t('message.bubu.domain.actions.cancel') }}
				</el-button>
				<el-button type="primary" :loading="mergeIncidentSaving" @click="emit('submit-merge-incident')">
					{{ t('message.bubu.alerts.mergeDialog.submitBtn', { count: mergeIncidentAlertIds.length }) }}
				</el-button>
			</template>
		</el-dialog>

		<!-- Attach Alert(s) to Existing Incident Dialog -->
		<el-dialog
			:model-value="attachIncidentVisible"
			:title="
				t('message.bubu.alerts.attachDialog.title', {
					target: attachContextLabel || t('message.bubu.alerts.attachDialog.defaultTarget'),
				})
			"
			width="480px"
			@update:model-value="(v) => emit('update:attachIncidentVisible', v)"
		>
			<el-empty v-if="openIncidents.length === 0" :description="t('message.bubu.alerts.attachDialog.empty')" />
			<el-form v-else label-position="top">
				<el-form-item :label="t('message.bubu.alerts.attachDialog.selectLabel')" required>
					<el-select
						:model-value="attachTargetIncidentId"
						filterable
						:placeholder="t('message.bubu.alerts.attachDialog.selectPlaceholder')"
						style="width: 100%"
						@update:model-value="(v) => emit('update:attachTargetIncidentId', v ?? null)"
					>
						<el-option
							v-for="inc in openIncidents"
							:key="inc.id"
							:label="`${inc.incident_no} [${inc.severity}] ${inc.title}`"
							:value="inc.id"
						/>
					</el-select>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="emit('update:attachIncidentVisible', false)">
					{{ t('message.bubu.domain.actions.cancel') }}
				</el-button>
				<el-button
					type="primary"
					:loading="attachingIncident"
					:disabled="!attachTargetIncidentId"
					@click="emit('submit-attach-incident')"
				>
					{{ t('message.bubu.alerts.attachDialog.submitBtn', { count: attachAlertIds.length }) }}
				</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.handle-policy-tip {
	display: flex;
	align-items: center;
	flex-wrap: wrap;
	gap: 6px;
	margin-bottom: 10px;
}
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 4px;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
