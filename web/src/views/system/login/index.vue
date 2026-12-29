<template>
	<div class="login-page-root">
		<div class="login-container flex z-10" :class="{ 'is-dark': isDarkMode }">
		<div class="login-floating-controls">
			<AppearanceLocaleControls :show-fullscreen="false" />
		</div>
		<div class="login-left">
			<div class="login-left-logo">
				<img :src="siteLogo" alt="BubuSentry" />
				<div class="login-left-logo-text">
					<span>{{ getSystemConfig['login.site_title'] || getThemeConfig.globalViceTitle }}</span>
					<span class="login-left-logo-text-msg" style="margin-top: 5px">{{
						getSystemConfig['login.site_name'] || t('message.bubu.login.brandSubtitle')
					}}</span>
				</div>
			</div>
		</div>
		<div class="login-right flex z-10">
			<div class="login-right-warp flex-margin">
				<div class="login-right-warp-mian">
					<div class="login-right-warp-main-title">
						{{ userInfos.pwd_change_count === 0 ? t('message.bubu.sysMisc.login.changePwdTitle') : t('message.bubu.login.submitBtn') }}
					</div>
					<div class="login-right-warp-main-form" v-loading="ssoCallbackLoading" :element-loading-text="t('message.bubu.login.ssoLoading')">
						<div v-if="!state.isScan">
							<el-tabs v-model="state.tabsActiveName">
								<el-tab-pane :label="t('message.bubu.sysMisc.login.changePwdTitle')" name="changePwd" v-if="userInfos.pwd_change_count === 0">
									<ChangePwd />
								</el-tab-pane>
								<template v-else>
									<el-tab-pane
										v-if="authOptions.allow_password_login"
										:label="t('message.bubu.login.accountTab')"
										name="account"
									>
										<Account />
									</el-tab-pane>
									<el-tab-pane
										v-if="authOptions.allow_mobile_code_login"
										:label="t('message.bubu.login.mobileTab')"
										name="mobile"
									>
										<Mobile
											:code-providers="authOptions.code_providers"
											:cooldown-seconds="authOptions.login_code_cooldown_seconds"
											:default-redirect="authOptions.sso_default_redirect_path"
										/>
									</el-tab-pane>
								</template>
							</el-tabs>
						</div>
						<OAuth2 :sso-providers="authOptions.sso_providers" />
					</div>
				</div>
			</div>
		</div>

		<div class="login-authorization z-10">
			<p>Copyright © {{ getSystemConfig['login.copyright'] || t('message.bubu.sysMisc.login.defaultCopyright') }}</p>
		</div>
	</div>
		<div v-if="effectiveBg" class="login-bg-wrap">
			<img :src="effectiveBg" class="loginBg fixed inset-0 z-1 w-full h-full object-cover" alt="BubuSentry" />
			<div
				v-if="isDarkMode && hasCustomSiteBg"
				class="login-bg-scrim is-dark-custom fixed inset-0 z-1"
			/>
		</div>
	</div>
</template>

<script setup lang="ts" name="loginIndex">
import { defineAsyncComponent, onMounted, reactive, computed, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import AppearanceLocaleControls from '/@/components/bubusentry/AppearanceLocaleControls.vue';
import { storeToRefs } from 'pinia';
import { useThemeConfig } from '/@/stores/themeConfig';
import { NextLoading } from '/@/utils/loading';
import { resolvedIsDark } from '/@/utils/appearance';
import logoMarkCircle from '/@/assets/brand/logo-mark-circle.png';
import loginBg from '/@/assets/brand/login-bg.jpeg';
import loginBgDark from '/@/assets/brand/login-bg-dark.jpeg';
import { SystemConfigStore } from '/@/stores/systemConfig';
import { publicAuthApi, type PublicAuthOptions } from '/@/api/bubusentry/identity';
import { finalizeJwtLogin } from './authHelper';
// 引入组件
const Account = defineAsyncComponent(() => import('/@/views/system/login/component/account.vue'));
const Mobile = defineAsyncComponent(() => import('/@/views/system/login/component/mobile.vue'));
const Scan = defineAsyncComponent(() => import('/@/views/system/login/component/scan.vue'));
const ChangePwd = defineAsyncComponent(() => import('/@/views/system/login/component/changePwd.vue'));
const OAuth2 = defineAsyncComponent(() => import('/@/views/system/login/component/oauth2.vue'));

import _ from 'lodash-es';
import { useUserInfo } from '/@/stores/userInfo';
const { userInfos } = storeToRefs(useUserInfo());

// 定义变量内容
const { t } = useI18n();
const storesThemeConfig = useThemeConfig();
const { themeConfig } = storeToRefs(storesThemeConfig);
const state = reactive({
	tabsActiveName: 'account',
	isScan: false,
});

watch(
	() => userInfos.value.pwd_change_count,
	(val) => {
		if (val === 0) {
			state.tabsActiveName = 'changePwd';
		} else {
			state.tabsActiveName = 'account';
		}
	},
	{ deep: true, immediate: true }
);

// 获取布局配置信息
const getThemeConfig = computed(() => {
	return themeConfig.value;
});

const systemConfigStore = SystemConfigStore();
const { systemConfig } = storeToRefs(systemConfigStore);
const getSystemConfig = computed(() => {
	return systemConfig.value;
});

const siteLogo = computed(() => {
	if (!_.isEmpty(getSystemConfig.value['login.site_logo'])) {
		return getSystemConfig.value['login.site_logo'];
	}
	return logoMarkCircle;
});

const siteBg = computed(() => {
	if (!_.isEmpty(getSystemConfig.value['login.login_background'])) {
		return getSystemConfig.value['login.login_background'];
	}
});

const isDarkMode = computed(() => resolvedIsDark.value);
const hasCustomSiteBg = computed(() => Boolean(siteBg.value));
const effectiveBg = computed(() => siteBg.value || (isDarkMode.value ? loginBgDark : loginBg));

const route = useRoute();
const router = useRouter();
const ssoCallbackLoading = ref(false);
const authOptions = reactive<PublicAuthOptions>({
	allow_password_login: true,
	allow_mobile_password_login: true,
	allow_email_password_login: true,
	allow_mobile_code_login: false,
	login_code_cooldown_seconds: 60,
	sso_default_redirect_path: '/home',
	sso_providers: [],
	code_providers: [],
});

async function handlePendingSsoCallback() {
	const rawProvider = Number(route.query.sso_provider || new URLSearchParams(window.location.search).get('sso_provider'));
	const code = String(route.query.code || new URLSearchParams(window.location.search).get('code') || '').trim();
	const ssoState = String(route.query.state || new URLSearchParams(window.location.search).get('state') || '').trim();
	if (!rawProvider || !code || !ssoState) return;

	ssoCallbackLoading.value = true;
	try {
		const redirectUri = `${window.location.origin}/?sso_provider=${rawProvider}`;
		const res = await publicAuthApi.submitSsoCallback(rawProvider, {
			code,
			state: ssoState,
			redirect_uri: redirectUri,
		});
		if (window.location.search) {
			window.history.replaceState({}, '', window.location.pathname + window.location.hash);
		}
		await finalizeJwtLogin(res, router, route, authOptions.sso_default_redirect_path || '/');
	} catch (err: any) {
		ElMessage.error(err?.response?.data?.detail || err?.message || t('message.bubu.sysMisc.login.ssoVerifyFailed'));
	} finally {
		ssoCallbackLoading.value = false;
	}
}

// 页面加载时
onMounted(async () => {
	NextLoading.done();
	try {
		const opts = await publicAuthApi.getOptions();
		Object.assign(authOptions, opts);
		if (!opts.allow_password_login && opts.allow_mobile_code_login) {
			state.tabsActiveName = 'mobile';
		}
	} catch {
		// Keep default password login fallback
	}
	await handlePendingSsoCallback();
});
</script>

<style scoped lang="scss">
.login-floating-controls {
	position: fixed;
	top: 20px;
	right: 24px;
	z-index: 30;
}

.login-bg-scrim {
	pointer-events: none;
	background: transparent;
	transition: background-color 0.2s ease;
}

.login-bg-scrim.is-dark-custom {
	background: rgba(11, 17, 32, 0.72);
}

.login-container.is-dark {
	.login-left .login-left-logo .login-left-logo-text {
		span {
			color: #f8fafc;
		}
		.login-left-logo-text-msg {
			color: #94a3b8;
		}
	}

	.login-right .login-right-warp .login-right-warp-mian {
		background: rgba(15, 23, 42, 0.76);
		border: 1px solid rgba(148, 163, 184, 0.18);
		border-radius: var(--ah-radius-panel, 16px);
		backdrop-filter: blur(16px);
		box-shadow: 0 24px 64px rgba(2, 6, 23, 0.58);

		.login-right-warp-main-title {
			color: #f8fafc;
		}

		:deep(.el-tabs__item) {
			color: #94a3b8;
		}
		:deep(.el-tabs__item.is-active) {
			color: #38bdf8;
		}
		:deep(.el-tabs__nav-wrap::after) {
			background-color: rgba(148, 163, 184, 0.2);
		}
	}

	.login-authorization p {
		color: rgba(148, 163, 184, 0.78);
	}
}

.login-page-root {
	position: relative;
	width: 100%;
	height: 100%;
}

.login-container {
	height: 100%;
	background: transparent;

	.login-left {
		flex: 1;
		position: relative;
		background-color: transparent;
		margin-right: 100px;

		.login-left-logo {
			display: flex;
			align-items: center;
			position: absolute;
			top: 50px;
			left: 80px;
			z-index: 1;
			animation: logoAnimation 0.3s ease;

			img {
				width: 52px;
				height: 52px;
			}

			.login-left-logo-text {
				display: flex;
				flex-direction: column;

				span {
					margin-left: 10px;
					font-size: 16px;
					color: var(--el-color-primary);
				}

				.login-left-logo-text-msg {
					font-size: 12px;
					color: var(--el-color-primary);
				}
			}
		}

		.login-left-img {
			position: absolute;
			top: 50%;
			left: 50%;
			transform: translate(-50%, -50%);
			width: 100%;
			height: 52%;

			img {
				width: 100%;
				height: 100%;
				animation: error-num 0.6s ease;
			}
		}

		.login-left-waves {
			position: absolute;
			top: 0;
			right: -100px;
		}
	}

	.login-right {
		width: 700px;
		max-height: 100vh;
		overflow-y: auto;

		.login-right-warp {
			//border: 1px solid var(--el-color-primary-light-3);
			border-radius: 3px;
			width: 500px;
			min-height: 500px;
			height: auto;
			position: relative;
			overflow: visible;
			//background-color: var(--el-color-white);

			.login-right-warp-one,
			.login-right-warp-two {
				position: absolute;
				display: block;
				width: inherit;
				height: inherit;

				&::before,
				&::after {
					content: '';
					position: absolute;
					z-index: 1;
				}
			}

			.login-right-warp-one {
				&::before {
					filter: hue-rotate(0deg);
					top: 0px;
					left: 0;
					width: 100%;
					height: 3px;
					background: linear-gradient(90deg, transparent, var(--el-color-primary));
					animation: loginLeft 3s linear infinite;
				}

				&::after {
					filter: hue-rotate(60deg);
					top: -100%;
					right: 2px;
					width: 3px;
					height: 100%;
					background: linear-gradient(180deg, transparent, var(--el-color-primary));
					animation: loginTop 3s linear infinite;
					animation-delay: 0.7s;
				}
			}

			.login-right-warp-two {
				&::before {
					filter: hue-rotate(120deg);
					bottom: 2px;
					right: -100%;
					width: 100%;
					height: 3px;
					background: linear-gradient(270deg, transparent, var(--el-color-primary));
					animation: loginRight 3s linear infinite;
					animation-delay: 1.4s;
				}

				&::after {
					filter: hue-rotate(300deg);
					bottom: -100%;
					left: 0px;
					width: 3px;
					height: 100%;
					background: linear-gradient(360deg, transparent, var(--el-color-primary));
					animation: loginBottom 3s linear infinite;
					animation-delay: 2.1s;
				}
			}

			.login-right-warp-mian {
				display: flex;
				flex-direction: column;
				min-height: 100%;

				.login-right-warp-main-title {
					height: 84px;
					line-height: 84px;
					font-size: 30px;
					font-weight: 600;
					text-align: center;
					letter-spacing: 3px;
					animation: logoAnimation 0.3s ease;
					animation-delay: 0.3s;
					color: var(--el-text-color-primary);
				}

				.login-right-warp-main-form {
					flex: 1;
					padding: 0 44px 32px;

					.login-content-main-sacn {
						position: absolute;
						top: 2px;
						right: 12px;
						width: 50px;
						height: 50px;
						overflow: hidden;
						cursor: pointer;
						transition: all ease 0.3s;
						color: var(--el-color-primary);

						&-delta {
							position: absolute;
							width: 35px;
							height: 70px;
							z-index: 2;
							top: 2px;
							right: 21px;
							background: var(--el-color-white);
							transform: rotate(-45deg);
						}

						&:hover {
							opacity: 1;
							transition: all ease 0.3s;
							color: var(--el-color-primary) !important;
						}

						i {
							width: 47px;
							height: 50px;
							display: inline-block;
							font-size: 48px;
							position: absolute;
							right: 1px;
							top: 0px;
						}
					}
				}
			}
		}
	}

	.login-authorization {
		position: absolute;
		bottom: 30px;
		left: 0;
		right: 0;
		text-align: center;

		p {
			font-size: 14px;
			color: rgba(0, 0, 0, 0.5);
		}

		a {
			color: var(--el-color-primary);
			margin: 0 5px;
		}
	}
}
</style>
