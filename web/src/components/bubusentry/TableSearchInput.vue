<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue';
import { useI18n } from 'vue-i18n';

const { t } = useI18n();

const model = defineModel<string>({ default: '' });
const inputRef = ref<{ focus?: () => void } | null>(null);

function focus() {
	inputRef.value?.focus?.();
}

defineExpose({ focus });

const props = withDefaults(
	defineProps<{
		placeholder?: string;
		width?: string;
		debounceMs?: number;
		size?: 'large' | 'default' | 'small';
	}>(),
	{
		placeholder: '',
		width: '250px',
		debounceMs: 280,
		size: 'default',
	}
);

const resolvedPlaceholder = computed(() => {
	if (props.placeholder) return props.placeholder;
	return t('message.bubu.components.tableSearch.defaultPlaceholder');
});

const emit = defineEmits<{
	search: [value: string];
}>();

let timer: ReturnType<typeof setTimeout> | null = null;

function cancelTimer() {
	if (timer !== null) {
		clearTimeout(timer);
		timer = null;
	}
}

function handleInput(val: string) {
	cancelTimer();
	timer = setTimeout(() => {
		emit('search', (val || '').trim());
	}, props.debounceMs);
}

function handleImmediate() {
	cancelTimer();
	emit('search', (model.value || '').trim());
}

onBeforeUnmount(cancelTimer);
</script>

<template>
	<el-input
		ref="inputRef"
		v-model="model"
		:placeholder="resolvedPlaceholder"
		:size="size"
		clearable
		:style="{ width }"
		@input="handleInput"
		@keyup.enter="handleImmediate"
		@clear="handleImmediate"
	>
		<template #prefix>
			<svg
				viewBox="0 0 24 24"
				width="14"
				height="14"
				fill="none"
				stroke="currentColor"
				stroke-width="2"
				stroke-linecap="round"
				stroke-linejoin="round"
				style="color: var(--ah-ink-muted, #94a3b8)"
			>
				<circle cx="11" cy="11" r="8" />
				<path d="m21 21-4.3-4.3" />
			</svg>
		</template>
	</el-input>
</template>
