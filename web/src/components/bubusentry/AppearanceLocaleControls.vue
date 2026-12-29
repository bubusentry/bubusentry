<template>
	<div class="bubu-appearance-locale-controls" :class="{ 'is-compact': compact }">
		<!-- Language Switcher (简体中文 / English) -->
		<el-dropdown
			trigger="click"
			placement="bottom-end"
			popper-class="bubu-ctrl-dropdown"
			@command="handleLocaleCommand"
		>
			<button
				type="button"
				class="bubu-ctrl-btn"
				:title="t('message.bubu.locale.title')"
				:aria-label="t('message.bubu.locale.title')"
			>
				<svg class="bubu-ctrl-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
					<path d="m5 8 6 6" />
					<path d="m4 14 6-6 2-3" />
					<path d="M2 5h12" />
					<path d="M7 2h1" />
					<path d="m22 22-5-10-5 10" />
					<path d="M14 18h6" />
				</svg>
			</button>
			<template #dropdown>
				<el-dropdown-menu>
					<el-dropdown-item
						command="zh-cn"
						:class="{ 'is-selected': currentLocale === 'zh-cn' }"
					>
						<span>{{ t('message.bubu.locale.zhCN') }}</span>
					</el-dropdown-item>
					<el-dropdown-item
						command="en"
						:class="{ 'is-selected': currentLocale === 'en' }"
					>
						<span>{{ t('message.bubu.locale.enUS') }}</span>
					</el-dropdown-item>
				</el-dropdown-menu>
			</template>
		</el-dropdown>

		<!-- Appearance Switcher (Light / Dark / System) -->
		<el-dropdown
			trigger="click"
			placement="bottom-end"
			popper-class="bubu-ctrl-dropdown"
			@command="handleAppearanceCommand"
		>
			<button
				type="button"
				class="bubu-ctrl-btn"
				:title="t('message.bubu.appearance.title')"
				:aria-label="t('message.bubu.appearance.title')"
			>
				<!-- Moon icon when effective theme is dark -->
				<svg v-if="resolvedIsDark" class="bubu-ctrl-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
					<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" />
				</svg>
				<!-- Sun icon when effective theme is light -->
				<svg v-else class="bubu-ctrl-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
					<circle cx="12" cy="12" r="4" />
					<path d="M12 2v2" />
					<path d="M12 20v2" />
					<path d="m4.93 4.93 1.41 1.41" />
					<path d="m17.66 17.66 1.41 1.41" />
					<path d="M2 12h2" />
					<path d="M20 12h2" />
					<path d="m6.34 17.66-1.41 1.41" />
					<path d="m19.07 4.93-1.41 1.41" />
				</svg>
			</button>
			<template #dropdown>
				<el-dropdown-menu>
					<el-dropdown-item
						command="light"
						:class="{ 'is-selected': appearanceMode === 'light' }"
					>
						<svg class="bubu-menu-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
							<circle cx="12" cy="12" r="4" />
							<path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" />
						</svg>
						<span>{{ t('message.bubu.appearance.light') }}</span>
					</el-dropdown-item>
					<el-dropdown-item
						command="dark"
						:class="{ 'is-selected': appearanceMode === 'dark' }"
					>
						<svg class="bubu-menu-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
							<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" />
						</svg>
						<span>{{ t('message.bubu.appearance.dark') }}</span>
					</el-dropdown-item>
					<el-dropdown-item
						command="system"
						:class="{ 'is-selected': appearanceMode === 'system' }"
					>
						<svg class="bubu-menu-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
							<rect width="20" height="14" x="2" y="3" rx="2" />
							<line x1="8" x2="16" y1="21" y2="21" />
							<line x1="12" x2="12" y1="17" y2="21" />
						</svg>
						<span>{{ t('message.bubu.appearance.system') }}</span>
					</el-dropdown-item>
				</el-dropdown-menu>
			</template>
		</el-dropdown>

		<!-- Optional Fullscreen Toggle (Main Console Topbar) -->
		<button
			v-if="showFullscreen"
			type="button"
			class="bubu-ctrl-btn"
			:title="isFullscreen ? t('message.bubu.topbar.fullscreenExit') : t('message.bubu.topbar.fullscreenEnter')"
			:aria-label="isFullscreen ? t('message.bubu.topbar.fullscreenExit') : t('message.bubu.topbar.fullscreenEnter')"
			@click="onFullscreenClick"
		>
			<svg v-if="isFullscreen" class="bubu-ctrl-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
				<path d="M8 3v3a2 2 0 0 1-2 2H3" />
				<path d="M21 8h-3a2 2 0 0 1-2-2V3" />
				<path d="M3 16h3a2 2 0 0 1 2 2v3" />
				<path d="M16 21v-3a2 2 0 0 1 2-2h3" />
			</svg>
			<svg v-else class="bubu-ctrl-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">
				<path d="M8 3H5a2 2 0 0 0-2 2v3" />
				<path d="M21 8V5a2 2 0 0 0-2-2h-3" />
				<path d="M3 16v3a2 2 0 0 0 2 2h3" />
				<path d="M16 21h3a2 2 0 0 0 2-2v-3" />
			</svg>
		</button>
	</div>
</template>

<script setup lang="ts" name="AppearanceLocaleControls">
import { ref, onMounted, onUnmounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import screenfull from 'screenfull';
import {
	appearanceMode,
	resolvedIsDark,
	currentLocale,
	setAppearanceMode,
	setAppLocale,
	type AppearanceMode,
	type AppLocale,
} from '/@/utils/appearance';

const props = withDefaults(
	defineProps<{
		showFullscreen?: boolean;
		compact?: boolean;
	}>(),
	{
		showFullscreen: false,
		compact: false,
	}
);

const { t } = useI18n();
const isFullscreen = ref(false);

const syncFullscreenState = () => {
	if (screenfull.isEnabled) {
		isFullscreen.value = Boolean(screenfull.isFullscreen);
	}
};

const handleLocaleCommand = (lang: AppLocale) => {
	setAppLocale(lang);
};

const handleAppearanceCommand = (mode: AppearanceMode) => {
	setAppearanceMode(mode);
};

const onFullscreenClick = async () => {
	if (!screenfull.isEnabled) {
		ElMessage.warning(t('message.bubu.topbar.fullscreenUnsupported'));
		return;
	}
	try {
		await screenfull.toggle();
		syncFullscreenState();
	} catch {
		ElMessage.warning(t('message.bubu.topbar.fullscreenUnsupported'));
	}
};

onMounted(() => {
	if (props.showFullscreen && screenfull.isEnabled) {
		syncFullscreenState();
		screenfull.on('change', syncFullscreenState);
	}
});

onUnmounted(() => {
	if (props.showFullscreen && screenfull.isEnabled) {
		screenfull.off('change', syncFullscreenState);
	}
});
</script>

<style scoped lang="scss">
.bubu-appearance-locale-controls {
	display: inline-flex;
	align-items: center;
	gap: 8px;

	&.is-compact {
		gap: 6px;
		.bubu-ctrl-btn {
			width: 30px;
			height: 30px;
			border-radius: 7px;
		}
	}
}

.bubu-ctrl-btn {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	width: 32px;
	height: 32px;
	padding: 0;
	border-radius: 8px;
	border: 1px solid var(--ah-border, #e4e4e7);
	background: var(--ah-surface, #ffffff);
	color: var(--ah-ink, #18181b);
	cursor: pointer;
	outline: none;
	transition: background-color 0.14s ease, border-color 0.14s ease, color 0.14s ease, box-shadow 0.14s ease;

	&:hover {
		background: var(--ah-surface-subtle, #f4f4f5);
		border-color: var(--ah-border-strong, #d4d4d8);
	}

	&:focus-visible {
		box-shadow: 0 0 0 2px var(--el-color-primary-light-7, rgba(27, 42, 74, 0.25));
	}
}

.bubu-ctrl-svg {
	width: 16px;
	height: 16px;
	flex-shrink: 0;
}

.bubu-menu-svg {
	width: 15px;
	height: 15px;
	margin-right: 8px;
	flex-shrink: 0;
	opacity: 0.78;
}
</style>

<style lang="scss">
.bubu-ctrl-dropdown {
	border-radius: 10px !important;
	padding: 4px !important;
	min-width: 128px;
	box-shadow: 0 10px 28px -6px rgba(15, 23, 42, 0.14), 0 0 0 1px var(--ah-border, #e6e8ec) !important;

	.el-dropdown-menu {
		padding: 2px !important;
		border: none !important;
		background: transparent !important;
	}

	.el-dropdown-menu__item {
		display: flex;
		align-items: center;
		border-radius: 7px;
		padding: 7px 12px !important;
		font-size: 13.5px;
		line-height: 1.4;
		color: var(--ah-ink, #18181b);
		margin: 1px 0;

		&:hover {
			background: var(--ah-surface-subtle, #f4f4f5) !important;
			color: var(--ah-ink, #18181b) !important;
		}

		&.is-selected {
			background: var(--ah-surface-hover, #f1f3f5) !important;
			font-weight: 600;
			color: var(--ah-ink, #18181b) !important;
		}
	}
}
</style>
