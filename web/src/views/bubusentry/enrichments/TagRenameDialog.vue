<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { enrichmentApi } from '/@/api/bubusentry/enrichment';

const props = defineProps<{
	canConfigure?: boolean;
	getWorkspaceId?: () => number | null;
	getWorkspaceScopeGen?: () => number;
}>();

const emit = defineEmits<{
	(e: 'renamed', createdRule: boolean): void;
}>();

const { t } = useI18n();
const canConfigureEffective = computed(() => Boolean(props.canConfigure));

const renameDialogVisible = ref(false);
const renameSubmitting = ref(false);
const renameForm = reactive({
	old_key: '',
	old_value: '',
	new_key: '',
	new_value: '',
	include_closed: false,
	update_definition: true,
	create_mapping_rule: false,
	mapping_rule_name: '',
	mapping_rule_priority: 50,
	mapping_rule_overwrite: true,
	mapping_rule_is_active: true,
	mapping_rule_stop_on_match: false,
});

let sessionSeq = 0;

function currentWsId(): number | null {
	return props.getWorkspaceId ? props.getWorkspaceId() : null;
}

function currentScopeGen(): number {
	return props.getWorkspaceScopeGen ? props.getWorkspaceScopeGen() : 0;
}

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId === currentWsId() && reqScopeGen === currentScopeGen();
}

watch(
	renameDialogVisible,
	(val) => {
		if (!val) {
			sessionSeq += 1;
			renameSubmitting.value = false;
		}
	},
	{ flush: 'sync' }
);

watch(canConfigureEffective, (allowed) => {
	if (!allowed) {
		renameForm.create_mapping_rule = false;
	}
});

function close() {
	sessionSeq += 1;
	renameSubmitting.value = false;
	renameDialogVisible.value = false;
}

function resetWorkspaceState() {
	close();
	renameForm.old_key = '';
	renameForm.old_value = '';
	renameForm.new_key = '';
	renameForm.new_value = '';
	renameForm.create_mapping_rule = false;
	renameForm.mapping_rule_name = '';
	renameForm.mapping_rule_priority = 50;
	renameForm.mapping_rule_overwrite = true;
	renameForm.mapping_rule_is_active = true;
	renameForm.mapping_rule_stop_on_match = false;
}

function open(row: { label_key: string; label_value: string }) {
	if (props.getWorkspaceId && !currentWsId()) return;
	sessionSeq += 1;
	renameSubmitting.value = false;
	renameForm.old_key = row.label_key;
	renameForm.old_value = row.label_value;
	renameForm.new_key = row.label_key;
	renameForm.new_value = row.label_value;
	renameForm.include_closed = false;
	renameForm.update_definition = true;
	renameForm.create_mapping_rule = false;
	renameForm.mapping_rule_name = '';
	renameForm.mapping_rule_priority = 50;
	renameForm.mapping_rule_overwrite = true;
	renameForm.mapping_rule_is_active = true;
	renameForm.mapping_rule_stop_on_match = false;
	renameDialogVisible.value = true;
}

async function submitRenameTag() {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	if (!renameForm.old_key.trim() || !renameForm.new_key.trim()) {
		ElMessage.warning(t('message.bubu.tagDialog.renameKeyRequired'));
		return;
	}
	if (renameForm.old_value.trim() && !renameForm.new_value.trim()) {
		ElMessage.warning(t('message.bubu.tagDialog.renameValRequired'));
		return;
	}
	const reqScopeGen = currentScopeGen();
	const mySession = sessionSeq;
	const createRule = canConfigureEffective.value && renameForm.create_mapping_rule;
	renameSubmitting.value = true;
	try {
		const res = await enrichmentApi.renameTag({
			old_key: renameForm.old_key.trim(),
			old_value: renameForm.old_value.trim(),
			new_key: renameForm.new_key.trim(),
			new_value: renameForm.new_value.trim(),
			include_closed: renameForm.include_closed,
			update_definition: renameForm.update_definition,
			create_mapping_rule: createRule,
			mapping_rule_name: createRule ? renameForm.mapping_rule_name.trim() : '',
			...(createRule
				? {
						mapping_rule_priority: renameForm.mapping_rule_priority,
						mapping_rule_overwrite: renameForm.mapping_rule_overwrite,
						mapping_rule_is_active: renameForm.mapping_rule_is_active,
						mapping_rule_stop_on_match: renameForm.mapping_rule_stop_on_match,
				  }
				: {}),
		});
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq) {
			ElMessage.success(
				res.mapping_rule_id
					? t('message.bubu.tagDialog.renameDoneWithRuleMsg', { count: res.updated_alert_count })
					: t('message.bubu.tagDialog.renameDoneMsg', { count: res.updated_alert_count })
			);
			renameDialogVisible.value = false;
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			emit('renamed', Boolean(res.mapping_rule_id));
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq) {
			renameSubmitting.value = false;
		}
	}
}

defineExpose({ open, close, resetWorkspaceState });
</script>

<template>
	<el-dialog v-model="renameDialogVisible" :title="t('message.bubu.tagDialog.renameTitle')" width="560px">
		<el-alert
			type="info"
			:closable="false"
			style="margin-bottom: 14px"
			:title="t('message.bubu.tagDialog.renameAlert')"
		/>
		<el-form label-width="110px" size="default">
			<el-form-item :label="t('message.bubu.tagDialog.renameOldKeyLabel')" required>
				<el-input v-model="renameForm.old_key" :placeholder="t('message.bubu.tagDialog.renameOldKeyPlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.tagDialog.renameOldValLabel')">
				<el-input v-model="renameForm.old_value" :placeholder="t('message.bubu.tagDialog.renameOldValPlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.tagDialog.renameNewKeyLabel')" required>
				<el-input v-model="renameForm.new_key" :placeholder="t('message.bubu.tagDialog.renameNewKeyPlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.tagDialog.renameNewValLabel')" :required="Boolean(renameForm.old_value)">
				<el-input v-model="renameForm.new_value" :placeholder="t('message.bubu.tagDialog.renameNewValPlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.tagDialog.renameScopeLabel')">
				<el-checkbox v-model="renameForm.include_closed">{{ t('message.bubu.tagDialog.renameIncludeClosed') }}</el-checkbox>
			</el-form-item>
			<el-form-item :label="t('message.bubu.tagDialog.renameSyncDefLabel')">
				<el-checkbox v-model="renameForm.update_definition">{{ t('message.bubu.tagDialog.renameSyncDef') }}</el-checkbox>
			</el-form-item>
			<el-form-item v-if="canConfigureEffective" :label="t('message.bubu.tagDialog.renameRuleLabel')">
				<el-checkbox v-model="renameForm.create_mapping_rule">
					{{ t('message.bubu.tagDialog.renameCreateRule') }}
				</el-checkbox>
			</el-form-item>
			<template v-if="canConfigureEffective && renameForm.create_mapping_rule">
				<el-form-item :label="t('message.bubu.tagDialog.renameRuleNameLabel')">
					<el-input
						v-model="renameForm.mapping_rule_name"
						:placeholder="t('message.bubu.tagDialog.renameRuleNamePlaceholder')"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.tagDialog.renameRulePriorityLabel')">
					<el-input-number v-model="renameForm.mapping_rule_priority" :min="1" :max="9999" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.tagDialog.renameRuleOptionsLabel')">
					<div style="display: flex; flex-direction: column; gap: 4px">
						<el-checkbox v-model="renameForm.mapping_rule_overwrite">
							{{ t('message.bubu.tagDialog.renameRuleOverwrite') }}
						</el-checkbox>
						<el-checkbox v-model="renameForm.mapping_rule_is_active">
							{{ t('message.bubu.tagDialog.renameRuleActive') }}
						</el-checkbox>
						<el-checkbox v-model="renameForm.mapping_rule_stop_on_match">
							{{ t('message.bubu.tagDialog.renameRuleStopOnMatch') }}
						</el-checkbox>
					</div>
				</el-form-item>
			</template>
		</el-form>
		<template #footer>
			<el-button @click="renameDialogVisible = false">{{ t('message.bubu.common.cancel') }}</el-button>
			<el-button type="primary" :loading="renameSubmitting" @click="submitRenameTag">
				{{ t('message.bubu.tagDialog.renameSubmitBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>
