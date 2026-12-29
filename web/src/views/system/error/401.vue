<template>
	<div class="error" :style="{ height: `calc(100vh - ${initTagViewHeight})` }">
		<div class="error-flex">
			<div class="left">
				<div class="left-item">
					<div class="left-item-animation left-item-num">401</div>
					<div class="left-item-animation left-item-title">{{ $t('message.noAccess.accessTitle') }}</div>
					<div class="left-item-animation left-item-msg">{{ $t('message.noAccess.accessMsg') }}</div>
					<div class="left-item-animation left-item-btn">
						<el-button type="primary" round @click="onGoHome">{{ $t('message.noAccess.accessBtn') }}</el-button>
					</div>
				</div>
			</div>
			<div class="right">
				<div class="error-emblem">
					<el-icon :size="84"><ele-Lock /></el-icon>
				</div>
			</div>
		</div>
	</div>
</template>

<script lang="ts">
import { defineComponent, computed } from 'vue';
import { useRouter } from 'vue-router';
import { storeToRefs } from 'pinia';
import { useThemeConfig } from '/@/stores/themeConfig';
import { useTagsViewRoutes } from '/@/stores/tagsViewRoutes';

export default defineComponent({
	name: '401',
	setup() {
		const router = useRouter();
		const storesThemeConfig = useThemeConfig();
		const storesTagsViewRoutes = useTagsViewRoutes();
		const { themeConfig } = storeToRefs(storesThemeConfig);
		const { isTagsViewCurrenFull } = storeToRefs(storesTagsViewRoutes);
		const onGoHome = () => {
			router.replace('/home');
		};
		const initTagViewHeight = computed(() => {
			const { isTagsview } = themeConfig.value;
			if (isTagsViewCurrenFull.value) return '30px';
			return isTagsview ? '114px' : '80px';
		});
		return {
			onGoHome,
			initTagViewHeight,
		};
	},
});
</script>

<style scoped lang="scss">
.error {
	height: 100%;
	background-color: var(--el-bg-color-page);
	display: flex;
	.error-flex {
		margin: auto;
		display: flex;
		align-items: center;
		gap: 48px;
		max-width: 720px;
		padding: 32px;
		.left {
			flex: 1;
			.left-item {
				.left-item-animation {
					opacity: 0;
					animation-name: error-num;
					animation-duration: 0.4s;
					animation-fill-mode: forwards;
				}
				.left-item-num {
					color: var(--el-text-color-secondary);
					font-size: 52px;
					font-weight: 700;
					line-height: 1.1;
				}
				.left-item-title {
					font-size: 20px;
					font-weight: 600;
					color: var(--el-text-color-primary);
					margin: 12px 0 8px 0;
					animation-delay: 0.1s;
				}
				.left-item-msg {
					color: var(--el-text-color-secondary);
					font-size: 13px;
					line-height: 1.6;
					margin-bottom: 24px;
					animation-delay: 0.2s;
				}
				.left-item-btn {
					animation-delay: 0.2s;
				}
			}
		}
		.right {
			display: flex;
			align-items: center;
			justify-content: center;
			.error-emblem {
				width: 160px;
				height: 160px;
				border-radius: 32px;
				display: flex;
				align-items: center;
				justify-content: center;
				background: var(--el-fill-color-light);
				border: 1px solid var(--el-border-color-lighter);
				color: var(--el-text-color-secondary);
			}
		}
	}
}
</style>
