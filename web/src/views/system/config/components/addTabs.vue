<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { FormInstance, FormRules } from 'element-plus';
import * as api from '../api';
import { successMessage } from '/@/utils/message';

const emit = defineEmits<{
	(e: 'saved'): void;
	(e: 'cancel'): void;
}>();

const { t } = useI18n();
const formRef = ref<FormInstance>();
const saving = ref(false);

const form = reactive({
	title: '',
	key: '',
});

const rules = computed<FormRules>(() => ({
	title: [{ required: true, message: t('message.bubu.sysConfigDict.config.titleRequired'), trigger: 'blur' }],
	key: [
		{ required: true, message: t('message.bubu.sysConfigDict.config.keyRequired'), trigger: 'blur' },
		{ pattern: /^[A-Za-z0-9]+$/, message: t('message.bubu.sysConfigDict.config.groupKeyPatternMsg'), trigger: 'blur' },
	],
}));

async function onSubmit() {
	if (!formRef.value) return;
	const valid = await formRef.value.validate().catch(() => false);
	if (!valid) return;
	saving.value = true;
	try {
		const res: any = await api.AddObj({
			title: form.title.trim(),
			key: form.key.trim(),
		});
		if (res?.code === 2000) {
			successMessage(t('message.bubu.domain.feedback.createSuccess'));
			form.title = '';
			form.key = '';
			emit('saved');
		}
	} finally {
		saving.value = false;
	}
}
</script>

<template>
	<div class="cfg-drawer-form">
		<el-form ref="formRef" :model="form" :rules="rules" label-position="top">
			<el-form-item :label="t('message.bubu.sysConfigDict.config.title')" prop="title">
				<el-input v-model="form.title" :placeholder="t('message.bubu.sysConfigDict.config.titlePlaceholder')" clearable />
			</el-form-item>
			<el-form-item :label="t('message.bubu.sysConfigDict.config.key')" prop="key">
				<el-input v-model="form.key" :placeholder="t('message.bubu.sysConfigDict.config.keyPlaceholder')" clearable />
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
