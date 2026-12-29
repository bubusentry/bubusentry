<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	statusPageApi,
	type ComponentStatus,
	type StatusComponentItem,
} from '/@/api/bubusentry/statuspage';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

const props = defineProps<{
	selectedPageId: number | null;
	components: StatusComponentItem[];
	total: number;
	page: number;
	pageSize: number;
	search: string;
	canHandle: boolean;
	compStatusOptions: Array<{ value: ComponentStatus; label: string; type: any }>;
}>();

const emit = defineEmits<{
	(e: 'update:page', val: number): void;
	(e: 'update:pageSize', val: number): void;
	(e: 'update:search', val: string): void;
	(e: 'fetch', resetPage?: boolean): void;
	(e: 'refresh-details'): void;
}>();

const { t } = useI18n();

const compDialogVisible = ref(false);
const editingCompId = ref<number | null>(null);
const compForm = reactive({
	group_name: '',
	name: '',
	description: '',
	status: 'operational' as ComponentStatus,
	sort_order: 100,
	is_active: true,
});

function openCreateComp() {
	if (!props.selectedPageId || !props.canHandle) return;
	editingCompId.value = null;
	compForm.group_name = '';
	compForm.name = '';
	compForm.description = '';
	compForm.status = 'operational';
	compForm.sort_order = 100;
	compForm.is_active = true;
	compDialogVisible.value = true;
}

function openEditComp(c: StatusComponentItem) {
	if (!props.canHandle) return;
	editingCompId.value = c.id;
	compForm.group_name = c.group_name;
	compForm.name = c.name;
	compForm.description = c.description || '';
	compForm.status = c.status;
	compForm.sort_order = c.sort_order;
	compForm.is_active = c.is_active;
	compDialogVisible.value = true;
}

async function submitComp() {
	if (!props.selectedPageId || !compForm.name.trim()) {
		ElMessage.warning(t('message.bubu.statuspage.compNameRequired'));
		return;
	}
	const payload = { ...compForm, status_page: props.selectedPageId };
	if (editingCompId.value) {
		await statusPageApi.updateComponent(editingCompId.value, payload);
		ElMessage.success(t('message.bubu.statuspage.compUpdated'));
	} else {
		await statusPageApi.createComponent(payload);
		ElMessage.success(t('message.bubu.statuspage.compCreated'));
	}
	compDialogVisible.value = false;
	emit('refresh-details');
}

async function quickChangeCompStatus(c: StatusComponentItem, st: ComponentStatus) {
	await statusPageApi.updateComponent(c.id, { status: st });
	ElMessage.success(t('message.bubu.statuspage.compStatusUpdated', { name: c.name }));
	emit('refresh-details');
}

async function deleteComp(c: StatusComponentItem) {
	await ElMessageBox.confirm(
		t('message.bubu.statuspage.deleteCompConfirm', { name: c.name }),
		t('message.bubu.statuspage.deleteCompTitle'),
		{ type: 'warning' }
	);
	await statusPageApi.removeComponent(c.id);
	ElMessage.success(t('message.bubu.statuspage.deletedSuccess'));
	emit('refresh-details');
}
</script>

<template>
	<div>
		<div class="tab-bar" style="display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap">
			<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
				<el-button v-if="canHandle" type="primary" size="small" @click="openCreateComp">
					{{ t('message.bubu.statuspage.addComponentBtn') }}
				</el-button>
				<TableSearchInput
					:model-value="search"
					size="small"
					:placeholder="t('message.bubu.statuspage.compSearchPlaceholder')"
					width="210px"
					@update:model-value="(v) => emit('update:search', v)"
					@search="emit('fetch', true)"
				/>
			</div>
			<span style="font-size: 12px; color: var(--ah-ink-muted, #64748b)">
				{{ t('message.bubu.statuspage.compUptimeScopeHint') }}
			</span>
		</div>
		<el-table
			:data="components"
			border
			:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
			@row-dblclick="(row: StatusComponentItem) => canHandle && openEditComp(row)"
		>
			<el-table-column prop="group_name" :label="t('message.bubu.statuspage.colGroup')" width="140" />
			<el-table-column prop="name" :label="t('message.bubu.statuspage.colCompName')" min-width="170" />
			<el-table-column prop="description" :label="t('message.bubu.statuspage.colDescription')" min-width="180" show-overflow-tooltip />
			<el-table-column :label="t('message.bubu.statuspage.colCurrentStatusQuick')" width="190">
				<template #default="{ row }">
					<el-select
						:model-value="row.status"
						size="small"
						:disabled="!canHandle"
						@change="(v: ComponentStatus) => quickChangeCompStatus(row, v)"
					>
						<el-option
							v-for="opt in compStatusOptions"
							:key="opt.value"
							:label="opt.label"
							:value="opt.value"
						/>
					</el-select>
				</template>
			</el-table-column>
			<el-table-column v-if="canHandle" :label="t('message.bubu.statuspage.colActions')" width="120" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openEditComp(row)">
						{{ t('message.bubu.domain.actions.edit') }}
					</el-button>
					<el-button link type="danger" @click.stop="deleteComp(row)">
						{{ t('message.bubu.domain.actions.delete') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>
		<PaginationBar
			:page="page"
			:page-size="pageSize"
			:total="total"
			@update:page="(v) => emit('update:page', v)"
			@update:page-size="(v) => emit('update:pageSize', v)"
			@change="emit('fetch', false)"
		/>

		<el-dialog
			v-model="compDialogVisible"
			:title="editingCompId ? t('message.bubu.statuspage.compDialogEditTitle') : t('message.bubu.statuspage.compDialogCreateTitle')"
			width="540px"
		>
			<el-form label-width="115px">
				<el-form-item :label="t('message.bubu.statuspage.fieldCompGroup')">
					<el-input v-model="compForm.group_name" :placeholder="t('message.bubu.statuspage.fieldCompGroupPlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldCompName')" required>
					<el-input v-model="compForm.name" :placeholder="t('message.bubu.statuspage.fieldCompNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.colDescription')">
					<el-input v-model="compForm.description" :placeholder="t('message.bubu.statuspage.fieldCompDescPlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldCompStatus')">
					<el-select v-model="compForm.status" style="width: 100%">
						<el-option v-for="o in compStatusOptions" :key="o.value" :label="o.label" :value="o.value" />
					</el-select>
					<div class="field-help">{{ t('message.bubu.statuspage.fieldCompStatusHelp') }}</div>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="compDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitComp">{{ t('message.bubu.domain.actions.save') }}</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.tab-bar {
	margin-bottom: 10px;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.5;
	color: var(--ah-ink-muted, #64748b);
}
</style>
