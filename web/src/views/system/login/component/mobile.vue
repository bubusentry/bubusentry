<template>
	<el-form ref="formRef" size="large" class="login-content-form" :model="ruleForm" @keyup.enter="handleLogin">
		<el-form-item class="login-animation1">
			<el-input
				v-model="ruleForm.mobile"
				type="text"
				:placeholder="t('message.bubu.login.mobilePlaceholder')"
				clearable
				autocomplete="off"
			>
				<template #prefix>
					<el-icon class="el-input__icon"><ele-Iphone /></el-icon>
				</template>
			</el-input>
		</el-form-item>
		<el-form-item v-if="codeProviders.length > 1" class="login-animation1">
			<el-select v-model="ruleForm.provider_id" :placeholder="t('message.bubu.sysMisc.login.codeProviderPlaceholder')" clearable style="width: 100%">
				<el-option v-for="p in codeProviders" :key="p.id" :label="p.name" :value="p.id" />
			</el-select>
		</el-form-item>
		<el-form-item class="login-animation2">
			<el-col :span="14">
				<el-input
					v-model="ruleForm.code"
					type="text"
					maxlength="6"
					:placeholder="t('message.bubu.login.codePlaceholder')"
					clearable
					autocomplete="off"
				>
					<template #prefix>
						<el-icon class="el-input__icon"><ele-Position /></el-icon>
					</template>
				</el-input>
			</el-col>
			<el-col :span="1" />
			<el-col :span="9">
				<el-button
					class="login-content-code"
					:loading="sending"
					:disabled="cooldown > 0"
					@click="handleSendCode"
				>
					{{ cooldown > 0 ? `${cooldown}s` : t('message.bubu.login.getCode') }}
				</el-button>
			</el-col>
		</el-form-item>
		<el-form-item class="login-animation3">
			<el-button round type="primary" class="login-content-submit" :loading="submitting" @click="handleLogin">
				<span>{{ t('message.bubu.login.submitBtn') }}</span>
			</el-button>
		</el-form-item>
		<div class="font12 mt15 login-animation4 login-msg">
			{{ t('message.bubu.sysMisc.login.mobileImHint') }}
		</div>
	</el-form>
</template>

<script setup lang="ts" name="loginMobile">
import { onUnmounted, reactive, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { publicAuthApi } from '/@/api/bubusentry/identity';
import { finalizeJwtLogin } from '../authHelper';

const props = withDefaults(
	defineProps<{
		codeProviders?: Array<{ id: number; name: string; plugin_type: string; display_name: string }>;
		cooldownSeconds?: number;
		defaultRedirect?: string;
	}>(),
	{
		codeProviders: () => [],
		cooldownSeconds: 60,
		defaultRedirect: '/',
	}
);

const { t } = useI18n();
const router = useRouter();
const route = useRoute();
const ruleForm = reactive({
	mobile: '',
	code: '',
	provider_id: null as number | null,
});
const sending = ref(false);
const submitting = ref(false);
const cooldown = ref(0);
let timer: ReturnType<typeof setInterval> | null = null;

function startCooldown(sec: number) {
	cooldown.value = sec;
	if (timer) clearInterval(timer);
	timer = setInterval(() => {
		if (cooldown.value <= 1) {
			cooldown.value = 0;
			if (timer) clearInterval(timer);
			timer = null;
		} else {
			cooldown.value -= 1;
		}
	}, 1000);
}

async function handleSendCode() {
	const mobile = ruleForm.mobile.trim();
	if (!mobile) {
		ElMessage.warning(t('message.bubu.sysMisc.login.mobileRequired'));
		return;
	}
	sending.value = true;
	try {
		const res = await publicAuthApi.sendMobileCode(mobile, ruleForm.provider_id);
		ElMessage.success(res.detail || t('message.bubu.sysMisc.login.codeSentViaProvider', { provider: res.provider_name }));
		startCooldown(Number(res.cooldown_seconds || props.cooldownSeconds || 60));
	} catch (err: any) {
		ElMessage.error(err?.response?.data?.detail || err?.message || t('message.bubu.sysMisc.login.sendCodeFailed'));
	} finally {
		sending.value = false;
	}
}

async function handleLogin() {
	const mobile = ruleForm.mobile.trim();
	const code = ruleForm.code.trim();
	if (!mobile || !code) {
		ElMessage.warning(t('message.bubu.sysMisc.login.mobileAndCodeRequired'));
		return;
	}
	submitting.value = true;
	try {
		const res = await publicAuthApi.mobileCodeLogin(mobile, code);
		await finalizeJwtLogin(res, router, route, props.defaultRedirect || '/');
	} catch (err: any) {
		ElMessage.error(err?.response?.data?.detail || err?.message || t('message.bubu.sysMisc.login.mobileLoginFailed'));
	} finally {
		submitting.value = false;
	}
}

onUnmounted(() => {
	if (timer) clearInterval(timer);
});
</script>

<style scoped lang="scss">
.login-content-form {
	margin-top: 16px;
	.login-content-code {
		width: 100%;
		padding: 0 8px;
	}
	.login-content-submit {
		width: 100%;
		letter-spacing: 2px;
		font-weight: 400;
		margin-top: 8px;
	}
	.login-msg {
		color: var(--el-text-color-placeholder);
		line-height: 1.5;
	}
}
</style>
