<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';

const props = withDefaults(
	defineProps<{
		title: string;
		subtitle?: string;
		pluginCount?: number;
		configuredCount?: number;
		storageKey?: string;
		compactViewportMaxWidth?: number;
		compactViewportMaxHeight?: number;
		framed?: boolean;
	}>(),
	{
		subtitle: '',
		pluginCount: 0,
		configuredCount: 0,
		storageKey: '',
		compactViewportMaxWidth: 1560,
		compactViewportMaxHeight: 900,
		framed: true,
	}
);

const { t } = useI18n();

const STORAGE_PREFIX = 'bubu_catalog_collapsed:';

function readStoredPreference(): boolean | null {
	if (!props.storageKey || typeof window === 'undefined' || !window.localStorage) return null;
	try {
		const raw = window.localStorage.getItem(`${STORAGE_PREFIX}${props.storageKey}`);
		if (raw === '1') return true;
		if (raw === '0') return false;
		return null;
	} catch {
		return null;
	}
}

function writeStoredPreference(val: boolean): void {
	if (!props.storageKey || typeof window === 'undefined' || !window.localStorage) return;
	try {
		window.localStorage.setItem(`${STORAGE_PREFIX}${props.storageKey}`, val ? '1' : '0');
	} catch {
		// ignore storage quota errors
	}
}

function isCompactViewport(): boolean {
	if (typeof window === 'undefined') return false;
	const w = Number(window.innerWidth || 0);
	const h = Number(window.innerHeight || 0);
	const narrowWidth = w > 0 && w <= props.compactViewportMaxWidth;
	const shortHeight = h > 0 && h <= props.compactViewportMaxHeight;
	return narrowWidth || shortHeight;
}

function computeDefaultCollapsed(configured: number): boolean {
	if (configured <= 0) return false;
	return isCompactViewport();
}

const storedPref = readStoredPreference();
const userToggled = ref(storedPref !== null);
const collapsed = ref<boolean>(storedPref !== null ? storedPref : computeDefaultCollapsed(props.configuredCount));

watch(
	() => props.configuredCount,
	(nextCount) => {
		if (userToggled.value) return;
		collapsed.value = computeDefaultCollapsed(nextCount);
	}
);

const toggleLabel = computed(() =>
	collapsed.value
		? t('message.bubu.components.catalogSection.expandBtn')
		: t('message.bubu.components.catalogSection.collapseBtn')
);

function setCollapsed(val: boolean, persist = true): void {
	collapsed.value = val;
	if (persist) {
		userToggled.value = true;
		writeStoredPreference(val);
	}
}

function toggle(): void {
	setCollapsed(!collapsed.value, true);
}

defineExpose({ collapsed, toggle, setCollapsed });
</script>

<template>
	<section
		class="bubu-catalog-section"
		:class="{ 'is-framed': props.framed, 'is-collapsed': collapsed }"
	>
		<div class="bubu-catalog-head">
			<div class="bubu-catalog-head-row">
				<div class="bubu-catalog-head-left">
					<span class="bubu-catalog-title">{{ props.title }}</span>
					<el-tag v-if="props.pluginCount > 0" size="small" type="info" effect="plain">
						{{ t('message.bubu.components.catalogSection.availableCount', { count: props.pluginCount }) }}
					</el-tag>
				</div>
				<div class="bubu-catalog-head-right">
					<slot name="header-extra" />
					<el-button link type="primary" size="small" class="bubu-catalog-toggle" @click="toggle">
						<span>{{ toggleLabel }}</span>
						<span class="bubu-catalog-caret" aria-hidden="true">{{ collapsed ? '▾' : '▴' }}</span>
					</el-button>
				</div>
			</div>
			<div v-if="props.subtitle && !collapsed" class="bubu-catalog-sub">{{ props.subtitle }}</div>
		</div>
		<div v-show="!collapsed" class="bubu-catalog-body">
			<slot />
		</div>
	</section>
</template>

<style scoped lang="scss">
.bubu-catalog-section {
	margin-bottom: 14px;
}
.bubu-catalog-section.is-framed {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 10px;
	padding: 14px 16px;
}
.bubu-catalog-section.is-framed.is-collapsed {
	padding: 10px 14px;
}
.bubu-catalog-head {
	display: flex;
	flex-direction: column;
	gap: 4px;
}
.bubu-catalog-head-row {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
}
.bubu-catalog-head-left {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	min-width: 0;
}
.bubu-catalog-head-right {
	display: inline-flex;
	align-items: center;
	gap: 8px;
	flex-shrink: 0;
}
.bubu-catalog-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.bubu-catalog-sub {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.bubu-catalog-toggle {
	font-weight: 500;
	padding: 0 2px;
}
.bubu-catalog-caret {
	margin-left: 3px;
	font-size: 11px;
}
.bubu-catalog-body {
	margin-top: 12px;
}
@container bubu-main (max-width: 1360px) {
	.bubu-catalog-section {
		margin-bottom: 12px;
	}
	.bubu-catalog-section.is-framed {
		padding: 12px 14px;
	}
	.bubu-catalog-body {
		margin-top: 10px;
	}
}
</style>
