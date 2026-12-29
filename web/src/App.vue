<template>
	<el-config-provider :size="getGlobalComponentSize" :locale="getGlobalI18n">
		<div v-show="themeConfig.lockScreenTime > 1" class="app-router-shell">
			<router-view />
		</div>
		<LockScreen v-if="themeConfig.isLockScreen" />
		<CloseFull v-if="!themeConfig.isLockScreen" />
	</el-config-provider>
</template>

<script setup lang="ts" name="app">
import { defineAsyncComponent, computed, onBeforeMount, onMounted, onUnmounted, nextTick } from 'vue';
import { useI18n } from 'vue-i18n';
import { storeToRefs } from 'pinia';
import { useTagsViewRoutes } from '/@/stores/tagsViewRoutes';
import { useThemeConfig } from '/@/stores/themeConfig';
import { Session } from '/@/utils/storage';
import setIntroduction from '/@/utils/setIconfont';
import { initAppearanceAndLocale, disposeAppearanceListener } from '/@/utils/appearance';

const LockScreen = defineAsyncComponent(() => import('/@/layout/lockScreen/index.vue'));
const CloseFull = defineAsyncComponent(() => import('/@/layout/navBars/breadcrumb/closeFull.vue'));

const { messages, locale } = useI18n();
const stores = useTagsViewRoutes();
const storesThemeConfig = useThemeConfig();
const { themeConfig } = storeToRefs(storesThemeConfig);

const getGlobalComponentSize = computed(() => 'default');

const getGlobalI18n = computed(() => {
	return (messages.value as Record<string, any>)[locale.value] || (messages.value as Record<string, any>)['zh-cn'];
});

onBeforeMount(() => {
	setIntroduction.cssCdn();
	setIntroduction.jsCdn();
});

onMounted(() => {
	initAppearanceAndLocale();
	nextTick(() => {
		if (Session.get('isTagsViewCurrenFull')) {
			stores.setCurrenFullscreen(Session.get('isTagsViewCurrenFull'));
		}
	});
});

onUnmounted(() => {
	disposeAppearanceListener();
});
</script>

<style scoped>
.app-router-shell {
	width: 100%;
	height: 100%;
}
</style>
