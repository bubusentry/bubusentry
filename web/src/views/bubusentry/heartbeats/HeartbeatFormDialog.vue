<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { heartbeatApi, type AlertSeverity, type HeartbeatMonitorItem } from '/@/api/bubusentry/alert';

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
	canConfigure: boolean;
}>();

const emit = defineEmits<{
	(e: 'updated'): void;
	(e: 'created', item: HeartbeatMonitorItem): void;
}>();

const { t } = useI18n();

const visible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);
const labelRows = ref<Array<{ key: string; value: string }>>([]);

const form = reactive({
	name: '',
	description: '',
	interval_seconds: 300,
	grace_seconds: 60,
	require_token: true,
	alert_on_never_pinged: false,
	alert_title: '',
	alert_severity: 'P1' as AlertSeverity,
	is_active: true,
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
	if (!props.canConfigure) return;
	invalidateSession();
	editingId.value = null;
	form.name = '';
	form.description = '';
	form.interval_seconds = 300;
	form.grace_seconds = 60;
	form.require_token = true;
	form.alert_on_never_pinged = false;
	form.alert_title = '';
	form.alert_severity = 'P1';
	form.is_active = true;
	labelRows.value = [{ key: 'service', value: '' }];
	visible.value = true;
}

function openEdit(row: HeartbeatMonitorItem) {
	if (!props.canConfigure) return;
	invalidateSession();
	editingId.value = row.id;
	form.name = row.name;
	form.description = row.description || '';
	form.interval_seconds = row.interval_seconds;
	form.grace_seconds = row.grace_seconds;
	form.require_token = row.require_token;
	form.alert_on_never_pinged = row.alert_on_never_pinged;
	form.alert_title = row.alert_title || '';
	form.alert_severity = row.alert_severity;
	form.is_active = row.is_active;
	const entries = Object.entries(row.labels_json || {});
	labelRows.value = entries.length > 0 ? entries.map(([key, value]) => ({ key, value })) : [{ key: 'service', value: '' }];
	visible.value = true;
}

function close() {
	visible.value = false;
}

async function submitForm() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	if (!form.name.trim()) {
		ElMessage.warning(t('message.bubu.heartbeats.msgNameRequired'));
		return;
	}
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = sessionSeq;
	const targetEditId = editingId.value;
	const labels: Record<string, string> = {};
	for (const row of labelRows.value) {
		const k = row.key.trim();
		const v = row.value.trim();
		if (k && v) labels[k] = v;
	}
	const payload: Partial<HeartbeatMonitorItem> = {
		name: form.name.trim(),
		description: form.description.trim(),
		interval_seconds: form.interval_seconds,
		grace_seconds: form.grace_seconds,
		require_token: form.require_token,
		alert_on_never_pinged: form.alert_on_never_pinged,
		alert_title: form.alert_title.trim(),
		alert_severity: form.alert_severity,
		is_active: form.is_active,
		labels_json: labels,
	};
	saving.value = true;
	try {
		if (targetEditId) {
			await heartbeatApi.update(targetEditId, payload);
			if (isScopeValid(reqWsId, reqScopeGen)) {
				if (mySession === sessionSeq) {
					ElMessage.success(t('message.bubu.heartbeats.msgUpdated'));
					visible.value = false;
				}
				emit('updated');
			}
		} else {
			const created = await heartbeatApi.create(payload);
			if (isScopeValid(reqWsId, reqScopeGen)) {
				if (mySession === sessionSeq) {
					ElMessage.success(t('message.bubu.heartbeats.msgCreated'));
					visible.value = false;
					emit('created', created);
				} else {
					emit('updated');
				}
			}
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
		:title="editingId ? t('message.bubu.heartbeats.editTitle') : t('message.bubu.heartbeats.createTitle')"
		width="660px"
	>
		<el-form label-width="135px">
			<el-form-item :label="t('message.bubu.heartbeats.fieldName')" required>
				<el-input v-model="form.name" :placeholder="t('message.bubu.heartbeats.fieldNamePlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.heartbeats.fieldDesc')">
				<el-input v-model="form.description" :placeholder="t('message.bubu.heartbeats.fieldDescPlaceholder')" />
			</el-form-item>
			<el-row :gutter="12">
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.heartbeats.fieldInterval')" required>
						<el-input-number v-model="form.interval_seconds" :min="10" :max="2592000" style="width: 100%" />
					</el-form-item>
				</el-col>
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.heartbeats.fieldGrace')">
						<el-input-number v-model="form.grace_seconds" :min="0" :max="604800" style="width: 100%" />
					</el-form-item>
				</el-col>
			</el-row>
			<el-row :gutter="12">
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.heartbeats.fieldSeverity')">
						<el-select v-model="form.alert_severity" style="width: 100%">
							<el-option :label="t('message.bubu.domain.severity.P0')" value="P0" />
							<el-option :label="t('message.bubu.domain.severity.P1')" value="P1" />
							<el-option :label="t('message.bubu.domain.severity.P2')" value="P2" />
							<el-option :label="t('message.bubu.domain.severity.P3')" value="P3" />
							<el-option :label="t('message.bubu.domain.severity.P4')" value="P4" />
						</el-select>
					</el-form-item>
				</el-col>
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.heartbeats.fieldRequireToken')">
						<el-switch v-model="form.require_token" :active-text="t('message.bubu.heartbeats.fieldRequireTokenText')" />
					</el-form-item>
				</el-col>
			</el-row>
			<el-form-item :label="t('message.bubu.heartbeats.fieldAlertTitle')">
				<el-input v-model="form.alert_title" :placeholder="t('message.bubu.heartbeats.fieldAlertTitlePlaceholder')" />
				<div class="field-help">{{ t('message.bubu.heartbeats.fieldAlertTitleHelp') }}</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.heartbeats.fieldLabels')">
				<div style="width: 100%; display: flex; flex-direction: column; gap: 6px">
					<div v-for="(lr, idx) in labelRows" :key="idx" style="display: flex; gap: 6px">
						<el-input v-model="lr.key" :placeholder="t('message.bubu.heartbeats.labelKeyPlaceholder')" style="width: 180px" />
						<el-input v-model="lr.value" :placeholder="t('message.bubu.heartbeats.labelValuePlaceholder')" />
						<el-button link type="danger" @click="labelRows.splice(idx, 1)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
					</div>
					<div>
						<el-button size="small" @click="labelRows.push({ key: '', value: '' })">
							{{ t('message.bubu.heartbeats.addLabelBtn') }}
						</el-button>
					</div>
				</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.heartbeats.fieldAlertNeverPinged')">
				<el-checkbox v-model="form.alert_on_never_pinged">
					{{ t('message.bubu.heartbeats.fieldAlertNeverPingedDesc') }}
				</el-checkbox>
			</el-form-item>
			<el-form-item :label="t('message.bubu.heartbeats.fieldActive')">
				<el-switch v-model="form.is_active" />
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="close">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="submitForm">
				{{ editingId ? t('message.bubu.heartbeats.saveChangesBtn') : t('message.bubu.heartbeats.createSubmitBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 4px;
	line-height: 1.4;
}
</style>
