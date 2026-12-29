<template>
	<div class="personal layout-pd">
		<el-row>
			<!-- 个人信息 -->
			<el-col :span="24">
				<el-card shadow="hover" :header="t('message.bubu.sysRoleUser.personal.profileHeader')">
					<div class="personal-user">
						<div class="personal-user-left">
							<div class="personal-avatar-box">
								<img
									:src="resolvedAvatar"
									alt="Avatar"
									class="personal-avatar-img"
								/>
								<el-upload
									:show-file-list="false"
									accept="image/png,image/jpeg,image/webp,image/gif"
									:http-request="handleAvatarUpload"
								>
									<el-button size="small" link type="primary">{{ t('message.bubu.domain.actions.edit') }}</el-button>
								</el-upload>
							</div>
						</div>
						<div class="personal-user-right">
							<el-row>
								<el-col :span="24" class="personal-title mb18">
									{{
										t('message.bubu.sysRoleUser.personal.welcomeTitle', {
											greeting: currentGreeting,
											username: state.personalForm.username,
										})
									}}
								</el-col>
								<el-col :span="24">
									<el-row>
										<el-col :xs="24" :sm="8" class="personal-item mb6">
											<div class="personal-item-label">{{ t('message.bubu.sysRoleUser.personal.nameLabelColon') }}</div>
											<div class="personal-item-value">{{ state.personalForm.name }}</div>
										</el-col>
										<el-col :xs="24" :sm="16" class="personal-item mb6">
											<div class="personal-item-label">{{ t('message.bubu.sysRoleUser.personal.deptLabelColon') }}</div>
											<div class="personal-item-value">
												<el-tag>{{ state.personalForm.dept_info.dept_name }}</el-tag>
											</div>
										</el-col>
									</el-row>
								</el-col>
								<el-col :span="24">
									<el-row>
										<el-col :xs="24" :sm="24" class="personal-item mb6">
											<div class="personal-item-label">{{ t('message.bubu.sysRoleUser.personal.roleLabelColon') }}</div>
											<div class="personal-item-value">
												<el-tag v-for="(item, index) in state.personalForm.role_info" :key="index" style="margin-right: 5px">{{ item.name }}</el-tag>
											</div>
										</el-col>
									</el-row>
								</el-col>
							</el-row>
						</div>
					</div>
				</el-card>
			</el-col>

			<!-- 更新信息 -->
			<el-col :span="24">
				<el-card shadow="hover" class="mt15 personal-edit" :header="t('message.bubu.sysRoleUser.personal.accountSettingsHeader')">
					<div class="personal-edit-title">{{ t('message.bubu.sysRoleUser.personal.basicInfoTitle') }}</div>
					<el-form :model="state.personalForm" ref="userInfoFormRef" :rules="rules" size="default" label-width="80px" class="mt35 mb35">
						<el-row :gutter="35">
							<el-col :xs="24" :sm="12" :md="8" :lg="6" :xl="4" class="mb20">
								<el-form-item :label="t('message.bubu.sysRoleUser.personal.nameLabel')" prop="name">
									<el-input v-model="state.personalForm.name" :placeholder="t('message.bubu.sysRoleUser.personal.namePlaceholder')" clearable></el-input>
								</el-form-item>
							</el-col>
							<el-col :xs="24" :sm="12" :md="8" :lg="6" :xl="4" class="mb20">
								<el-form-item :label="t('message.bubu.sysRoleUser.personal.emailLabel')">
									<el-input v-model="state.personalForm.email" :placeholder="t('message.bubu.sysRoleUser.personal.emailPlaceholder')" clearable></el-input>
								</el-form-item>
							</el-col>
							<el-col :xs="24" :sm="12" :md="8" :lg="6" :xl="4" class="mb20">
								<el-form-item :label="t('message.bubu.sysRoleUser.personal.mobileLabel')" prop="mobile">
									<el-input v-model="state.personalForm.mobile" :placeholder="t('message.bubu.sysRoleUser.personal.mobilePlaceholder')" clearable></el-input>
								</el-form-item>
							</el-col>
							<el-col :xs="24" :sm="12" :md="8" :lg="6" :xl="4" class="mb20">
								<el-form-item :label="t('message.bubu.sysRoleUser.personal.genderLabel')">
									<el-select v-model="state.personalForm.gender" :placeholder="t('message.bubu.sysRoleUser.personal.genderPlaceholder')" clearable class="w100">
										<el-option v-for="(item, index) in genderList" :key="index" :label="item.label" :value="item.value"></el-option>
									</el-select>
								</el-form-item>
							</el-col>
							<el-col :xs="24" :sm="24" :md="24" :lg="24" :xl="24">
								<el-form-item>
									<el-button type="primary" @click="submitForm">
										<el-icon>
											<ele-Position />
										</el-icon>
										{{ t('message.bubu.sysRoleUser.personal.updateProfileBtn') }}
									</el-button>
								</el-form-item>
							</el-col>
						</el-row>
					</el-form>
					<div class="personal-edit-title mb15">{{ t('message.bubu.sysRoleUser.personal.securityTitle') }}</div>
					<div class="personal-edit-safe-box">
						<div class="personal-edit-safe-item">
							<div class="personal-edit-safe-item-left">
								<div class="personal-edit-safe-item-left-label">{{ t('message.bubu.sysRoleUser.personal.passwordItemLabel') }}</div>
								<div class="personal-edit-safe-item-left-value">{{ t('message.bubu.sysRoleUser.personal.passwordItemDesc') }}</div>
							</div>
							<div class="personal-edit-safe-item-right">
								<el-button text type="primary" @click="passwordFormShow = true">{{ t('message.bubu.sysRoleUser.personal.changePasswordBtn') }}</el-button>
							</div>
						</div>
					</div>
					<div class="personal-edit-safe-box">
						<div class="personal-edit-safe-item">
							<div class="personal-edit-safe-item-left">
								<div class="personal-edit-safe-item-left-label">{{ t('message.bubu.sysRoleUser.personal.boundMobileLabel') }}</div>
								<div class="personal-edit-safe-item-left-value">
									{{ t('message.bubu.sysRoleUser.personal.boundMobileDesc', { mobile: state.personalForm.mobile || '-' }) }}
								</div>
							</div>
							<div class="personal-edit-safe-item-right">
							</div>
						</div>
					</div>

					<div class="personal-edit-safe-box">
						<div class="personal-edit-safe-item">
							<div class="personal-edit-safe-item-left">
								<div class="personal-edit-safe-item-left-label">{{ t('message.bubu.sysRoleUser.personal.boundEmailLabel') }}</div>
								<div class="personal-edit-safe-item-left-value">
									{{ t('message.bubu.sysRoleUser.personal.boundEmailDesc', { email: state.personalForm.email || '-' }) }}
								</div>
							</div>
							<div class="personal-edit-safe-item-right">
							</div>
						</div>
					</div>
					<div class="personal-edit-safe-box">
						<div class="personal-edit-safe-item">
							<div class="personal-edit-safe-item-left">
								<div class="personal-edit-safe-item-left-label">{{ t('message.bubu.sysRoleUser.personal.notifPrefsLabel') }}</div>
								<div class="personal-edit-safe-item-left-value">{{ t('message.bubu.sysRoleUser.personal.notifPrefsDesc') }}</div>
							</div>
							<div class="personal-edit-safe-item-right">
								<el-button text type="primary" @click="router.push({ path: '/bubusentry/notifications', query: { tab: 'prefs' } })">
									{{ t('message.bubu.sysRoleUser.personal.configureBtn') }}
								</el-button>
							</div>
						</div>
					</div>
				</el-card>
			</el-col>
		</el-row>
		<!-- 密码修改 -->
		<el-dialog v-model="passwordFormShow" :title="t('message.bubu.sysRoleUser.personal.changePasswordDialogTitle')">
			<el-form
				ref="userPasswordFormRef"
				:model="userPasswordInfo"
				required-asterisk
				label-width="140px"
				label-position="left"
				:rules="passwordRules"
				center
			>
				<el-form-item :label="t('message.bubu.sysRoleUser.personal.currentPasswordLabel')" required prop="oldPassword">
					<el-input type="password" v-model="userPasswordInfo.oldPassword" :placeholder="t('message.bubu.sysRoleUser.personal.currentPasswordPlaceholder')" show-password clearable></el-input>
				</el-form-item>
				<el-form-item required prop="newPassword" :label="t('message.bubu.sysRoleUser.personal.newPasswordLabel')">
					<el-input type="password" v-model="userPasswordInfo.newPassword" :placeholder="t('message.bubu.sysRoleUser.personal.newPasswordPlaceholder')" show-password clearable></el-input>
				</el-form-item>
				<el-form-item required prop="newPassword2" :label="t('message.bubu.sysRoleUser.personal.confirmPasswordLabel')">
					<el-input type="password" v-model="userPasswordInfo.newPassword2" :placeholder="t('message.bubu.sysRoleUser.personal.confirmPasswordPlaceholder')" show-password clearable></el-input>
				</el-form-item>
			</el-form>
			<template #footer>
				<span class="dialog-footer">
					<el-button type="primary" @click="settingPassword"> <i class="fa fa-check"></i>{{ t('message.bubu.sysRoleUser.personal.submitBtn') }} </el-button>
				</span>
			</template>
		</el-dialog>
	</div>
</template>

<script setup lang="ts" name="personal">
import { reactive, computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import * as api from './api';
import { ElMessage } from 'element-plus';
import { useRouter } from 'vue-router';
import { useUserInfo } from '/@/stores/userInfo';
import { resetAppSession } from '/@/router/appRoutes';
import { successMessage } from '/@/utils/message';
import { getGenderOptions } from '/@/utils/systemEnums';
import { getBaseURL } from '/@/utils/baseUrl';
import defaultBubuAvatar from '/@/assets/brand/logo-mark-circle.png';

const { t } = useI18n();
const router = useRouter();
// 当前时间提示语
const currentGreeting = computed(() => {
	const hour = new Date().getHours();
	if (hour < 6) return t('message.bubu.sysRoleUser.personal.greetingEarlyMorning');
	if (hour < 12) return t('message.bubu.sysRoleUser.personal.greetingMorning');
	if (hour < 18) return t('message.bubu.sysRoleUser.personal.greetingAfternoon');
	return t('message.bubu.sysRoleUser.personal.greetingEvening');
});
const userInfoFormRef = ref();
const rules = computed(() => ({
	name: [{ required: true, message: t('message.bubu.sysRoleUser.personal.nameRequired'), trigger: 'blur' }],
	mobile: [{ pattern: /^1[3-9]\d{9}$/, message: t('message.bubu.sysRoleUser.personal.mobileInvalid') }],
}));

let selectImgVisible = ref(false);

const state = reactive<PersonalState>({
	newsInfoList: [],
	personalForm: {
		avatar: '',
		username: '',
		name: '',
		email: '',
		mobile: '',
		gender: '',
		dept_info: {
			dept_id: 0,
			dept_name: '',
		},
		role_info: [
			{
				id: 0,
				name: '',
			},
		],
	},
});

const genderList = computed(() => getGenderOptions());
const resolvedAvatar = computed(() =>
	state.personalForm.avatar ? getBaseURL(state.personalForm.avatar) : defaultBubuAvatar
);
/**
 * 获取用户个人信息
 */
const getUserInfo = function () {
	api.GetUserInfo({}).then((res: any) => {
		const { data } = res;
		state.personalForm.avatar = data.avatar || '';
		state.personalForm.username = data.username || '';
		state.personalForm.name = data.name || '';
		state.personalForm.email = data.email || '';
		state.personalForm.mobile = data.mobile || '';
		state.personalForm.gender = data.gender;
		state.personalForm.dept_info.dept_name = data.dept_info.dept_name || '';
		state.personalForm.role_info = data.role_info || [];
	});
};

/**
 * 更新用户信息
 * @param formEl
 */
const submitForm = async () => {
	if (!userInfoFormRef.value) return;
	await userInfoFormRef.value.validate((valid: boolean) => {
		if (valid) {
			api.updateUserInfo(state.personalForm).then(() => {
				ElMessage.success(t('message.bubu.domain.feedback.updateSuccess'));
				getUserInfo();
			});
		} else {
			ElMessage.error(t('message.bubu.sysRoleUser.personal.formValidationFailed'));
		}
	});
};

onMounted(() => {
	getUserInfo();
});

/**************************密码修改部分************************/
const passwordFormShow = ref(false);
const userPasswordFormRef = ref();
const userPasswordInfo = reactive({
	oldPassword: '',
	newPassword: '',
	newPassword2: '',
});

const validatePass = (_rule: any, value: string, callback: (err?: Error) => void) => {
	const pwdRegex = new RegExp('(?=.*[0-9])(?=.*[a-zA-Z]).{8,30}');
	if (value === '') {
		callback(new Error(t('message.bubu.sysRoleUser.personal.newPasswordRequired')));
	} else if (value === userPasswordInfo.oldPassword) {
		callback(new Error(t('message.bubu.sysRoleUser.personal.newPasswordSameAsOld')));
	} else if (!pwdRegex.test(value)) {
		callback(new Error(t('message.bubu.sysRoleUser.personal.passwordTooWeak')));
	} else {
		if (userPasswordInfo.newPassword2 !== '') {
			userPasswordFormRef.value.validateField('newPassword2');
		}
		callback();
	}
};
const validatePass2 = (_rule: any, value: string, callback: (err?: Error) => void) => {
	if (value === '') {
		callback(new Error(t('message.bubu.sysRoleUser.personal.confirmPasswordRequired')));
	} else if (value !== userPasswordInfo.newPassword) {
		callback(new Error(t('message.bubu.sysRoleUser.personal.passwordMismatch')));
	} else {
		callback();
	}
};

const passwordRules = computed(() => ({
	oldPassword: [
		{
			required: true,
			message: t('message.bubu.sysRoleUser.personal.oldPasswordRequired'),
			trigger: 'blur',
		},
	],
	newPassword: [{ validator: validatePass, trigger: 'blur' }],
	newPassword2: [{ validator: validatePass2, trigger: 'blur' }],
}));

/**
 * 重新设置密码
 */
const settingPassword = () => {
	userPasswordFormRef.value.validate((valid: boolean) => {
		if (valid) {
			api.UpdatePassword(userPasswordInfo).then(() => {
				ElMessage.success(t('message.bubu.sysRoleUser.personal.passwordUpdateSuccess'));
				setTimeout(() => {
					resetAppSession();
					router.replace('/login');
				}, 1000);
			});
		} else {
			ElMessage.error(t('message.bubu.sysRoleUser.personal.formValidationFailed'));
		}
	});
};

const handleAvatarUpload = async (option: { file: File }) => {
	const formdata = new FormData();
	formdata.append('file', option.file);
	const res: any = await api.uploadAvatar(formdata);
	if (res?.code === 2000 && res?.data?.url) {
		state.personalForm.avatar = res.data.url;
		successMessage(t('message.bubu.domain.feedback.updateSuccess'));
		getUserInfo();
		useUserInfo().getApiUserInfo();
	}
};
</script>

<style scoped lang="scss">
@use '/@/theme/mixins/index.scss' as mixins;
.personal {
	.personal-user {
		height: 130px;
		display: flex;
		align-items: center;
		.personal-user-left {
			width: 100px;
			height: 130px;
			display: flex;
			align-items: center;
			justify-content: center;
			.personal-avatar-box {
				display: flex;
				flex-direction: column;
				align-items: center;
				gap: 6px;
			}
			.personal-avatar-img {
				width: 78px;
				height: 78px;
				border-radius: 50%;
				object-fit: cover;
				border: 2px solid var(--ah-border, var(--el-border-color-lighter));
			}
		}
		.personal-user-right {
			flex: 1;
			padding: 0 15px;
			.personal-title {
				font-size: 18px;
				@include mixins.text-ellipsis(1);
			}
			.personal-item {
				display: flex;
				align-items: center;
				font-size: 13px;
				.personal-item-label {
					color: var(--el-text-color-secondary);
					@include mixins.text-ellipsis(1);
				}
				.personal-item-value {
					@include mixins.text-ellipsis(1);
				}
			}
		}
	}
	.personal-info {
		.personal-info-more {
			float: right;
			color: var(--el-text-color-secondary);
			font-size: 13px;
			&:hover {
				color: var(--el-color-primary);
				cursor: pointer;
			}
		}
		.personal-info-box {
			height: 130px;
			overflow: hidden;
			.personal-info-ul {
				list-style: none;
				.personal-info-li {
					font-size: 13px;
					padding-bottom: 10px;
					.personal-info-li-title {
						display: inline-block;
						@include mixins.text-ellipsis(1);
						color: var(--el-text-color-secondary);
						text-decoration: none;
					}
					& a:hover {
						color: var(--el-color-primary);
						cursor: pointer;
					}
				}
			}
		}
	}
	.personal-recommend-row {
		.personal-recommend-col {
			.personal-recommend {
				position: relative;
				height: 100px;
				border-radius: 3px;
				overflow: hidden;
				cursor: pointer;
				&:hover {
					i {
						right: 0px !important;
						bottom: 0px !important;
						transition: all ease 0.3s;
					}
				}
				i {
					position: absolute;
					right: -10px;
					bottom: -10px;
					font-size: 70px;
					transform: rotate(-30deg);
					transition: all ease 0.3s;
				}
				.personal-recommend-auto {
					padding: 15px;
					position: absolute;
					left: 0;
					top: 5%;
					color: var(--next-color-white);
					.personal-recommend-msg {
						font-size: 12px;
						margin-top: 10px;
					}
				}
			}
		}
	}
	.personal-edit {
		.personal-edit-title {
			position: relative;
			padding-left: 10px;
			color: var(--el-text-color-regular);
			&::after {
				content: '';
				width: 2px;
				height: 10px;
				position: absolute;
				left: 0;
				top: 50%;
				transform: translateY(-50%);
				background: var(--el-color-primary);
			}
		}
		.personal-edit-safe-box {
			border-bottom: 1px solid var(--el-border-color-light, #ebeef5);
			padding: 15px 0;
			.personal-edit-safe-item {
				width: 100%;
				display: flex;
				align-items: center;
				justify-content: space-between;
				.personal-edit-safe-item-left {
					flex: 1;
					overflow: hidden;
					.personal-edit-safe-item-left-label {
						color: var(--el-text-color-regular);
						margin-bottom: 5px;
					}
					.personal-edit-safe-item-left-value {
						color: var(--el-text-color-secondary);
						@include mixins.text-ellipsis(1);
						margin-right: 15px;
					}
				}
			}
			&:last-of-type {
				padding-bottom: 0;
				border-bottom: none;
			}
		}
	}
}
</style>
