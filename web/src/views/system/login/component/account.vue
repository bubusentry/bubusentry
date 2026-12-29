<template>
	<el-form
		ref="formRef"
		size="large"
		class="login-content-form"
		:model="state.ruleForm"
		:rules="rules"
		:validate-on-rule-change="false"
		@validate="onFieldValidate"
		@keyup.enter="loginClick"
	>
		<el-form-item class="login-animation1" prop="username">
			<el-input type="text" :placeholder="t('message.bubu.login.accountPlaceholder')" v-model="ruleForm.username"
				clearable autocomplete="off">
				<template #prefix>
					<el-icon class="el-input__icon"><ele-User /></el-icon>
				</template>
			</el-input>
		</el-form-item>
		<el-form-item class="login-animation2" prop="password">
			<el-input :type="isShowPassword ? 'text' : 'password'" :placeholder="t('message.bubu.login.passwordPlaceholder')"
				v-model="ruleForm.password">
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
		<el-form-item class="login-animation3" v-if="isShowCaptcha" prop="captcha">
			<el-col :span="15">
				<el-input type="text" maxlength="4" :placeholder="t('message.bubu.login.captchaPlaceholder')"
					v-model="ruleForm.captcha" clearable autocomplete="off">
					<template #prefix>
						<el-icon class="el-input__icon"><ele-Position /></el-icon>
					</template>
				</el-input>
			</el-col>
			<el-col :span="1"></el-col>
			<el-col :span="8">
				<el-button class="login-content-captcha">
					<el-image :src="ruleForm.captchaImgBase" @click="refreshCaptcha" />
				</el-button>
			</el-col>
		</el-form-item>
		<el-form-item class="login-animation4">
			<el-button type="primary" class="login-content-submit" round @click="loginClick"
				:loading="loading.signIn">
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
import { toRefs, reactive, defineComponent, computed, onMounted, onUnmounted, ref, watch, nextTick } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ElMessage, FormInstance, FormRules } from 'element-plus';
import { useI18n } from 'vue-i18n';
import Cookies from 'js-cookie';
import { storeToRefs } from 'pinia';
import { initAppRoutes, resetAppSession } from '/@/router/appRoutes';
import { Session } from '/@/utils/storage';
import { NextLoading } from '/@/utils/loading';
import { buildPostLoginTarget, getLocalizedGreeting } from '../authHelper';
import * as loginApi from '/@/views/system/login/api';
import { useUserInfo } from '/@/stores/userInfo';
import { SystemConfigStore } from '/@/stores/systemConfig';
import { Md5 } from 'ts-md5';
import { errorMessage } from '/@/utils/message';
import {getBaseURL} from "/@/utils/baseUrl";

export default defineComponent({
	name: 'loginAccount',
	setup() {
		const { t, locale } = useI18n();
		const { userInfos } = storeToRefs(useUserInfo());
		const route = useRoute();
		const router = useRouter();
		const state = reactive({
			isShowPassword: false,
			ruleForm: {
				username: '',
				password: '',
				captcha: '',
				captchaKey: '',
				captchaImgBase: '',
			},
			loading: {
				signIn: false,
			},
		});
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
			],
			captcha: [
				{
					required: true,
					message: t('message.bubu.login.invalidCaptcha'),
					trigger: 'blur',
				},
			],
		}))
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
		// 是否开启验证码（严格布尔解析，默认关闭）
		const isShowCaptcha = computed(() => {
			const raw = SystemConfigStore().systemConfig['base.captcha_state'];
			return raw === true || raw === 1 || raw === 'true' || raw === '1';
		});

		const getCaptcha = async () => {
			if (!isShowCaptcha.value) return;
			loginApi.getCaptcha().then((ret: any) => {
				state.ruleForm.captchaImgBase = ret.data?.image_base || '';
				state.ruleForm.captchaKey = ret.data?.key ?? '';
			});
		};
		const applyBtnClick = async () => {
			window.open(getBaseURL('/api/system/apply_for_trial/'));
		};
		const refreshCaptcha = async () => {
			state.ruleForm.captcha = '';
			if (!isShowCaptcha.value) return;
			loginApi.getCaptcha().then((ret: any) => {
				state.ruleForm.captchaImgBase = ret.data?.image_base || '';
				state.ruleForm.captchaKey = ret.data?.key ?? '';
			});
		};
		watch(
			isShowCaptcha,
			(enabled) => {
				if (enabled) {
					getCaptcha();
				} else {
					state.ruleForm.captcha = '';
					state.ruleForm.captchaKey = '';
					state.ruleForm.captchaImgBase = '';
				}
			},
			{ immediate: true }
		);
		const loginClick = async () => {
			if (!formRef.value) return;
			await formRef.value.validate((valid: any) => {
				if (valid) {
					loginApi.login({ ...state.ruleForm, password: Md5.hashStr(state.ruleForm.password) }).then(async (res: any) => {
						if (res.code === 2000) {
							const { data } = res;
							resetAppSession();
							Cookies.set('username', data.username);
							Session.set('token', data.access);
							useUserInfo().setPwdChangeCount(data.pwd_change_count);
							if (data.pwd_change_count === 0) {
								return router.push('/login');
							}
							const ok = await initAppRoutes();
							if (!ok) {
								errorMessage(t('message.bubu.sysMisc.login.loginFailed'));
								return;
							}
							await loginSuccess();
						}
					}).catch(() => {
						// 登录错误之后，刷新验证码
						refreshCaptcha();
					});
				} else {
					errorMessage(t('message.bubu.sysMisc.login.fillLoginInfo'));
				}
			});
		};

		// 登录成功后的跳转
		const loginSuccess = async () => {
			const currentTimeInfo = currentTime.value;
			const pwdChangeCount = userInfos.value.pwd_change_count;
			if (Number(pwdChangeCount || 0) > 0) {
				state.loading.signIn = true;
				await router.push(buildPostLoginTarget(route, '/home'));
				ElMessage.success(t('message.bubu.sysMisc.login.welcomeBack', { greeting: currentTimeInfo }));
			}
			NextLoading.start();
		};
		onMounted(() => {
			//获取系统配置（若开启验证码则由 watch 自动拉取图片）
			SystemConfigStore().getSystemConfigs();
		});
    // 是否显示申请试用按钮
    const showApply = () => {
      return window.location.href.indexOf('public') != -1
    }

		return {
			t,
			refreshCaptcha,
			loginClick,
			loginSuccess,
			isShowCaptcha,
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

	@for $i from 1 through 4 {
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
