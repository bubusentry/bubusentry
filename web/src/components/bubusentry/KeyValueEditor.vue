<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';

interface KvRow {
	key: string;
	value: string;
}

const { t } = useI18n();

const props = withDefaults(
	defineProps<{
		modelValue: Record<string, any>;
		keyPlaceholder?: string;
		valuePlaceholder?: string;
		addLabel?: string;
	}>(),
	{
		keyPlaceholder: '',
		valuePlaceholder: '',
		addLabel: '',
	}
);

const resolvedKeyPlaceholder = computed(() => props.keyPlaceholder || t('message.bubu.components.kv.defaultKeyPlaceholder'));
const resolvedValuePlaceholder = computed(() => props.valuePlaceholder || t('message.bubu.components.kv.defaultValuePlaceholder'));
const resolvedAddLabel = computed(() => props.addLabel || t('message.bubu.components.kv.defaultAddLabel'));

const emit = defineEmits<{
	(e: 'update:modelValue', value: Record<string, string>): void;
}>();

const mode = ref<'visual' | 'json'>('visual');
const rows = ref<KvRow[]>([]);
const jsonText = ref('{}');
const jsonError = ref('');

function syncFromObject(obj: Record<string, any> | undefined) {
	const entries = Object.entries(obj || {});
	rows.value = entries.length > 0 ? entries.map(([k, v]) => ({ key: k, value: String(v ?? '') })) : [{ key: '', value: '' }];
	jsonText.value = JSON.stringify(obj || {}, null, 2);
	jsonError.value = '';
}

watch(
	() => props.modelValue,
	(val) => {
		const currentObj = rowsToObject(rows.value);
		if (JSON.stringify(currentObj) !== JSON.stringify(val || {})) {
			syncFromObject(val);
		}
	},
	{ immediate: true, deep: true }
);

const duplicateKeys = computed(() => {
	const seen = new Set<string>();
	const dups = new Set<string>();
	for (const r of rows.value) {
		const k = r.key.trim();
		if (!k) continue;
		if (seen.has(k)) dups.add(k);
		else seen.add(k);
	}
	return Array.from(dups);
});

function rowsToObject(list: KvRow[]): Record<string, string> {
	const out: Record<string, string> = {};
	for (const r of list) {
		const k = r.key.trim();
		if (k) out[k] = r.value;
	}
	return out;
}

function emitRows() {
	const obj = rowsToObject(rows.value);
	jsonText.value = JSON.stringify(obj, null, 2);
	jsonError.value = '';
	emit('update:modelValue', obj);
}

function addRow() {
	rows.value.push({ key: '', value: '' });
}

function removeRow(idx: number) {
	rows.value.splice(idx, 1);
	if (rows.value.length === 0) rows.value.push({ key: '', value: '' });
	emitRows();
}

function handleJsonInput(text: string) {
	jsonText.value = text;
	try {
		const parsed = JSON.parse(text || '{}');
		if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
			jsonError.value = t('message.bubu.components.kv.mustBeJsonObject');
			return;
		}
		jsonError.value = '';
		const clean: Record<string, string> = {};
		for (const [k, v] of Object.entries(parsed)) {
			if (k.trim()) clean[k.trim()] = String(v ?? '');
		}
		rows.value =
			Object.keys(clean).length > 0
				? Object.entries(clean).map(([k, v]) => ({ key: k, value: v }))
				: [{ key: '', value: '' }];
		emit('update:modelValue', clean);
	} catch (err: any) {
		jsonError.value = t('message.bubu.components.kv.invalidJson', { error: err.message });
	}
}
</script>

<template>
	<div class="ah-kv-editor">
		<div class="kv-toolbar">
			<span class="kv-hint">{{ t('message.bubu.components.kv.toolbarHint') }}</span>
			<el-radio-group v-model="mode" size="small">
				<el-radio-button value="visual">{{ t('message.bubu.components.kv.modeVisual') }}</el-radio-button>
				<el-radio-button value="json">{{ t('message.bubu.components.kv.modeJson') }}</el-radio-button>
			</el-radio-group>
		</div>

		<template v-if="mode === 'visual'">
			<div v-for="(row, idx) in rows" :key="idx" class="kv-row">
				<el-input v-model="row.key" :placeholder="resolvedKeyPlaceholder" style="width: 42%" @input="emitRows" />
				<span class="kv-colon">:</span>
				<el-input v-model="row.value" :placeholder="resolvedValuePlaceholder" style="flex: 1" @input="emitRows" />
				<el-button link type="danger" @click="removeRow(idx)">{{ t('message.bubu.domain.actions.remove') }}</el-button>
			</div>
			<div v-if="duplicateKeys.length > 0" class="kv-err">
				{{ t('message.bubu.components.kv.duplicateWarning', { keys: duplicateKeys.join(', ') }) }}
			</div>
			<el-button size="small" @click="addRow">{{ resolvedAddLabel }}</el-button>
		</template>

		<template v-else>
			<el-input
				:model-value="jsonText"
				type="textarea"
				:rows="4"
				class="mono-input"
				@update:model-value="handleJsonInput"
			/>
			<div v-if="jsonError" class="kv-err">{{ jsonError }}</div>
		</template>
	</div>
</template>

<style scoped lang="scss">
.ah-kv-editor {
	width: 100%;
	border: 1px solid var(--ah-border, #eceef2);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #fafafa);
}
.kv-toolbar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin-bottom: 8px;
}
.kv-hint {
	font-size: 11.5px;
	color: var(--ah-ink-muted, #71717a);
}
.kv-row {
	display: flex;
	align-items: center;
	gap: 6px;
	margin-bottom: 6px;
}
.kv-colon {
	color: var(--ah-ink-muted, #71717a);
	font-weight: 600;
}
.kv-err {
	margin-top: 4px;
	font-size: 11.5px;
	color: var(--ah-danger, #dc2626);
}
.mono-input :deep(textarea) {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
</style>
