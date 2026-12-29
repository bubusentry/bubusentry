<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { identityApi, type SystemLoginPolicy } from '/@/api/bubusentry/identity';

const { t } = useI18n();

const policyLoading = ref(false);
const policySaving = ref(false);
const loginPolicy = reactive<SystemLoginPolicy>({
	allow_password_login: true,
	allow_mobile_password_login: true,
	allow_email_password_login: true,
	allow_mobile_code_login: true,
	login_code_ttl_seconds: 300,
	login_code_cooldown_seconds: 60,
	sso_default_redirect_path: '/home',
});

async function fetchLoginPolicy() {
	policyLoading.value = true;
	try {
		const res = await identityApi.getLoginPolicy();
		Object.assign(loginPolicy, res);
	} finally {
		policyLoading.value = false;
	}
}

async function saveLoginPolicy() {
	policySaving.value = true;
	try {
		const updated = await identityApi.updateLoginPolicy({
			allow_password_login: loginPolicy.allow_password_login,
			allow_mobile_password_login: loginPolicy.allow_mobile_password_login,
			allow_email_password_login: loginPolicy.allow_email_password_login,
			allow_mobile_code_login: loginPolicy.allow_mobile_code_login,
			login_code_ttl_seconds: loginPolicy.login_code_ttl_seconds,
			login_code_cooldown_seconds: loginPolicy.login_code_cooldown_seconds,
			sso_default_redirect_path: loginPolicy.sso_default_redirect_path,
		});
		Object.assign(loginPolicy, updated);
		ElMessage.success(t('message.bubu.identity.policySavedMsg'));
	} finally {
		policySaving.value = false;
	}
}

onMounted(fetchLoginPolicy);
defineExpose({ refresh: fetchLoginPolicy });
</script>

<template>
	<el-card shadow="never" class="policy-card" v-loading="policyLoading">
		<el-alert
			type="info"
			:closable="false"
			show-icon
			:title="t('message.bubu.identity.policyAlertTitle')"
			style="margin-bottom: 18px"
		/>
		<el-form label-width="230px" style="max-width: 740px">
			<el-form-item :label="t('message.bubu.identity.fieldAllowPassword')">
				<el-switch v-model="loginPolicy.allow_password_login" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldAllowMobilePassword')">
				<div class="field-block">
					<el-switch v-model="loginPolicy.allow_mobile_password_login" :disabled="!loginPolicy.allow_password_login" />
					<div class="field-help">{{ t('message.bubu.identity.fieldAllowMobilePasswordHelp') }}</div>
				</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldAllowEmailPassword')">
				<el-switch v-model="loginPolicy.allow_email_password_login" :disabled="!loginPolicy.allow_password_login" />
			</el-form-item>
			<el-divider />
			<el-form-item :label="t('message.bubu.identity.fieldAllowMobileCode')">
				<div class="field-block">
					<el-switch v-model="loginPolicy.allow_mobile_code_login" />
					<div class="field-help">{{ t('message.bubu.identity.fieldAllowMobileCodeHelp') }}</div>
				</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldCodeTtl')">
				<el-input-number v-model="loginPolicy.login_code_ttl_seconds" :min="60" :max="1800" :step="30" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldCodeCooldown')">
				<el-input-number v-model="loginPolicy.login_code_cooldown_seconds" :min="15" :max="600" :step="15" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldSsoRedirect')">
				<el-input v-model="loginPolicy.sso_default_redirect_path" placeholder="/home" style="width: 240px" />
			</el-form-item>
			<el-form-item>
				<el-button type="primary" :loading="policySaving" @click="saveLoginPolicy">
					{{ t('message.bubu.identity.savePolicyBtn') }}
				</el-button>
			</el-form-item>
		</el-form>
	</el-card>
</template>

<style scoped lang="scss">
.policy-card {
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
}
.field-block {
	width: 100%;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
