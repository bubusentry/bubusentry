<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { MatcherItem } from '/@/api/bubusentry/alert';

const { t } = useI18n();

const props = withDefaults(
	defineProps<{
		modelValue: MatcherItem[];
		addLabel?: string;
		minRows?: number;
		keyPlaceholder?: string;
		valuePlaceholder?: string;
	}>(),
	{
		addLabel: '',
		minRows: 1,
		keyPlaceholder: '',
		valuePlaceholder: '',
	}
);

const emit = defineEmits<{
	(e: 'update:modelValue', value: MatcherItem[]): void;
}>();

const resolvedAddLabel = computed(() => props.addLabel || `+ ${t('message.bubu.matcher.addCondition')}`);
const resolvedKeyPlaceholder = computed(() => props.keyPlaceholder || t('message.bubu.matcher.fieldPlaceholder'));
const resolvedValuePlaceholder = computed(() => props.valuePlaceholder || t('message.bubu.matcher.valuePlaceholder'));

const commonKeys = [
	'severity',
	'service',
	'env',
	'host',
	'ip',
	'cluster',
	'alertname',
	'title',
	'integration_id',
	'integration_name',
	'adapter_type',
	'source',
	'region',
];
const operatorOptions = computed(() => [
	{ label: t('message.bubu.matcher.opEq'), value: '=' },
	{ label: t('message.bubu.matcher.opNeq'), value: '!=' },
	{ label: t('message.bubu.matcher.opRegex'), value: '=~' },
	{ label: t('message.bubu.matcher.opNotRegex'), value: '!~' },
	{ label: t('message.bubu.matcher.opIn'), value: 'in' },
	{ label: t('message.bubu.matcher.opContains'), value: 'contains' },
]);

function updateItem(idx: number, patch: Partial<MatcherItem>) {
	const next = props.modelValue.map((item, i) => (i === idx ? { ...item, ...patch } : item));
	emit('update:modelValue', next);
}

function addRow() {
	emit('update:modelValue', [...props.modelValue, { key: 'env', op: '=', value: '' }]);
}

function removeRow(idx: number) {
	if (props.modelValue.length <= props.minRows) return;
	emit(
		'update:modelValue',
		props.modelValue.filter((_, i) => i !== idx)
	);
}
</script>

<template>
	<div class="ah-matcher-editor">
		<div v-for="(m, idx) in modelValue" :key="idx" class="matcher-row">
			<el-select
				:model-value="m.key"
				filterable
				allow-create
				default-first-option
				:placeholder="resolvedKeyPlaceholder"
				style="width: 170px"
				@update:model-value="(val: string) => updateItem(idx, { key: val })"
			>
				<el-option v-for="k in commonKeys" :key="k" :label="k" :value="k" />
			</el-select>
			<el-select
				:model-value="m.op"
				style="width: 132px"
				@update:model-value="(val: any) => updateItem(idx, { op: val })"
			>
				<el-option v-for="op in operatorOptions" :key="op.value" :label="op.label" :value="op.value" />
			</el-select>
			<el-input
				:model-value="Array.isArray(m.value) ? m.value.join(',') : m.value"
				:placeholder="resolvedValuePlaceholder"
				style="flex: 1"
				@update:model-value="(val: string) => updateItem(idx, { value: val })"
			/>
			<el-button
				link
				type="danger"
				:disabled="modelValue.length <= minRows"
				@click="removeRow(idx)"
			>
				{{ t('message.bubu.matcher.remove') }}
			</el-button>
		</div>
		<el-button size="small" @click="addRow">{{ resolvedAddLabel }}</el-button>
	</div>
</template>

<style scoped lang="scss">
.ah-matcher-editor {
	width: 100%;
}
.matcher-row {
	display: flex;
	align-items: center;
	gap: 8px;
	margin-bottom: 8px;
	width: 100%;
}
</style>
