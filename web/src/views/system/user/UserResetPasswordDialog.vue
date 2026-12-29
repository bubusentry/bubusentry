<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { Md5 } from 'ts-md5';
import * as userApi from './api';

const { t } = useI18n();

const visible = ref(false);
const saving = ref(false);
const targetUser = ref<Record<string, any> | null>(null);
const form = reactive({
	newPassword: '',
	newPassword2: '',
});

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

function open(user: Record<string, any>) {
	invalidateSession();
	targetUser.value = { ...user };
	form.newPassword = '';
	form.newPassword2 = '';
	visible.value = true;
}

function close() {
	visible.value = false;
}

async function submit() {
	if (!targetUser.value) return;
	const p1 = form.newPassword.trim();
	const p2 = form.newPassword2.trim();
	if (!p1 || !p2) {
		ElMessage.warning(t('message.bubu.sysDeptMenu.deptUser.enterPasswordFirst'));
		return;
	}
	if (p1 !== p2) {
		ElMessage.warning(t('message.bubu.sysDeptMenu.deptUser.passwordMismatch'));
		return;
	}
	if (!/(?=.*[0-9])(?=.*[a-zA-Z]).{8,30}/.test(p1)) {
		ElMessage.warning(t('message.bubu.sysDeptMenu.deptUser.passwordComplexity'));
		return;
	}
	const mySession = sessionSeq;
	const targetId = targetUser.value.id;
	saving.value = true;
	try {
		await userApi.resetCustomPassword(targetId, {
			newPassword: Md5.hashStr(p1),
			newPassword2: Md5.hashStr(p2),
		});
		if (mySession === sessionSeq) {
			ElMessage.success(t('message.bubu.systemAdmin.user.customPwdSuccess'));
			visible.value = false;
		}
	} finally {
		if (mySession === sessionSeq) {
			saving.value = false;
		}
	}
}

defineExpose({ open, close });
</script>

<template>
	<el-dialog
		v-model="visible"
		:title="t('message.bubu.systemAdmin.user.customPwdTitle', { user: targetUser?.name || targetUser?.username || '' })"
		width="460px"
		append-to-body
	>
		<el-alert
			type="info"
			:closable="false"
			:title="t('message.bubu.systemAdmin.user.resetPwdNote')"
			style="margin-bottom: 16px"
		/>
		<el-form label-position="top">
			<el-form-item :label="t('message.bubu.sysRoleUser.personal.newPasswordLabel')">
				<el-input
					v-model="form.newPassword"
					type="password"
					show-password
					autocomplete="new-password"
					:placeholder="t('message.bubu.sysDeptMenu.deptUser.newPwdPlaceholder')"
				/>
			</el-form-item>
			<el-form-item :label="t('message.bubu.sysRoleUser.personal.confirmPasswordLabel')">
				<el-input
					v-model="form.newPassword2"
					type="password"
					show-password
					autocomplete="new-password"
					:placeholder="t('message.bubu.sysDeptMenu.deptUser.confirmPwdPlaceholder')"
				/>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="close">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="submit">
				{{ t('message.bubu.domain.actions.confirm') }}
			</el-button>
		</template>
	</el-dialog>
</template>
