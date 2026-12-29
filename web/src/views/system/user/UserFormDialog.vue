<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, type FormInstance, type FormRules } from 'element-plus';
import * as userApi from './api';
import { getGenderOptions, getUserTypeOptions } from '/@/utils/systemEnums';

export interface DeptTreeOption {
	id: number;
	name: string;
	status?: boolean;
	children?: DeptTreeOption[];
}

export interface RoleOption {
	id: number;
	name: string;
	key?: string;
	status?: boolean;
}

const props = withDefaults(
	defineProps<{
		modelValue: boolean;
		editingUser?: Record<string, any> | null;
		deptTree: DeptTreeOption[];
		roleOptions: RoleOption[];
		defaultDeptId?: number | null;
	}>(),
	{
		editingUser: null,
		defaultDeptId: null,
	}
);

const emit = defineEmits<{
	(e: 'update:modelValue', value: boolean): void;
	(e: 'saved'): void;
}>();

const { t } = useI18n();
const formRef = ref<FormInstance>();
const saving = ref(false);

const isEdit = computed(() => Boolean(props.editingUser?.id));
const genderOptions = computed(() => getGenderOptions());
const userTypeOptions = computed(() => getUserTypeOptions());

const form = reactive({
	id: null as number | null,
	username: '',
	name: '',
	password: '',
	dept: null as number | null,
	role: [] as number[],
	mobile: '',
	email: '',
	gender: 0,
	user_type: 0,
	is_active: true,
	is_superuser: false,
	description: '',
});

const rules = computed<FormRules>(() => ({
	username: [{ required: true, message: t('message.bubu.systemCrud.user.usernameRequired'), trigger: 'blur' }],
	name: [{ required: true, message: t('message.bubu.systemCrud.user.nameRequired'), trigger: 'blur' }],
	email: [{ type: 'email', message: t('message.bubu.systemCrud.user.emailInvalid'), trigger: 'blur' }],
	mobile: [
		{
			validator: (_rule: any, value: string, callback: (err?: Error) => void) => {
				if (!value || !String(value).trim()) return callback();
				if (!/^1[3-9]\d{9}$/.test(String(value).trim())) {
					return callback(new Error(t('message.bubu.systemCrud.user.mobileInvalid')));
				}
				callback();
			},
			trigger: 'blur',
		},
	],
}));

function resetForm() {
	const u = props.editingUser;
	if (u && u.id) {
		form.id = Number(u.id);
		form.username = String(u.username || '');
		form.name = String(u.name || '');
		form.password = '';
		form.dept = u.dept ? Number(u.dept) : null;
		form.role = Array.isArray(u.role) ? u.role.map((r: any) => Number(typeof r === 'object' ? r.id : r)) : [];
		form.mobile = String(u.mobile || '');
		form.email = String(u.email || '');
		form.gender = u.gender !== null && u.gender !== undefined ? Number(u.gender) : 0;
		form.user_type = u.user_type !== null && u.user_type !== undefined ? Number(u.user_type) : 0;
		form.is_active = u.is_active !== undefined ? Boolean(u.is_active) : true;
		form.is_superuser = Boolean(u.is_superuser);
		form.description = String(u.description || '');
	} else {
		form.id = null;
		form.username = '';
		form.name = '';
		form.password = '';
		form.dept = props.defaultDeptId ?? null;
		form.role = [];
		form.mobile = '';
		form.email = '';
		form.gender = 0;
		form.user_type = 0;
		form.is_active = true;
		form.is_superuser = false;
		form.description = '';
	}
	formRef.value?.clearValidate();
}

watch(
	() => props.modelValue,
	(visible) => {
		if (visible) resetForm();
	}
);

async function handleSubmit() {
	if (!formRef.value) return;
	const valid = await formRef.value.validate().catch(() => false);
	if (!valid) return;

	saving.value = true;
	try {
		const payload: Record<string, any> = {
			username: form.username.trim(),
			name: form.name.trim(),
			dept: form.dept || null,
			role: form.role,
			mobile: form.mobile.trim() || '',
			email: form.email.trim() || '',
			gender: form.gender,
			user_type: form.user_type,
			is_active: form.is_active,
			is_superuser: form.is_superuser,
			description: form.description.trim(),
		};
		if (isEdit.value && form.id) {
			payload.id = form.id;
			await userApi.UpdateObj(payload);
			ElMessage.success(t('message.bubu.domain.feedback.updateSuccess'));
		} else {
			if (form.password.trim()) {
				payload.password = form.password.trim();
			}
			await userApi.AddObj(payload);
			ElMessage.success(t('message.bubu.domain.feedback.createSuccess'));
		}
		emit('update:modelValue', false);
		emit('saved');
	} finally {
		saving.value = false;
	}
}
</script>

<template>
	<el-dialog
		:model-value="modelValue"
		:title="isEdit ? t('message.bubu.systemAdmin.user.editTitle') : t('message.bubu.systemAdmin.user.createTitle')"
		width="640px"
		destroy-on-close
		append-to-body
		@update:model-value="(val: boolean) => emit('update:modelValue', val)"
	>
		<el-form ref="formRef" :model="form" :rules="rules" label-position="top">
			<div class="uf-grid">
				<el-form-item :label="t('message.bubu.systemCrud.user.username')" prop="username">
					<el-input
						v-model="form.username"
						:placeholder="t('message.bubu.systemCrud.user.usernamePlaceholder')"
						clearable
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.user.name')" prop="name">
					<el-input
						v-model="form.name"
						:placeholder="t('message.bubu.systemCrud.user.namePlaceholder')"
						clearable
					/>
				</el-form-item>
				<el-form-item v-if="!isEdit" :label="t('message.bubu.systemCrud.user.password')" prop="password" class="uf-span-2">
					<el-input
						v-model="form.password"
						type="password"
						show-password
						autocomplete="new-password"
						:placeholder="t('message.bubu.systemCrud.user.passwordPlaceholder')"
						clearable
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.user.dept')" prop="dept">
					<el-tree-select
						v-model="form.dept"
						:data="deptTree"
						:props="{ label: 'name', value: 'id', children: 'children' }"
						check-strictly
						clearable
						filterable
						:placeholder="t('message.bubu.systemCrud.user.deptPlaceholder')"
						style="width: 100%"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.user.role')" prop="role">
					<el-select
						v-model="form.role"
						multiple
						collapse-tags
						collapse-tags-tooltip
						filterable
						clearable
						:placeholder="t('message.bubu.systemCrud.user.rolePlaceholder')"
						style="width: 100%"
					>
						<el-option v-for="r in roleOptions" :key="r.id" :label="r.name" :value="r.id" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.user.mobile')" prop="mobile">
					<el-input v-model="form.mobile" :placeholder="t('message.bubu.systemCrud.user.mobilePlaceholder')" clearable />
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.user.email')" prop="email">
					<el-input v-model="form.email" :placeholder="t('message.bubu.systemCrud.user.emailPlaceholder')" clearable />
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.user.gender')" prop="gender">
					<el-select v-model="form.gender" style="width: 100%">
						<el-option v-for="opt in genderOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.user.userType')" prop="user_type">
					<el-select v-model="form.user_type" style="width: 100%">
						<el-option v-for="opt in userTypeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.user.active')">
					<el-switch v-model="form.is_active" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.user.isSuperuser')">
					<el-switch v-model="form.is_superuser" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.systemCrud.remark')" class="uf-span-2">
					<el-input
						v-model="form.description"
						type="textarea"
						:rows="2"
						:placeholder="t('message.bubu.systemCrud.remarkPlaceholder')"
					/>
				</el-form-item>
			</div>
		</el-form>
		<template #footer>
			<el-button @click="emit('update:modelValue', false)">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="handleSubmit">
				{{ t('message.bubu.domain.actions.save') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.uf-grid {
	display: grid;
	grid-template-columns: repeat(2, minmax(0, 1fr));
	gap: 0 var(--ah-space-4, 16px);

	.uf-span-2 {
		grid-column: span 2;
	}

	@media (max-width: 640px) {
		grid-template-columns: 1fr;
		.uf-span-2 {
			grid-column: span 1;
		}
	}
}
</style>
