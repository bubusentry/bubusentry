<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';

const { t } = useI18n();

const props = withDefaults(
	defineProps<{
		title: string;
		description: string;
		pluginKey?: string;
		accentColor?: string;
		badgeText?: string;
		clickable?: boolean;
		active?: boolean;
		actionText?: string;
		showAction?: boolean;
	}>(),
	{
		pluginKey: '',
		accentColor: '#2563EB',
		badgeText: '',
		clickable: true,
		active: false,
		actionText: '',
		showAction: true,
	}
);

const resolvedActionText = computed(() => {
	if (props.actionText) return props.actionText;
	return t('message.bubu.components.pluginCard.defaultAction');
});

const emit = defineEmits<{
	(e: 'select'): void;
}>();

function handleSelect() {
	if (!props.clickable) return;
	emit('select');
}
</script>

<template>
	<div
		class="ah-plugin-card"
		:class="{ clickable: props.clickable, 'is-active': props.active }"
		@click="handleSelect"
	>
		<div class="ah-plugin-card-top">
			<div
				class="ah-plugin-icon-box"
				:style="{
					backgroundColor: `${props.accentColor}1a`,
					color: props.accentColor,
				}"
			>
				<slot name="icon">
					<span class="ah-plugin-badge-text">{{ props.badgeText || props.title.slice(0, 2).toUpperCase() }}</span>
				</slot>
			</div>
			<div class="ah-plugin-tags">
				<slot name="tags" />
			</div>
		</div>

		<div class="ah-plugin-name" :title="props.title">{{ props.title }}</div>
		<div class="ah-plugin-desc" :title="props.description">{{ props.description }}</div>

		<div v-if="$slots.extra" class="ah-plugin-extra">
			<slot name="extra" />
		</div>

		<div class="ah-plugin-foot">
			<span class="ah-plugin-key mono">{{ props.pluginKey }}</span>
			<div class="ah-plugin-foot-actions" @click.stop>
				<slot name="footer-actions">
					<el-button
						v-if="props.clickable && props.showAction"
						link
						type="primary"
						size="small"
						@click.stop="handleSelect"
					>
						{{ resolvedActionText }}
					</el-button>
				</slot>
			</div>
		</div>
	</div>
</template>

<style scoped>
.ah-plugin-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 10px;
	padding: 14px;
	background: var(--ah-surface-subtle, #fafbfc);
	display: flex;
	flex-direction: column;
	gap: 8px;
	transition: all 0.16s ease;
}
.ah-plugin-card.clickable {
	cursor: pointer;
}
.ah-plugin-card.clickable:hover,
.ah-plugin-card.is-active {
	background: var(--ah-surface, #ffffff);
	border-color: var(--el-color-primary, #18181b);
	box-shadow: 0 6px 18px rgba(15, 23, 42, 0.1);
	transform: translateY(-1px);
}
.ah-plugin-card-top {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
}
.ah-plugin-icon-box {
	width: 40px;
	height: 40px;
	border-radius: 10px;
	display: inline-flex;
	align-items: center;
	justify-content: center;
	flex-shrink: 0;
}
.ah-plugin-badge-text {
	font-size: 13px;
	font-weight: 700;
	letter-spacing: 0.02em;
}
.ah-plugin-tags {
	display: flex;
	align-items: center;
	gap: 4px;
	flex-wrap: wrap;
	justify-content: flex-end;
}
.ah-plugin-name {
	font-size: 14.5px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	line-height: 1.35;
}
.ah-plugin-desc {
	font-size: 12.5px;
	color: var(--ah-ink-muted, #6b7280);
	line-height: 1.5;
	max-height: calc(2 * 1.5em);
	display: -webkit-box;
	-webkit-line-clamp: 2;
	-webkit-box-orient: vertical;
	overflow: hidden;
	word-break: break-word;
}
.ah-plugin-extra {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.ah-plugin-foot {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	padding-top: 8px;
	border-top: 1px dashed var(--ah-border, #e5e7eb);
	margin-top: auto;
}
.ah-plugin-foot-actions {
	display: inline-flex;
	align-items: center;
	gap: 8px;
	flex-shrink: 0;
}
.ah-plugin-key {
	font-size: 11.5px;
	color: var(--ah-ink-muted, #9ca3af);
	overflow: hidden;
	text-overflow: ellipsis;
	white-space: nowrap;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

@container bubu-main (max-width: 1360px) {
	.ah-plugin-card {
		padding: 11px 12px;
		gap: 6px;
	}
	.ah-plugin-icon-box {
		width: 34px;
		height: 34px;
		border-radius: 8px;
	}
	.ah-plugin-name {
		font-size: 13.5px;
	}
	.ah-plugin-desc {
		font-size: 12px;
		line-height: 1.42;
		max-height: calc(2 * 1.42em);
	}
	.ah-plugin-foot {
		padding-top: 6px;
	}
}

@supports not (container-type: inline-size) {
	@media (max-width: 1580px) {
		.ah-plugin-card {
			padding: 11px 12px;
			gap: 6px;
		}
		.ah-plugin-icon-box {
			width: 34px;
			height: 34px;
			border-radius: 8px;
		}
		.ah-plugin-name {
			font-size: 13.5px;
		}
		.ah-plugin-desc {
			font-size: 12px;
			line-height: 1.42;
			max-height: calc(2 * 1.42em);
		}
	}
}
</style>
