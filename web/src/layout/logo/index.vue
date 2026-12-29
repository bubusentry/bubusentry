<template>
	<div class="layout-logo" v-if="setShowLogo" @click="onThemeConfigChange">
		<template v-if="hasCustomLogo">
			<img :src="customLogo" class="layout-logo-medium-img" alt="BubuSentry" />
			<span class="layout-logo-title">{{ getSystemConfig['login.site_title'] || themeConfig.globalTitle }}</span>
		</template>
		<div v-else class="layout-logo-brand">
			<img :src="logoMarkCircle" class="layout-logo-mark" alt="BubuSentry" />
			<div class="layout-logo-wordmark">
				<span class="layout-logo-name">BubuSentry</span>
				<span v-if="isZhLocale" class="layout-logo-cn">布布哨兵</span>
			</div>
		</div>
	</div>
	<div class="layout-logo-size" v-else @click="onThemeConfigChange">
		<img :src="hasCustomLogo ? customLogo : logoMarkCircle" class="layout-logo-size-img" alt="BubuSentry" />
	</div>
</template>

<script setup lang="ts" name="layoutLogo">
import { computed } from 'vue';
import { storeToRefs } from 'pinia';
import { useThemeConfig } from '/@/stores/themeConfig';
import logoMarkCircle from '/@/assets/brand/logo-mark-circle.png';
import { SystemConfigStore } from '/@/stores/systemConfig';
import { currentLocale, setSidebarCollapsed } from '/@/utils/appearance';
import _ from 'lodash-es';

const storesThemeConfig = useThemeConfig();
const { themeConfig } = storeToRefs(storesThemeConfig);

const setShowLogo = computed(() => {
	let { isCollapse, layout } = themeConfig.value;
	return !isCollapse || layout === 'classic' || document.body.clientWidth < 1000;
});

const onThemeConfigChange = () => {
	if (themeConfig.value.layout === 'transverse') return false;
	setSidebarCollapsed(!themeConfig.value.isCollapse);
};

const systemConfigStore = SystemConfigStore();
const { systemConfig } = storeToRefs(systemConfigStore);
const getSystemConfig = computed(() => systemConfig.value);

const customLogo = computed(() => String(getSystemConfig.value['login.site_logo'] || '').trim());
const hasCustomLogo = computed(() => !_.isEmpty(customLogo.value));
const isZhLocale = computed(() => currentLocale.value !== 'en');
</script>

<style scoped lang="scss">
.layout-logo {
	width: 220px;
	height: 50px;
	display: flex;
	align-items: center;
	justify-content: flex-start;
	padding: 0 14px;
	box-shadow: rgb(0 21 41 / 2%) 0px 1px 4px;
	color: var(--ah-ink-strong, #1b2a4a);
	font-size: 16px;
	cursor: pointer;
	animation: logoAnimation 0.3s ease-in-out;

	.layout-logo-brand {
		display: inline-flex;
		align-items: center;
		gap: 9px;
		min-width: 0;
	}

	.layout-logo-mark {
		width: 30px;
		height: 30px;
		object-fit: contain;
		display: block;
		flex-shrink: 0;
	}

	.layout-logo-wordmark {
		display: inline-flex;
		align-items: baseline;
		gap: 6px;
		min-width: 0;
	}

	.layout-logo-name {
		font-size: 16px;
		font-weight: 700;
		letter-spacing: -0.02em;
		color: var(--ah-ink-strong, #1b2a4a);
		line-height: 1;
		white-space: nowrap;
	}

	.layout-logo-cn {
		font-size: 11.5px;
		font-weight: 500;
		color: var(--ah-ink-muted, #64748b);
		padding-left: 6px;
		border-left: 1px solid var(--ah-border-strong, #cbd5e1);
		line-height: 1;
		white-space: nowrap;
	}

	.layout-logo-title {
		white-space: nowrap;
		display: inline-block;
		font-size: 17px;
		font-weight: 700;
		color: var(--ah-ink-strong, #1b2a4a);
	}

	&-medium-img {
		width: 32px;
		height: 32px;
		object-fit: contain;
		margin-right: 8px;
	}
}

.layout-logo-size {
	width: 100%;
	height: 50px;
	display: flex;
	align-items: center;
	justify-content: center;
	cursor: pointer;
	animation: logoAnimation 0.3s ease-in-out;

	&-img {
		width: 32px;
		height: 32px;
		object-fit: contain;
		margin: auto;
	}
}
</style>
