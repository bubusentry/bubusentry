<template>
	<el-form ref="formRef" size="large" class="login-content-form" :model="state.ruleForm" :rules="rules"
		:validate-on-rule-change="false" @validate="onFieldValidate" @keyup.enter="loginClick">
		<el-form-item class="login-animation1" prop="username">
			<el-input type="text" :placeholder="t('message.bubu.login.accountPlaceholder')" readonly
				v-model="ruleForm.username" clearable autocomplete="off">
				<template #prefix>
					<el-icon class="el-input__icon"><ele-User /></el-icon>
				</template>
			</el-input>
		</el-form-item>
		<el-form-item class="login-animation2" prop="password">
			<el-input :type="isShowPassword ? 'text' : 'password'"
				:placeholder="t('message.bubu.sysMisc.login.newPasswordPlaceholder')" v-model="ruleForm.password">
				<template #prefix>
					<el-icon class="el-input__icon"><ele-Unlock /></el-icon>
				</template>
				<template #suffix>
					<i class="iconfont el-input__icon login-content-password"
						:class="isShowPassword ? 'icon-yincangmima' : 'icon-xianshimima'"
						@click="isShowPassword = !isShowPassword">
					</i>
				</template>
			</el-input>
		</el-form-item>
		<el-form-item class="login-animation3" prop="password_regain">
			<el-input :type="isShowPassword ? 'text' : 'password'"
				:placeholder="t('message.bubu.sysMisc.login.confirmPasswordPlaceholder')" v-model="ruleForm.password_regain">
				<template #prefix>
					<el-icon class="el-input__icon"><ele-Unlock /></el-icon>
				</template>
				<template #suffix>
					<i class="iconfont el-input__icon login-content-password"
						:class="isShowPassword ? 'icon-yincangmima' : 'icon-xianshimima'"
						@click="isShowPassword = !isShowPassword">
					</i>
				</template>
			</el-input>
		</el-form-item>
		<el-form-item class="login-animation4">
			<el-button type="primary" class="login-content-submit" round @click="loginClick" :loading="loading.signIn">
				<span>{{ t('message.bubu.login.submitBtn') }}</span>
			</el-button>
		</el-form-item>
	</el-form>
	<!--      申请试用-->
	<div style="text-align: center" v-if="showApply()">
		<el-button class="login-content-apply" link type="primary" plain round @click="applyBtnClick">
			<span>{{ t('message.bubu.sysMisc.login.applyTrial') }}</span>
		</el-button>
	</div>
</template>

<script lang="ts">
import { toRefs, reactive, defineComponent, computed, onMounted, ref, watch, nextTick } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ElMessage, FormInstance, FormRules } from 'element-plus';
import { useI18n } from 'vue-i18n';
import Cookies from 'js-cookie';
import { initAppRoutes } from '/@/router/appRoutes';
import { NextLoading } from '/@/utils/loading';
import { buildPostLoginTarget, getLocalizedGreeting } from '../authHelper';
import * as loginApi from '/@/views/system/login/api';
import { useUserInfo } from '/@/stores/userInfo';
import { SystemConfigStore } from '/@/stores/systemConfig';
import { Md5 } from 'ts-md5';
import { errorMessage } from '/@/utils/message';
import { getBaseURL } from "/@/utils/baseUrl";

export default defineComponent({
	name: 'changePwd',
	setup() {
		const { t, locale } = useI18n();
		const route = useRoute();
		const router = useRouter();
		const state = reactive({
			isShowPassword: false,
			ruleForm: {
				username: '',
				password: '',
				password_regain: ''
			},
			loading: {
				signIn: false,
			},
		});

		const validatePass = (_rule: any, value: string, callback: (err?: Error) => void) => {
			const pwdRegex = new RegExp('(?=.*[0-9])(?=.*[a-zA-Z]).{8,30}');
			if (value === '') {
				callback(new Error(t('message.bubu.login.invalidPassword')));
			} else if (!pwdRegex.test(value)) {
				callback(new Error(t('message.bubu.sysMisc.login.passwordComplexityInvalid')));
			} else {
				if (state.ruleForm.password_regain !== '') {
					formRef.value?.validateField('password_regain').catch(() => {});
				}
				callback();
			}
		};
		const validatePass2 = (_rule: any, value: string, callback: (err?: Error) => void) => {
			if (value === '') {
				callback(new Error(t('message.bubu.sysMisc.login.confirmPasswordRequired')));
			} else if (value !== state.ruleForm.password) {
				callback(new Error(t('message.bubu.sysMisc.login.passwordMismatch')));
			} else {
				callback();
			}
		};

		const rules = computed<FormRules>(() => ({
			username: [
				{ required: true, message: t('message.bubu.login.invalidAccount'), trigger: 'blur' },
			],
			password: [
				{
					required: true,
					message: t('message.bubu.login.invalidPassword'),
					trigger: 'blur',
				},
				{
					validator: validatePass,
					trigger: 'blur',
				},
			],
			password_regain: [
				{
					required: true,
					message: t('message.bubu.sysMisc.login.confirmPasswordRequired'),
					trigger: 'blur',
				},
				{
					validator: validatePass2,
					trigger: 'blur',
				},
			],
		}));
		const formRef = ref<FormInstance>();
		const invalidFields = new Set<string>();
		const onFieldValidate = (prop: string | string[], isValid: boolean) => {
			const key = Array.isArray(prop) ? prop[0] : prop;
			if (!key) return;
			if (isValid) invalidFields.delete(key);
			else invalidFields.add(key);
		};
		watch(locale, () => {
			if (invalidFields.size === 0 || !formRef.value) return;
			const fields = Array.from(invalidFields);
			nextTick(() => {
				formRef.value?.validateField(fields).catch(() => {});
			});
		});
		// 时间获取
		const currentTime = computed(() => {
			return getLocalizedGreeting(new Date());
		});

		const applyBtnClick = async () => {
			window.open(getBaseURL('/api/system/apply_for_trial/'));
		};

		const loginClick = async () => {
			if (!formRef.value) return;
			await formRef.value.validate((valid: any) => {
				if (valid) {
					loginApi
						.loginChangePwd({
							...state.ruleForm,
							password: Md5.hashStr(state.ruleForm.password),
							password_regain: Md5.hashStr(state.ruleForm.password_regain),
						})
						.then(async (res: any) => {
							if (res.code === 2000) {
								await useUserInfo().setPwdChangeCount(1);
								const ok = await initAppRoutes();
								if (!ok) {
									errorMessage(t('message.bubu.sysMisc.login.loginFailed'));
									return;
								}
								await loginSuccess();
							}
						})
						.catch(() => {
							errorMessage(t('message.bubu.sysMisc.login.loginFailed'));
						});
				} else {
					errorMessage(t('message.bubu.sysMisc.login.fillLoginInfo'));
				}
			});
		};

		// 登录成功后的跳转
		const loginSuccess = async () => {
			const currentTimeInfo = currentTime.value;
			state.loading.signIn = true;
			await router.push(buildPostLoginTarget(route, '/home'));
			ElMessage.success(t('message.bubu.sysMisc.login.welcomeBack', { greeting: currentTimeInfo }));
			NextLoading.start();
		};
		onMounted(() => {
			state.ruleForm.username = Cookies.get('username') || '';
			//获取系统配置
			SystemConfigStore().getSystemConfigs();
		});
		// 是否显示申请试用按钮
		const showApply = () => {
			return window.location.href.indexOf('public') != -1;
		};

		return {
			t,
			loginClick,
			loginSuccess,
			state,
			formRef,
			onFieldValidate,
			rules,
			applyBtnClick,
			showApply,
			...toRefs(state),
		};
	},
});
</script>

<style scoped lang="scss">
.login-content-form {
	margin-top: 20px;

	@for $i from 1 through 5 {
		.login-animation#{$i} {
			opacity: 0;
			animation-name: error-num;
			animation-duration: 0.5s;
			animation-fill-mode: forwards;
			animation-delay: calc($i/10) + s;
		}
	}

	.login-content-password {
		display: inline-block;
		width: 20px;
		cursor: pointer;

		&:hover {
			color: #909399;
		}
	}

	.login-content-captcha {
		width: 100%;
		padding: 0;
		font-weight: bold;
		letter-spacing: 5px;
	}

	.login-content-submit {
		width: 100%;
		letter-spacing: 2px;
		font-weight: 800;
		margin-top: 15px;
	}
}
</style>
