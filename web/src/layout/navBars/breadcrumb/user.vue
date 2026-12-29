<template>
	<div class="layout-navbars-breadcrumb-user pr15" :style="{ flex: layoutUserFlexNum }">
		<div v-if="workspaceStore.workspaces.length > 0" class="ws-switcher-wrap">
			<span class="ws-switcher-label">{{ t('message.bubu.topbar.workspace') }}</span>
			<el-select
				:model-value="workspaceStore.activeWorkspace?.workspace_id"
				size="small"
				:placeholder="t('message.bubu.topbar.switchWorkspace')"
				style="width: 175px"
				@change="onWorkspaceSwitch"
			>
				<el-option
					v-for="ws in workspaceStore.workspaces"
					:key="ws.workspace_id"
					:label="ws.name"
					:value="ws.workspace_id"
				>
					<div style="display: flex; justify-content: space-between; align-items: center; gap: 8px">
						<span>{{ ws.name }}</span>
						<el-tag size="small" effect="plain">{{ ws.role_code }}</el-tag>
					</div>
				</el-option>
			</el-select>
		</div>

		<AppearanceLocaleControls :show-fullscreen="true" class="topbar-controls" />

		<el-dropdown :show-timeout="70" :hide-timeout="50" @command="onHandleCommandClick">
			<span class="layout-navbars-breadcrumb-user-link">
				<el-badge is-dot class="item online-status">
					<img :src="userInfos.avatar || defaultBubuAvatar" class="layout-navbars-breadcrumb-user-link-photo mr5" />
				</el-badge>
				{{ userInfos.username === '' ? 'common' : userInfos.username }}
				<el-icon class="el-icon--right">
					<ele-ArrowDown />
				</el-icon>
			</span>
			<template #dropdown>
				<el-dropdown-menu>
					<el-dropdown-item command="/home">{{ t('message.bubu.topbar.home') }}</el-dropdown-item>
					<el-dropdown-item command="/personal">{{ t('message.bubu.topbar.profile') }}</el-dropdown-item>
					<el-dropdown-item divided command="logOut">{{ t('message.bubu.topbar.logout') }}</el-dropdown-item>
				</el-dropdown-menu>
			</template>
		</el-dropdown>
	</div>
</template>

<script setup lang="ts" name="layoutBreadcrumbUser">
import { computed, onMounted, watch } from 'vue';
import { useRouter } from 'vue-router';
import { ElMessageBox, ElMessage } from 'element-plus';
import { useI18n } from 'vue-i18n';
import { storeToRefs } from 'pinia';
import { useUserInfo } from '/@/stores/userInfo';
import { useThemeConfig } from '/@/stores/themeConfig';
import { useWorkspaceStore } from '/@/stores/workspace';
import { resetAppSession } from '/@/router/appRoutes';
import defaultBubuAvatar from '/@/assets/brand/logo-mark-circle.png';
import AppearanceLocaleControls from '/@/components/bubusentry/AppearanceLocaleControls.vue';

const { t } = useI18n();
const router = useRouter();
const stores = useUserInfo();
const storesThemeConfig = useThemeConfig();
const workspaceStore = useWorkspaceStore();

const onWorkspaceSwitch = (workspaceId: number) => {
	const ok = workspaceStore.setActiveWorkspace(workspaceId);
	if (ok) {
		ElMessage.success(t('message.bubu.topbar.workspaceSwitched'));
	} else {
		ElMessage.warning(t('message.bubu.topbar.workspaceSwitchInvalid'));
	}
};

watch(
	() => workspaceStore.revokedSelection,
	(revoked) => {
		if (revoked) {
			ElMessage.warning({ message: t('message.bubu.topbar.workspaceRevoked'), grouping: true });
		}
	}
);

const { userInfos } = storeToRefs(stores);
const { themeConfig } = storeToRefs(storesThemeConfig);

const layoutUserFlexNum = computed(() => {
	const { layout, isClassicSplitMenu } = themeConfig.value;
	const layoutArr: string[] = ['defaults', 'columns'];
	if (layoutArr.includes(layout) || (layout === 'classic' && !isClassicSplitMenu)) return '1';
	return '';
});

const onHandleCommandClick = (path: string) => {
	if (path === 'logOut') {
		ElMessageBox({
			closeOnClickModal: false,
			closeOnPressEscape: false,
			title: t('message.user.logOutTitle'),
			message: t('message.user.logOutMessage'),
			showCancelButton: true,
			confirmButtonText: t('message.user.logOutConfirm'),
			cancelButtonText: t('message.user.logOutCancel'),
			buttonSize: 'default',
			beforeClose: (action, instance, done) => {
				if (action === 'confirm') {
					instance.confirmButtonLoading = true;
					instance.confirmButtonText = t('message.user.logOutExit');
					setTimeout(() => {
						done();
						setTimeout(() => {
							instance.confirmButtonLoading = false;
						}, 300);
					}, 400);
				} else {
					done();
				}
			},
		})
			.then(async () => {
				resetAppSession();
				await router.replace('/login');
			})
			.catch(() => {});
	} else {
		router.push(path);
	}
};

onMounted(() => {
	if (!workspaceStore.loaded) {
		workspaceStore.fetchPermissions();
	}
});
</script>

<style scoped lang="scss">
.layout-navbars-breadcrumb-user {
	display: flex;
	align-items: center;
	justify-content: flex-end;
	gap: 10px;

	.ws-switcher-wrap {
		display: inline-flex;
		align-items: center;
		gap: 6px;
		padding: 2px 8px;
		border-radius: 8px;
		background: var(--ah-accent-soft, rgba(37, 99, 235, 0.06));
		border: 1px solid var(--ah-border, rgba(37, 99, 235, 0.16));
	}

	.ws-switcher-label {
		font-size: 12px;
		font-weight: 600;
		color: var(--ah-accent-link, #2563eb);
		white-space: nowrap;
	}

	.topbar-controls {
		margin-right: 4px;
	}

	&-link {
		height: 100%;
		display: flex;
		align-items: center;
		white-space: nowrap;
		color: var(--next-bg-topBarColor);
		cursor: pointer;

		&-photo {
			width: 25px;
			height: 25px;
			border-radius: 100%;
		}
	}

	:deep(.el-dropdown) {
		color: var(--next-bg-topBarColor);
	}

	:deep(.el-badge) {
		height: 40px;
		line-height: 40px;
		display: flex;
		align-items: center;
	}

	:deep(.el-badge__content.is-fixed) {
		top: 12px;
	}

	.online-status {
		cursor: pointer;
		:deep(.el-badge__content.is-fixed) {
			top: 30px;
			font-size: 14px;
			left: 5px;
			height: 12px;
			width: 12px;
			padding: 0;
			background-color: #18bc9c;
		}
	}
}
</style>
