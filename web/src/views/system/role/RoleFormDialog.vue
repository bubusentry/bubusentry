<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, type FormInstance, type FormRules } from 'element-plus';
import * as roleApi from './api';

const emit = defineEmits<{
	(e: 'saved'): void;
}>();

const { t } = useI18n();

const visible = ref(false);
const saving = ref(false);
const formRef = ref<FormInstance>();
const form = reactive({
	id: null as number | null,
	name: '',
	key: '',
	sort: 1,
	status: true,
	description: '',
});

const rules = computed<FormRules>(() => ({
	name: [{ required: true, message: t('message.bubu.systemCrud.role.nameRequired'), trigger: 'blur' }],
	key: [{ required: true, message: t('message.bubu.systemCrud.role.keyRequired'), trigger: 'blur' }],
}));

let sessionSeq = 0;

function invalidateSession() {
	sessionSeq += 1;
	saving.value = false;
}

watch(
	visible,
	(val) => {
		if (!val) {
			invalidateSession();
		}
	},
	{ flush: 'sync' }
);

function openCreate() {
	invalidateSession();
	form.id = null;
	form.name = '';
	form.key = '';
	form.sort = 1;
	form.status = true;
	form.description = '';
	visible.value = true;
	nextTick(() => formRef.value?.clearValidate());
}

function openEdit(row: Record<string, any>) {
	invalidateSession();
	form.id = Number(row.id);
	form.name = String(row.name || '');
	form.key = String(row.key || '');
	form.sort = Number(row.sort ?? 1);
	form.status = row.status !== false;
	form.description = String(row.description || '');
	visible.value = true;
	nextTick(() => formRef.value?.clearValidate());
}

function close() {
	visible.value = false;
}

async function save() {
	if (!formRef.value) return;
	const mySession = sessionSeq;
	const valid = await formRef.value.validate().catch(() => false);
	if (!valid || mySession !== sessionSeq) return;
	const payload: Record<string, any> = {
		name: form.name.trim(),
		key: form.key.trim(),
		sort: form.sort,
		status: form.status,
		description: form.description.trim(),
	};
	const isEdit = Boolean(form.id);
	if (form.id) {
		payload.id = form.id;
	}
	saving.value = true;
	try {
		if (isEdit) {
			await roleApi.UpdateObj(payload);
			if (mySession === sessionSeq) {
				ElMessage.success(t('message.bubu.domain.feedback.updateSuccess'));
			}
		} else {
			await roleApi.AddObj(payload);
			if (mySession === sessionSeq) {
				ElMessage.success(t('message.bubu.domain.feedback.createSuccess'));
			}
		}
		if (mySession === sessionSeq) {
			visible.value = false;
		}
		emit('saved');
	} finally {
		if (mySession === sessionSeq) {
			saving.value = false;
		}
	}
}

defineExpose({ openCreate, openEdit, close });
</script>

<template>
	<el-dialog
		v-model="visible"
		:title="form.id ? t('message.bubu.systemAdmin.role.editTitle') : t('message.bubu.systemAdmin.role.createTitle')"
		width="500px"
		append-to-body
	>
		<el-form ref="formRef" :model="form" :rules="rules" label-position="top">
			<el-form-item :label="t('message.bubu.systemCrud.role.name')" prop="name">
				<el-input v-model="form.name" :placeholder="t('message.bubu.systemCrud.role.namePlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.systemCrud.role.key')" prop="key">
				<el-input v-model="form.key" :placeholder="t('message.bubu.systemCrud.role.keyPlaceholder')" />
			</el-form-item>
			<div class="role-inline-row">
				<el-form-item :label="t('message.bubu.systemCrud.role.sort')" prop="sort">
					<el-input-number v-model="form.sort" :min="0" :max="9999" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.status')">
					<el-switch v-model="form.status" />
				</el-form-item>
			</div>
			<el-form-item :label="t('message.bubu.systemCrud.remark')">
				<el-input
					v-model="form.description"
					type="textarea"
					:rows="2"
					:placeholder="t('message.bubu.systemCrud.remarkPlaceholder')"
				/>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="close">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="save">
				{{ t('message.bubu.domain.actions.save') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.role-inline-row {
	display: grid;
	grid-template-columns: 1fr 1fr;
	gap: var(--ah-space-4, 16px);
}
</style>
