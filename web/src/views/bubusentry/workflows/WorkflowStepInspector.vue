<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { WorkflowActionMeta, WorkflowStepItem } from '/@/api/bubusentry/workflows';
import type { AiProviderItem } from '/@/api/bubusentry/aiops';
import type { NotificationChannelItem } from '/@/api/bubusentry/oncall';
import type { OutboundConnectorItem } from '/@/api/bubusentry/openplatform';
import type { StatusPageItem } from '/@/api/bubusentry/statuspage';
import type { TeamItem, WorkspaceMemberItem } from '/@/api/bubusentry/workspace';
import KeyValueEditor from '/@/components/bubusentry/KeyValueEditor.vue';
import { severityLabel } from '/@/utils/bubuDomainI18n';

defineProps<{
	selectedStep: WorkflowStepItem | null;
	selectedStepIndex: number;
	selectedActionMeta: WorkflowActionMeta | null;
	teams: TeamItem[];
	members: WorkspaceMemberItem[];
	channels: NotificationChannelItem[];
	aiProviders: AiProviderItem[];
	outboundConnectors: OutboundConnectorItem[];
	statusPages: StatusPageItem[];
	remotePoolLoading: {
		channels: boolean;
		aiProviders: boolean;
		connectors: boolean;
		statusPages: boolean;
	};
	searchChannels: (query?: string) => void;
	searchAiProviders: (query?: string) => void;
	searchConnectors: (query?: string) => void;
	searchStatusPages: (query?: string) => void;
}>();

const emit = defineEmits<{
	(e: 'remove', idx: number): void;
}>();

const { t } = useI18n();
const SEVERITY_OPTIONS = ['P0', 'P1', 'P2', 'P3', 'P4'];
</script>

<template>
	<aside class="inspector-pane">
		<template v-if="selectedStep">
			<div class="inspector-head">
				<div class="pane-title" style="margin: 0">
					{{
						t('message.bubu.workflows.inspectorTitle', {
							index: selectedStepIndex + 1,
							label: selectedActionMeta?.label || selectedStep.type,
						})
					}}
				</div>
				<el-button link type="danger" size="small" @click="emit('remove', selectedStepIndex)">
					{{ t('message.bubu.domain.actions.remove') }}
				</el-button>
			</div>
			<el-form label-position="top" size="small" style="margin-top: 10px">
				<el-form-item :label="t('message.bubu.workflows.fieldStepName')">
					<el-input v-model="selectedStep.name" />
				</el-form-item>

				<template v-if="selectedStep.type === 'set_severity'">
					<el-form-item :label="t('message.bubu.workflows.fieldTargetSeverity')">
						<el-select v-model="selectedStep.config.severity" placement="bottom-end" fit-input-width style="width: 100%">
							<el-option v-for="s in SEVERITY_OPTIONS" :key="s" :label="severityLabel(s)" :value="s" />
						</el-select>
					</el-form-item>
				</template>

				<template v-else-if="selectedStep.type === 'set_labels'">
					<el-form-item :label="t('message.bubu.workflows.fieldLabels')">
						<KeyValueEditor v-model="selectedStep.config.labels" />
					</el-form-item>
				</template>

				<template v-else-if="selectedStep.type === 'assign_owner'">
					<el-form-item :label="t('message.bubu.workflows.fieldTargetTeam')">
						<el-select v-model="selectedStep.config.team_id" placement="bottom-end" fit-input-width clearable style="width: 100%">
							<el-option v-for="team in teams" :key="team.id" :label="team.name" :title="team.name" :value="team.id" />
						</el-select>
					</el-form-item>
					<el-form-item :label="t('message.bubu.workflows.fieldTargetOwner')">
						<el-select v-model="selectedStep.config.user_id" placement="bottom-end" fit-input-width clearable filterable style="width: 100%">
							<el-option
								v-for="m in members"
								:key="m.user"
								:label="m.user_name || m.username"
								:title="m.user_name || m.username"
								:value="m.user"
							/>
						</el-select>
					</el-form-item>
					<el-form-item :label="t('message.bubu.workflows.fieldAssignComment')">
						<el-input
							v-model="selectedStep.config.comment"
							:placeholder="t('message.bubu.workflows.assignCommentPlaceholder')"
						/>
					</el-form-item>
				</template>

				<template v-else-if="selectedStep.type === 'launch_warroom'">
					<el-form-item :label="t('message.bubu.workflows.fieldImChannel')">
						<el-select
							v-model="selectedStep.config.channel_id"
							placement="bottom-end"
							fit-input-width
							clearable
							filterable
							remote
							:remote-method="searchChannels"
							:loading="remotePoolLoading.channels"
							:placeholder="t('message.bubu.workflows.searchChannelPlaceholder')"
							style="width: 100%"
						>
							<el-option
								v-for="c in channels"
								:key="c.id"
								:disabled="c.is_active === false || !(c.plugin_capabilities || []).includes('warroom')"
								:label="`${c.name} (${c.channel_type})${c.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : !(c.plugin_capabilities || []).includes('warroom') ? ' ' + t('message.bubu.workflows.tagNoWarroom') : ''}`"
								:title="`${c.name} (${c.channel_type})${c.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : !(c.plugin_capabilities || []).includes('warroom') ? ' ' + t('message.bubu.workflows.tagNoWarroom') : ''}`"
								:value="c.id"
							/>
						</el-select>
					</el-form-item>
					<el-form-item :label="t('message.bubu.workflows.fieldChatName')">
						<el-input
							v-model="selectedStep.config.chat_name"
							:placeholder="t('message.bubu.workflows.chatNamePlaceholder')"
						/>
					</el-form-item>
				</template>

				<template v-else-if="selectedStep.type === 'trigger_ai_diagnosis'">
					<el-alert
						type="info"
						:closable="false"
						show-icon
						style="margin-bottom: 10px"
						:title="t('message.bubu.workflows.aiQuotaAlert')"
					/>
					<el-form-item :label="t('message.bubu.workflows.fieldAiProvider')">
						<el-select
							v-model="selectedStep.config.provider_id"
							placement="bottom-end"
							fit-input-width
							clearable
							filterable
							remote
							:remote-method="searchAiProviders"
							:loading="remotePoolLoading.aiProviders"
							:placeholder="t('message.bubu.workflows.searchAiPlaceholder')"
							style="width: 100%"
						>
							<el-option
								v-for="p in aiProviders"
								:key="p.id"
								:label="`${p.name} (${p.model_name})${p.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : ''}`"
								:title="`${p.name} (${p.model_name})${p.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : ''}`"
								:value="p.id"
							/>
						</el-select>
					</el-form-item>
				</template>

				<template v-else-if="selectedStep.type === 'dispatch_outbound'">
					<el-form-item :label="t('message.bubu.workflows.fieldConnector')">
						<el-select
							v-model="selectedStep.config.connector_id"
							placement="bottom-end"
							fit-input-width
							clearable
							filterable
							remote
							:remote-method="searchConnectors"
							:loading="remotePoolLoading.connectors"
							:placeholder="t('message.bubu.workflows.searchConnectorPlaceholder')"
							style="width: 100%"
						>
							<el-option
								v-for="c in outboundConnectors"
								:key="c.id"
								:label="`${c.name} (${c.plugin_type})${c.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : ''}`"
								:title="`${c.name} (${c.plugin_type})${c.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : ''}`"
								:value="c.id"
							/>
						</el-select>
					</el-form-item>
				</template>

				<template v-else-if="selectedStep.type === 'create_status_draft'">
					<el-form-item :label="t('message.bubu.workflows.fieldStatusPage')">
						<el-select
							v-model="selectedStep.config.status_page_id"
							placement="bottom-end"
							fit-input-width
							clearable
							filterable
							remote
							:remote-method="searchStatusPages"
							:loading="remotePoolLoading.statusPages"
							:placeholder="t('message.bubu.workflows.searchStatusPagePlaceholder')"
							style="width: 100%"
						>
							<el-option
								v-for="p in statusPages"
								:key="p.id"
								:label="`${p.name}${p.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : ''}`"
								:title="`${p.name}${p.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : ''}`"
								:value="p.id"
							/>
						</el-select>
					</el-form-item>
					<el-form-item :label="t('message.bubu.workflows.fieldAiPolish')">
						<el-switch v-model="selectedStep.config.use_ai_polish" />
						<div v-if="selectedStep.config.use_ai_polish" class="field-help">
							{{ t('message.bubu.workflows.aiPolishHelp') }}
						</div>
					</el-form-item>
					<el-form-item
						:label="
							selectedStep.config.use_ai_polish
								? t('message.bubu.workflows.fieldFallbackTitle')
								: t('message.bubu.workflows.fieldDraftTitle')
						"
						:required="!selectedStep.config.use_ai_polish"
					>
						<el-input
							v-model="selectedStep.config.title_template"
							:placeholder="t('message.bubu.workflows.titleTemplatePlaceholder')"
						/>
					</el-form-item>
					<el-form-item
						:label="
							selectedStep.config.use_ai_polish
								? t('message.bubu.workflows.fieldFallbackMessage')
								: t('message.bubu.workflows.fieldDraftMessage')
						"
						:required="!selectedStep.config.use_ai_polish"
					>
						<el-input
							v-model="selectedStep.config.message_template"
							type="textarea"
							:rows="3"
							:placeholder="t('message.bubu.workflows.messageTemplatePlaceholder')"
						/>
						<div class="field-help">
							{{
								t('message.bubu.workflows.templateVariablesHelp', {
									vars: '{title} / {severity} / {incident_no}',
								})
							}}
						</div>
					</el-form-item>
					<el-form-item
						:label="
							selectedStep.config.use_ai_polish
								? t('message.bubu.workflows.fieldFallbackImpact')
								: t('message.bubu.workflows.fieldDefaultImpact')
						"
						:required="!selectedStep.config.use_ai_polish"
					>
						<el-select
							v-model="selectedStep.config.impact"
							placement="bottom-end"
							fit-input-width
							clearable
							:placeholder="t('message.bubu.workflows.impactPlaceholder')"
							style="width: 100%"
						>
							<el-option :label="t('message.bubu.workflows.impactMinor')" value="minor" />
							<el-option :label="t('message.bubu.workflows.impactMajor')" value="major" />
							<el-option :label="t('message.bubu.workflows.impactCritical')" value="critical" />
							<el-option :label="t('message.bubu.workflows.impactMaintenance')" value="maintenance" />
						</el-select>
					</el-form-item>
				</template>

				<template v-else-if="selectedStep.type === 'send_notification'">
					<el-form-item :label="t('message.bubu.workflows.fieldNotifyChannel')">
						<el-select
							v-model="selectedStep.config.channel_id"
							placement="bottom-end"
							fit-input-width
							clearable
							filterable
							remote
							:remote-method="searchChannels"
							:loading="remotePoolLoading.channels"
							:placeholder="t('message.bubu.workflows.searchNotifyChannelPlaceholder')"
							style="width: 100%"
						>
							<el-option
								v-for="c in channels"
								:key="c.id"
								:disabled="c.is_active === false"
								:label="`${c.name} (${c.channel_type})${c.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : ''}`"
								:title="`${c.name} (${c.channel_type})${c.is_active === false ? ' ' + t('message.bubu.workflows.tagDisabled') : ''}`"
								:value="c.id"
							/>
						</el-select>
					</el-form-item>
					<el-form-item :label="t('message.bubu.workflows.fieldCustomMessage')">
						<el-input v-model="selectedStep.config.message" type="textarea" :rows="3" />
					</el-form-item>
				</template>

				<el-form-item :label="t('message.bubu.workflows.fieldErrorPolicy')">
					<el-switch
						v-model="selectedStep.continue_on_error"
						:active-text="t('message.bubu.workflows.continueOnErrorActive')"
						:inactive-text="t('message.bubu.workflows.continueOnErrorInactive')"
					/>
				</el-form-item>
			</el-form>
		</template>
		<el-empty v-else :description="t('message.bubu.workflows.inspectorEmpty')" :image-size="60" />
	</aside>
</template>

<style scoped lang="scss">
.inspector-pane {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 10px;
	padding: 12px;
	overflow-y: auto;
}
.inspector-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin-bottom: 10px;
}
.pane-title {
	font-size: 13px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.field-help {
	font-size: 11.5px;
	color: var(--ah-ink-muted, #64748b);
	line-height: 1.45;
	margin-top: 4px;
}
</style>
