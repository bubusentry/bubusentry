<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { FormInstance, FormRules } from 'element-plus';
import * as api from '../api';
import { successMessage } from '/@/utils/message';
import { getConfigFormTypeOptions } from '/@/utils/systemEnums';

const props = withDefaults(
	defineProps<{
		defaultParentId?: number | null;
	}>(),
	{
		defaultParentId: null,
	}
);

const emit = defineEmits<{
	(e: 'saved'): void;
	(e: 'cancel'): void;
}>();

const { t } = useI18n();
const formRef = ref<FormInstance>();
const saving = ref(false);
const parentOptions = ref<Array<{ id: number; title: string; key: string }>>([]);

const form = reactive({
	parent: props.defaultParentId ?? null as number | null,
	title: '',
	key: '',
	form_item_type: 0 as number,
	setting: '' as string,
	rule: [] as string[],
	placeholder: '',
	sort: 0,
});

const formTypeOptions = computed(() => getConfigFormTypeOptions());

const rules = computed<FormRules>(() => ({
	parent: [{ required: true, message: t('message.bubu.sysConfigDict.config.groupRequired'), trigger: 'change' }],
	title: [{ required: true, message: t('message.bubu.sysConfigDict.config.titleRequired'), trigger: 'blur' }],
	key: [
		{ required: true, message: t('message.bubu.sysConfigDict.config.keyRequired'), trigger: 'blur' },
		{ pattern: /^[A-Za-z0-9_]+$/, message: t('message.bubu.sysConfigDict.config.keyPatternMsg'), trigger: 'blur' },
	],
	form_item_type: [{ required: true, message: t('message.bubu.sysConfigDict.config.formTypeRequired'), trigger: 'change' }],
}));

const ruleOptions = computed(() => [
	{
		label: t('message.bubu.sysConfigDict.config.ruleRequiredLabel'),
		value: JSON.stringify({ required: true, message: t('message.bubu.sysConfigDict.config.ruleRequiredMsg') }),
	},
	{
		label: t('message.bubu.sysConfigDict.config.ruleEmailLabel'),
		value: JSON.stringify({ type: 'email', message: t('message.bubu.sysConfigDict.config.ruleEmailMsg') }),
	},
	{
		label: t('message.bubu.sysConfigDict.config.ruleUrlLabel'),
		value: JSON.stringify({ type: 'url', message: t('message.bubu.sysConfigDict.config.ruleUrlMsg') }),
	},
]);

async function fetchParents() {
	const res: any = await api.GetList({ parent__isnull: true, limit: 999 });
	parentOptions.value = Array.isArray(res?.data) ? res.data : [];
}

async function onSubmit() {
	if (!formRef.value) return;
	const valid = await formRef.value.validate().catch(() => false);
	if (!valid) return;
	saving.value = true;
	try {
		const payload: Record<string, any> = {
			parent: form.parent,
			title: form.title.trim(),
			key: form.key.trim(),
			form_item_type: form.form_item_type,
			rule: form.rule.length > 0 ? form.rule : null,
			placeholder: form.placeholder.trim() || null,
			sort: form.sort,
		};
		if ([4, 5, 6].includes(form.form_item_type)) {
			payload.setting = form.setting.trim();
		}
		const res: any = await api.AddObj(payload);
		if (res?.code === 2000) {
			successMessage(t('message.bubu.domain.feedback.createSuccess'));
			emit('saved');
		}
	} finally {
		saving.value = false;
	}
}

onMounted(() => {
	fetchParents();
});
</script>

<template>
	<div class="cfg-drawer-form">
		<el-form ref="formRef" :model="form" :rules="rules" label-position="top">
			<el-form-item :label="t('message.bubu.sysConfigDict.config.group')" prop="parent">
				<el-select
					v-model="form.parent"
					:placeholder="t('message.bubu.sysConfigDict.config.groupPlaceholder')"
					clearable
					style="width: 100%"
				>
					<el-option v-for="item in parentOptions" :key="item.id" :label="item.title" :value="item.id" />
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.sysConfigDict.config.title')" prop="title">
				<el-input v-model="form.title" :placeholder="t('message.bubu.sysConfigDict.config.titlePlaceholder')" clearable />
			</el-form-item>
			<el-form-item :label="t('message.bubu.sysConfigDict.config.key')" prop="key">
				<el-input v-model="form.key" :placeholder="t('message.bubu.sysConfigDict.config.keyPlaceholder')" clearable />
			</el-form-item>
			<el-form-item :label="t('message.bubu.sysConfigDict.config.formType')" prop="form_item_type">
				<el-select
					v-model="form.form_item_type"
					:placeholder="t('message.bubu.sysConfigDict.config.formTypePlaceholder')"
					style="width: 100%"
				>
					<el-option v-for="opt in formTypeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
				</el-select>
			</el-form-item>
			<el-form-item
				v-if="[4, 5, 6].includes(form.form_item_type)"
				:label="t('message.bubu.sysConfigDict.config.dictKey')"
				prop="setting"
			>
				<el-input v-model="form.setting" :placeholder="t('message.bubu.sysConfigDict.config.dictKeyPlaceholder')" clearable />
			</el-form-item>
			<el-form-item :label="t('message.bubu.sysConfigDict.config.validationRules')">
				<el-select
					v-model="form.rule"
					multiple
					:placeholder="t('message.bubu.sysConfigDict.config.validationRulesPlaceholder')"
					clearable
					style="width: 100%"
				>
					<el-option v-for="item in ruleOptions" :key="item.value" :label="item.label" :value="item.value" />
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.sysConfigDict.config.placeholderText')" prop="placeholder">
				<el-input v-model="form.placeholder" :placeholder="t('message.bubu.sysConfigDict.config.placeholderTextInput')" clearable />
			</el-form-item>
			<el-form-item :label="t('message.bubu.sysConfigDict.common.sort')" prop="sort">
				<el-input-number v-model="form.sort" :min="0" :max="999" />
			</el-form-item>
			<div class="cfg-drawer-actions">
				<el-button @click="emit('cancel')">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="saving" @click="onSubmit">
					{{ t('message.bubu.sysConfigDict.config.createNow') }}
				</el-button>
			</div>
		</el-form>
	</div>
</template>

<style scoped lang="scss">
.cfg-drawer-form {
	padding: var(--ah-space-2, 8px);
}
.cfg-drawer-actions {
	display: flex;
	justify-content: flex-end;
	gap: var(--ah-space-2, 8px);
	margin-top: var(--ah-space-4, 16px);
}
</style>
