<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';

interface ArrayConfigItem {
	title: string;
	key: string;
	value: any;
	clear_value?: boolean;
	[extra: string]: any;
}

const props = withDefaults(
	defineProps<{
		modelValue?: ArrayConfigItem[];
	}>(),
	{
		modelValue: () => [],
	}
);

const emit = defineEmits<{
	(e: 'update:modelValue', value: ArrayConfigItem[]): void;
}>();

const { t } = useI18n();
const rows = ref<ArrayConfigItem[]>([]);

watch(
	() => props.modelValue,
	(val) => {
		if (!Array.isArray(val)) {
			rows.value = [];
			return;
		}
		rows.value = val.map((item) => ({
			title: String(item?.title ?? ''),
			key: String(item?.key ?? ''),
			value: item?.value ?? '',
			...(item?.clear_value !== undefined ? { clear_value: Boolean(item.clear_value) } : {}),
		}));
	},
	{ immediate: true, deep: true }
);

const hasDuplicateKeys = computed(() => {
	const seen = new Set<string>();
	for (const r of rows.value) {
		const k = String(r.key || '').trim();
		if (!k) continue;
		if (seen.has(k)) return true;
		seen.add(k);
	}
	return false;
});

function emitChange() {
	emit(
		'update:modelValue',
		rows.value.map((r) => ({ ...r }))
	);
}

function addRow() {
	rows.value.push({ title: '', key: '', value: '' });
	emitChange();
}

function removeRow(index: number) {
	rows.value.splice(index, 1);
	emitChange();
}
</script>

<template>
	<div class="cfg-array-editor">
		<div v-if="hasDuplicateKeys" class="cfg-array-warn">
			{{ t('message.bubu.systemAdmin.config.jsonInvalidTip') }}
		</div>
		<el-table :data="rows" size="small" border style="width: 100%">
			<el-table-column :label="t('message.bubu.sysConfigDict.config.title')" min-width="120">
				<template #default="{ row }">
					<el-input
						v-model="row.title"
						size="small"
						:placeholder="t('message.bubu.sysConfigDict.config.titlePlaceholder')"
						@input="emitChange"
					/>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.sysConfigDict.config.arrayKey')" min-width="120">
				<template #default="{ row }">
					<el-input
						v-model="row.key"
						size="small"
						:placeholder="t('message.bubu.sysConfigDict.config.arrayKeyPlaceholder')"
						@input="emitChange"
					/>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.sysConfigDict.config.arrayValue')" min-width="160">
				<template #default="{ row }">
					<el-input
						v-model="row.value"
						size="small"
						:placeholder="t('message.bubu.sysConfigDict.config.arrayValuePlaceholder')"
						@input="emitChange"
					/>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.sysConfigDict.common.actions')" width="78" align="center">
				<template #default="{ $index }">
					<el-button link type="danger" size="small" @click="removeRow($index)">
						{{ t('message.bubu.systemAdmin.common.removeRow') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>
		<div class="cfg-array-footer">
			<el-button size="small" plain @click="addRow">
				+ {{ t('message.bubu.systemAdmin.common.addRow') }}
			</el-button>
		</div>
	</div>
</template>

<style scoped lang="scss">
.cfg-array-editor {
	width: 100%;
	display: flex;
	flex-direction: column;
	gap: var(--ah-space-2, 8px);
}

.cfg-array-warn {
	font-size: 12px;
	color: var(--el-color-danger);
}

.cfg-array-footer {
	display: flex;
	justify-content: flex-start;
}
</style>
