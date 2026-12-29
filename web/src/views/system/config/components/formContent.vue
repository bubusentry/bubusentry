<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { FormInstance } from 'element-plus';
import * as api from '../api';
import { getStaticConfigSettingOptions } from '/@/utils/systemEnums';
import { successMessage, errorMessage } from '/@/utils/message';
import crudTable from './components/crudTable.vue';

const props = defineProps<{
	options: Record<string, any>;
	editableTabsItem: Record<string, any>;
}>();

const emit = defineEmits<{
	(e: 'refresh'): void;
}>();

const { t } = useI18n();
const loading = ref(false);
const saving = ref(false);
const formRef = ref<FormInstance>();
const formData = ref<Record<string, any>>({});
const formList = ref<Array<Record<string, any>>>([]);
const clearFlags = reactive<Record<string, boolean>>({});

const resolveItemRules = (item: any) => {
	const rawRules = Array.isArray(item?.rule) ? item.rule : [];
	if (item?.is_sensitive || item?.form_item_type_label === 'switch' || item?.form_item_type === 9) {
		// Allow keeping existing secret blank, explicitly clearing it, or saving boolean switches set to false
		return rawRules.filter((r: any) => !r?.required);
	}
	return rawRules;
};

function resolveSelectOptions(item: any): Array<{ label: string; value: any }> {
	const builtIn = getStaticConfigSettingOptions(item?.setting);
	if (builtIn.length > 0) return builtIn;
	if (Array.isArray(item?.data_options) && item.data_options.length > 0) {
		return item.data_options.map((opt: any) => ({
			label: String(opt?.label ?? opt?.value ?? ''),
			value: opt?.value,
		}));
	}
	return [];
}

async function getInit() {
	if (!props.options?.id) return;
	loading.value = true;
	try {
		const res: any = await api.GetList({ parent: props.options.id, limit: 999 });
		const data = Array.isArray(res?.data) ? res.data : [];
		formList.value = data.map((item: any) => ({ ...item, edit: false, new_key: item.key }));
		Object.keys(clearFlags).forEach((k) => delete clearFlags[k]);
		const nextData: Record<string, any> = {};
		for (const item of data) {
			const key = item.key;
			if (item.is_sensitive && ['text', 'textarea'].includes(item.form_item_type_label)) {
				// Never populate masked placeholders into inputs; blank preserves secret, clear_value clears explicitly
				nextData[key] = '';
				clearFlags[key] = false;
			} else if (item.value !== undefined && item.value !== null && item.value !== '') {
				nextData[key] = item.value;
			} else if ([5, 11, 12, 14].includes(item.form_item_type)) {
				nextData[key] = Array.isArray(item.value) ? item.value : [];
			} else {
				nextData[key] = item.value;
			}
		}
		formData.value = nextData;
	} finally {
		loading.value = false;
	}
}

async function onSubmit() {
	if (!formRef.value) return;
	const valid = await formRef.value.validate().catch(() => false);
	if (!valid) return;

	const payloadList = formList.value.map((item: any) => {
		const nextItem: Record<string, any> = { ...item };
		delete nextItem.edit;
		delete nextItem.new_key;
		const key = item.key;
		if (item.is_sensitive && ['text', 'textarea'].includes(item.form_item_type_label)) {
			const wantClear = Boolean(clearFlags[key]);
			nextItem.clear_value = wantClear;
			nextItem.value = wantClear ? '' : formData.value[key] || '';
		} else if (Object.prototype.hasOwnProperty.call(formData.value, key)) {
			nextItem.value = formData.value[key];
		}
		return nextItem;
	});

	saving.value = true;
	try {
		await api.saveContent(payloadList);
		successMessage(t('message.bubu.domain.feedback.saveSuccess'));
		await getInit();
		emit('refresh');
	} finally {
		saving.value = false;
	}
}

function onEdit(index: number) {
	formList.value[index].edit = true;
	formList.value[index].new_key = formList.value[index].key;
}

async function onEditSave(item: any) {
	const nextKey = String(item.new_key || '').trim();
	if (!nextKey) {
		errorMessage(t('message.bubu.sysConfigDict.config.keyRequired'));
		return;
	}
	const payload: Record<string, any> = { ...item, key: nextKey };
	delete payload.edit;
	delete payload.new_key;
	await api.UpdateObj(payload);
	successMessage(t('message.bubu.domain.feedback.updateSuccess'));
	await getInit();
	emit('refresh');
}

async function onDelRow(item: any) {
	await api.DelObj(item.id);
	successMessage(t('message.bubu.domain.feedback.deleteSuccess'));
	await getInit();
	emit('refresh');
}

watch(
	() => props.options?.id,
	(id) => {
		if (id) getInit();
	},
	{ immediate: true }
);

defineExpose({ getInit });
</script>

<template>
	<div v-loading="loading" class="cfg-group-wrap">
		<div v-if="formList.length === 0 && !loading" class="cfg-empty">
			<el-empty :description="t('message.bubu.systemAdmin.config.emptyGroupHint')" :image-size="60" />
		</div>
		<template v-else>
			<div class="cfg-table-head">
				<div>{{ t('message.bubu.sysConfigDict.config.varTitle') }}</div>
				<div>{{ t('message.bubu.sysConfigDict.config.varName') }}</div>
				<div>{{ t('message.bubu.sysConfigDict.config.varValue') }}</div>
				<div class="cfg-center">{{ t('message.bubu.sysConfigDict.config.frontendVisible') }}</div>
				<div class="cfg-center">{{ t('message.bubu.sysConfigDict.common.actions') }}</div>
			</div>

			<el-form ref="formRef" :model="formData" label-width="0px" class="cfg-form-list">
				<el-form-item
					v-for="(item, index) in formList"
					:key="item.id || item.key || index"
					:prop="item.form_item_type_label === 'array' ? '' : item.key"
					:rules="resolveItemRules(item)"
					class="cfg-row-item"
					@dblclick="onEdit(index)"
				>
					<div class="cfg-row-grid">
						<!-- Title -->
						<div class="cfg-cell">
							<el-input
								v-if="item.edit"
								v-model="item.title"
								size="small"
								:placeholder="t('message.bubu.sysConfigDict.config.titlePlaceholder')"
							/>
							<span v-else class="cfg-label-text">{{ item.title }}</span>
						</div>

						<!-- Variable key -->
						<div class="cfg-cell">
							<el-input
								v-if="item.edit"
								v-model="item.new_key"
								size="small"
								:placeholder="t('message.bubu.sysConfigDict.config.varKeyPlaceholder')"
							>
								<template #prepend>{{ editableTabsItem.key }}.</template>
							</el-input>
							<code v-else class="cfg-key-code">{{ editableTabsItem.key }}.{{ item.key }}</code>
						</div>

						<!-- Value input -->
						<div class="cfg-cell">
							<!-- Sensitive text/textarea -->
							<div
								v-if="item.is_sensitive && ['text', 'textarea'].includes(item.form_item_type_label)"
								class="cfg-secret-wrap"
							>
								<el-input
									v-model="formData[item.key]"
									type="password"
									show-password
									autocomplete="new-password"
									:disabled="Boolean(clearFlags[item.key])"
									:placeholder="
										item.has_value
											? t('message.bubu.sysConfigDict.config.secretStoredPlaceholder')
											: item.placeholder || t('message.bubu.sysConfigDict.config.valuePlaceholder')
									"
									clearable
									style="flex: 1"
								/>
								<el-checkbox
									v-if="item.has_value"
									v-model="clearFlags[item.key]"
									@change="(checked: any) => { if (checked) formData[item.key] = ''; }"
								>
									{{ t('message.bubu.sysConfigDict.config.clearSavedSecret') }}
								</el-checkbox>
							</div>

							<!-- Plain text / textarea -->
							<el-input
								v-else-if="['text', 'textarea'].includes(item.form_item_type_label)"
								v-model="formData[item.key]"
								:type="item.form_item_type_label"
								:rows="item.form_item_type_label === 'textarea' ? 2 : undefined"
								:placeholder="item.placeholder || t('message.bubu.sysConfigDict.config.valuePlaceholder')"
								clearable
							/>

							<!-- Number -->
							<el-input-number v-else-if="item.form_item_type_label === 'number'" v-model="formData[item.key]" :min="0" />

							<!-- Date / DateTime / Time -->
							<el-date-picker
								v-else-if="['datetime', 'date', 'time'].includes(item.form_item_type_label)"
								v-model="formData[item.key]"
								:type="item.form_item_type_label"
								:placeholder="item.placeholder"
							/>

							<!-- Select -->
							<el-select
								v-else-if="item.form_item_type_label === 'select'"
								v-model="formData[item.key]"
								:placeholder="item.placeholder || t('message.bubu.sysConfigDict.config.selectPlaceholder')"
								clearable
								style="width: 100%"
							>
								<el-option
									v-for="opt in resolveSelectOptions(item)"
									:key="String(opt.value)"
									:label="opt.label"
									:value="opt.value"
								/>
							</el-select>

							<!-- Checkbox -->
							<el-checkbox-group v-else-if="item.form_item_type_label === 'checkbox'" v-model="formData[item.key]">
								<el-checkbox
									v-for="opt in resolveSelectOptions(item)"
									:key="String(opt.value)"
									:label="opt.value"
									:value="opt.value"
								>
									{{ opt.label }}
								</el-checkbox>
							</el-checkbox-group>

							<!-- Radio -->
							<el-radio-group v-else-if="item.form_item_type_label === 'radio'" v-model="formData[item.key]">
								<el-radio
									v-for="opt in resolveSelectOptions(item)"
									:key="String(opt.value)"
									:label="opt.value"
									:value="opt.value"
								>
									{{ opt.label }}
								</el-radio>
							</el-radio-group>

							<!-- Switch -->
							<el-switch v-else-if="item.form_item_type_label === 'switch'" v-model="formData[item.key]" />

							<!-- Image / File URL -->
							<el-input
								v-else-if="['img', 'imgs', 'file'].includes(item.form_item_type_label)"
								v-model="formData[item.key]"
								:placeholder="item.placeholder || t('message.bubu.systemAdmin.config.urlInputPlaceholder')"
								clearable
							/>

							<!-- Structured Key-Value Array -->
							<crudTable v-else-if="item.form_item_type_label === 'array'" v-model="formData[item.key]" />

							<!-- Generic fallback -->
							<el-input
								v-else
								v-model="formData[item.key]"
								:placeholder="item.placeholder || t('message.bubu.sysConfigDict.config.valuePlaceholder')"
								clearable
							/>
						</div>

						<!-- Frontend visible toggle -->
						<div class="cfg-cell cfg-center">
							<el-switch v-model="item.status" size="small" />
						</div>

						<!-- Row actions -->
						<div class="cfg-cell cfg-center cfg-actions">
							<el-button
								v-if="item.edit"
								link
								size="small"
								type="primary"
								@click.stop="onEditSave(item)"
							>
								{{ t('message.bubu.domain.actions.save') }}
							</el-button>
							<el-button v-else link size="small" type="primary" @click.stop="onEdit(index)">
								{{ t('message.bubu.systemCrud.edit') }}
							</el-button>
							<el-popconfirm :title="t('message.bubu.sysConfigDict.config.deleteRowConfirm')" @confirm="onDelRow(item)">
								<template #reference>
									<el-button link size="small" type="danger" @click.stop>
										{{ t('message.bubu.systemCrud.delete') }}
									</el-button>
								</template>
							</el-popconfirm>
						</div>
					</div>
				</el-form-item>
			</el-form>

			<div class="cfg-footer-bar">
				<span class="cfg-hint">{{ t('message.bubu.systemAdmin.common.dblclickRowHint') }}</span>
				<el-button type="primary" :loading="saving" @click="onSubmit">
					{{ t('message.bubu.systemAdmin.config.saveGroupBtn') }}
				</el-button>
			</div>
		</template>
	</div>
</template>

<style scoped lang="scss">
.cfg-group-wrap {
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-3, 12px);
}

.cfg-table-head,
.cfg-row-grid {
	display: grid;
	grid-template-columns: 180px 210px minmax(260px, 1fr) 96px 116px;
	gap: var(--ah-space-3, 12px);
	align-items: center;
	width: 100%;

	@media (max-width: 960px) {
		grid-template-columns: 1fr;
	}
}

.cfg-table-head {
	padding: var(--ah-space-2, 8px) var(--ah-space-3, 12px);
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
	background: var(--ah-surface-subtle, var(--el-fill-color-lighter));
	border-radius: var(--ah-radius-sm, 6px);
}

.cfg-form-list {
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-2, 8px);
}

.cfg-row-item {
	margin-bottom: 0 !important;
	padding: var(--ah-space-2, 8px) var(--ah-space-3, 12px);
	border: 1px solid var(--ah-border-subtle, var(--el-border-color-lighter));
	border-radius: var(--ah-radius-card, 8px);
	transition: border-color 0.15s ease;

	&:hover {
		border-color: var(--ah-border-strong, var(--el-border-color));
	}

	:deep(.el-form-item__content) {
		width: 100%;
		margin-left: 0 !important;
	}
}

.cfg-cell {
	min-width: 0;
}

.cfg-center {
	display: flex;
	justify-content: center;
	align-items: center;
}

.cfg-actions {
	gap: var(--ah-space-2, 8px);
}

.cfg-label-text {
	font-size: 13.5px;
	font-weight: 500;
	color: var(--ah-ink-strong, var(--el-text-color-primary));
}

.cfg-key-code {
	font-size: 12px;
	padding: 2px 6px;
	border-radius: 4px;
	background: var(--ah-surface-subtle, var(--el-fill-color-light));
	color: var(--ah-ink-secondary, var(--el-text-color-regular));
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	word-break: break-all;
}

.cfg-secret-wrap {
	display: flex;
	align-items: center;
	gap: var(--ah-space-3, 12px);
	width: 100%;
	flex-wrap: wrap;
}

.cfg-footer-bar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	padding-top: var(--ah-space-3, 12px);
	border-top: 1px solid var(--ah-border-subtle, var(--el-border-color-lighter));
}

.cfg-hint {
	font-size: 12px;
	color: var(--ah-ink-muted, var(--el-text-color-secondary));
}
</style>
