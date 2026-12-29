<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	changeEventApi,
	type ChangeEventItem,
	type ChangeEventStatus,
	type ChangeEventType,
} from '/@/api/bubusentry/insights';
import KeyValueEditor from '/@/components/bubusentry/KeyValueEditor.vue';

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
	canHandle: boolean;
	defaultOperator: string;
	typeOptions: Array<{ value: ChangeEventType; label: string; color: string }>;
}>();

const emit = defineEmits<{
	(e: 'saved'): void;
}>();

const { t } = useI18n();

const visible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);

const form = reactive({
	title: '',
	summary: '',
	change_type: 'deploy' as ChangeEventType,
	status: 'succeeded' as ChangeEventStatus,
	source: 'manual',
	service: '',
	env: 'prod',
	version: '',
	commit_sha: '',
	operator: '',
	external_id: '',
	external_url: '',
	occurred_at: '' as string,
	labels_json: {} as Record<string, string>,
});

let sessionSeq = 0;

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === props.getWorkspaceId() && reqScopeGen === props.getWorkspaceScopeGen();
}

function invalidateSession() {
	sessionSeq += 1;
	saving.value = false;
}

watch(
	visible,
	(val) => {
		if (!val) invalidateSession();
	},
	{ flush: 'sync' }
);

function resetWorkspaceState() {
	visible.value = false;
	invalidateSession();
	editingId.value = null;
}

function openCreate() {
	if (!props.canHandle) return;
	invalidateSession();
	editingId.value = null;
	form.title = '';
	form.summary = '';
	form.change_type = 'deploy';
	form.status = 'succeeded';
	form.source = 'manual';
	form.service = '';
	form.env = 'prod';
	form.version = '';
	form.commit_sha = '';
	form.operator = props.defaultOperator;
	form.external_id = '';
	form.external_url = '';
	form.occurred_at = new Date().toISOString();
	form.labels_json = {};
	visible.value = true;
}

function openEdit(row: ChangeEventItem) {
	if (!props.canHandle) return;
	invalidateSession();
	editingId.value = row.id;
	form.title = row.title;
	form.summary = row.summary || '';
	form.change_type = row.change_type;
	form.status = row.status;
	form.source = row.source || 'manual';
	form.service = row.service || '';
	form.env = row.env || '';
	form.version = row.version || '';
	form.commit_sha = row.commit_sha || '';
	form.operator = row.operator || '';
	form.external_id = row.external_id || '';
	form.external_url = row.external_url || '';
	form.occurred_at = row.occurred_at || new Date().toISOString();
	form.labels_json = { ...(row.labels_json || {}) };
	visible.value = true;
}

function close() {
	visible.value = false;
}

async function submitForm() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canHandle) return;
	if (!form.title.trim()) {
		ElMessage.warning(t('message.bubu.changes.titleRequired'));
		return;
	}
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = sessionSeq;
	const targetEditId = editingId.value;
	const payload: Partial<ChangeEventItem> = {
		title: form.title.trim(),
		summary: form.summary.trim(),
		change_type: form.change_type,
		status: form.status,
		source: form.source.trim() || 'manual',
		service: form.service.trim(),
		env: form.env.trim(),
		version: form.version.trim(),
		commit_sha: form.commit_sha.trim(),
		operator: form.operator.trim(),
		external_id: form.external_id.trim(),
		external_url: form.external_url.trim(),
		occurred_at: form.occurred_at || new Date().toISOString(),
		labels_json: { ...form.labels_json },
	};
	saving.value = true;
	try {
		if (targetEditId) {
			await changeEventApi.update(targetEditId, payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq) {
				ElMessage.success(t('message.bubu.changes.updatedMsg'));
			}
		} else {
			await changeEventApi.create(payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq) {
				ElMessage.success(t('message.bubu.changes.createdMsg'));
			}
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			if (mySession === sessionSeq) {
				visible.value = false;
			}
			emit('saved');
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq) {
			saving.value = false;
		}
	}
}

defineExpose({ openCreate, openEdit, close, resetWorkspaceState });
</script>

<template>
	<el-dialog
		v-model="visible"
		:title="editingId ? t('message.bubu.changes.editDialogTitle') : t('message.bubu.changes.createDialogTitle')"
		width="640px"
		destroy-on-close
	>
		<el-form label-position="top">
			<el-form-item :label="t('message.bubu.changes.fieldTitle')" required>
				<el-input v-model="form.title" :placeholder="t('message.bubu.changes.fieldTitlePlaceholder')" />
			</el-form-item>
			<el-row :gutter="12">
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.changes.fieldType')">
						<el-select v-model="form.change_type" style="width: 100%">
							<el-option v-for="opt in typeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.changes.fieldStatus')">
						<el-select v-model="form.status" style="width: 100%">
							<el-option :label="t('message.bubu.changes.statusSucceeded')" value="succeeded" />
							<el-option :label="t('message.bubu.changes.statusInProgress')" value="in_progress" />
							<el-option :label="t('message.bubu.changes.statusFailed')" value="failed" />
							<el-option :label="t('message.bubu.changes.statusRolledBack')" value="rolled_back" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.changes.fieldOccurredAt')">
						<el-date-picker
							v-model="form.occurred_at"
							type="datetime"
							value-format="YYYY-MM-DDTHH:mm:ss.SSSZ"
							style="width: 100%"
						/>
					</el-form-item>
				</el-col>
			</el-row>
			<el-row :gutter="12">
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.changes.fieldService')">
						<el-input v-model="form.service" :placeholder="t('message.bubu.changes.fieldServicePlaceholder')" />
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.changes.fieldEnv')">
						<el-input v-model="form.env" :placeholder="t('message.bubu.changes.fieldEnvPlaceholder')" />
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.changes.fieldOperator')">
						<el-input v-model="form.operator" :placeholder="t('message.bubu.changes.fieldOperatorPlaceholder')" />
					</el-form-item>
				</el-col>
			</el-row>
			<el-row :gutter="12">
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.changes.fieldVersion')">
						<el-input v-model="form.version" :placeholder="t('message.bubu.changes.fieldVersionPlaceholder')" />
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.changes.fieldCommitSha')">
						<el-input v-model="form.commit_sha" :placeholder="t('message.bubu.changes.fieldCommitShaPlaceholder')" />
					</el-form-item>
				</el-col>
				<el-col :span="8">
					<el-form-item :label="t('message.bubu.changes.fieldSource')">
						<el-input v-model="form.source" :placeholder="t('message.bubu.changes.fieldSourcePlaceholder')" />
					</el-form-item>
				</el-col>
			</el-row>
			<el-row :gutter="12">
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.changes.fieldExternalUrl')">
						<el-input v-model="form.external_url" :placeholder="t('message.bubu.changes.fieldExternalUrlPlaceholder')" />
					</el-form-item>
				</el-col>
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.changes.fieldExternalId')">
						<el-input v-model="form.external_id" :placeholder="t('message.bubu.changes.fieldExternalIdPlaceholder')" />
						<div class="field-help">{{ t('message.bubu.changes.fieldExternalIdHelp') }}</div>
					</el-form-item>
				</el-col>
			</el-row>
			<el-form-item :label="t('message.bubu.changes.fieldSummary')">
				<el-input
					v-model="form.summary"
					type="textarea"
					:rows="2"
					:placeholder="t('message.bubu.changes.fieldSummaryPlaceholder')"
				/>
			</el-form-item>
			<el-form-item :label="t('message.bubu.changes.fieldLabels')">
				<KeyValueEditor
					v-model="form.labels_json"
					:key-placeholder="t('message.bubu.changes.fieldLabelsKeyPlaceholder')"
					:value-placeholder="t('message.bubu.changes.fieldLabelsValuePlaceholder')"
				/>
				<div class="field-help">{{ t('message.bubu.changes.fieldLabelsHelp') }}</div>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="close">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="submitForm">{{ t('message.bubu.domain.actions.save') }}</el-button>
		</template>
	</el-dialog>
</template>

<style scoped>
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
