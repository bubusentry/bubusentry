<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { NoticeImpact, NoticeStatus, StatusComponentItem, StatusPageItem } from '/@/api/bubusentry/statuspage';

export interface StatusPublishFormState {
	status_page: number | null;
	affected_component_ids: number[];
	status: NoticeStatus;
	impact: NoticeImpact;
	title: string;
	initial_message: string;
	sync_component_status: boolean;
	notify_subscribers: boolean;
}

defineProps<{
	modelValue: boolean;
	statusPages: StatusPageItem[];
	statusPageComps: StatusComponentItem[];
	form: StatusPublishFormState;
	polishing: boolean;
	publishing: boolean;
}>();

const emit = defineEmits<{
	(e: 'update:modelValue', val: boolean): void;
	(e: 'page-change', pageId: number): void;
	(e: 'ai-polish'): void;
	(e: 'submit'): void;
}>();

const { t } = useI18n();
</script>

<template>
	<el-dialog
		:model-value="modelValue"
		:title="t('message.bubu.incidents.dialogs.statusPublish.title')"
		width="620px"
		destroy-on-close
		@update:model-value="(val: boolean) => emit('update:modelValue', val)"
	>
		<el-alert
			type="warning"
			:closable="false"
			show-icon
			:title="t('message.bubu.incidents.dialogs.statusPublish.isolationAlert')"
			style="margin-bottom: 14px"
		/>
		<el-form label-width="115px">
			<el-form-item :label="t('message.bubu.incidents.dialogs.statusPublish.targetPage')" required>
				<el-select
					v-model="form.status_page"
					style="width: 100%"
					@change="(v: number) => emit('page-change', v)"
				>
					<el-option v-for="p in statusPages" :key="p.id" :label="`${p.name} (/status/${p.slug})`" :value="p.id" />
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.incidents.dialogs.statusPublish.affectedComponents')">
				<el-select
					v-model="form.affected_component_ids"
					multiple
					:placeholder="t('message.bubu.incidents.dialogs.statusPublish.affectedComponentsPlaceholder')"
					style="width: 100%"
				>
					<el-option v-for="c in statusPageComps" :key="c.id" :label="`${c.group_name} / ${c.name}`" :value="c.id" />
				</el-select>
			</el-form-item>
			<el-row :gutter="12">
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.incidents.dialogs.statusPublish.stage')">
						<el-select v-model="form.status" style="width: 100%">
							<el-option :label="t('message.bubu.incidents.dialogs.statusPublish.stageInvestigating')" value="investigating" />
							<el-option :label="t('message.bubu.incidents.dialogs.statusPublish.stageIdentified')" value="identified" />
							<el-option :label="t('message.bubu.incidents.dialogs.statusPublish.stageMonitoring')" value="monitoring" />
							<el-option :label="t('message.bubu.incidents.dialogs.statusPublish.stageResolved')" value="resolved" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.incidents.dialogs.statusPublish.impact')">
						<el-select v-model="form.impact" style="width: 100%">
							<el-option :label="t('message.bubu.incidents.dialogs.statusPublish.impactMinor')" value="minor" />
							<el-option :label="t('message.bubu.incidents.dialogs.statusPublish.impactMajor')" value="major" />
							<el-option :label="t('message.bubu.incidents.dialogs.statusPublish.impactCritical')" value="critical" />
							<el-option :label="t('message.bubu.incidents.dialogs.statusPublish.impactMaintenance')" value="maintenance" />
						</el-select>
					</el-form-item>
				</el-col>
			</el-row>
			<el-form-item :label="t('message.bubu.incidents.dialogs.statusPublish.aiPolishLabel')">
				<el-button type="primary" plain :loading="polishing" @click="emit('ai-polish')">
					{{ t('message.bubu.incidents.dialogs.statusPublish.aiPolishBtn') }}
				</el-button>
			</el-form-item>
			<el-form-item :label="t('message.bubu.incidents.dialogs.statusPublish.externalTitle')" required>
				<el-input
					v-model="form.title"
					:placeholder="t('message.bubu.incidents.dialogs.statusPublish.externalTitlePlaceholder')"
				/>
			</el-form-item>
			<el-form-item :label="t('message.bubu.incidents.dialogs.statusPublish.externalMessage')" required>
				<el-input
					v-model="form.initial_message"
					type="textarea"
					:rows="4"
					:placeholder="t('message.bubu.incidents.dialogs.statusPublish.externalMessagePlaceholder')"
				/>
			</el-form-item>
			<el-form-item :label="t('message.bubu.incidents.dialogs.statusPublish.syncOptions')">
				<el-checkbox v-model="form.sync_component_status">
					{{ t('message.bubu.incidents.dialogs.statusPublish.syncComponents') }}
				</el-checkbox>
				<el-checkbox v-model="form.notify_subscribers">
					{{ t('message.bubu.incidents.dialogs.statusPublish.notifySubscribers') }}
				</el-checkbox>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="emit('update:modelValue', false)">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="publishing" @click="emit('submit')">
				{{ t('message.bubu.incidents.dialogs.statusPublish.confirmPublish') }}
			</el-button>
		</template>
	</el-dialog>
</template>
