<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	statusPageApi,
	type StatusPageItem,
	type StatusSubscriberItem,
} from '/@/api/bubusentry/statuspage';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

const props = defineProps<{
	selectedPageId: number | null;
	selectedPage: StatusPageItem | null;
	subscribers: StatusSubscriberItem[];
	total: number;
	page: number;
	pageSize: number;
	search: string;
	canConfigure: boolean;
}>();

const emit = defineEmits<{
	(e: 'update:page', val: number): void;
	(e: 'update:pageSize', val: number): void;
	(e: 'update:search', val: string): void;
	(e: 'fetch', resetPage?: boolean): void;
	(e: 'refresh-details'): void;
	(e: 'edit-page', page: StatusPageItem): void;
}>();

const { t } = useI18n();

const testingSubId = ref<number | null>(null);
const subDialogVisible = ref(false);
const editingSubId = ref<number | null>(null);
const subForm = reactive({
	channel_type: 'webhook' as 'webhook' | 'email',
	target: '',
	secret: '',
	is_active: true,
});

function subscriberChannelLabel(channelType: string): string {
	return channelType === 'email'
		? t('message.bubu.statuspage.subTypeEmail')
		: t('message.bubu.statuspage.subTypeWebhook');
}

function openCreateSub() {
	if (!props.selectedPageId || !props.canConfigure) return;
	editingSubId.value = null;
	subForm.channel_type = 'webhook';
	subForm.target = '';
	subForm.secret = '';
	subForm.is_active = true;
	subDialogVisible.value = true;
}

function openEditSub(s: StatusSubscriberItem) {
	if (!props.canConfigure) return;
	editingSubId.value = s.id;
	subForm.channel_type = s.channel_type;
	subForm.target = s.target;
	subForm.secret = '';
	subForm.is_active = s.is_active;
	subDialogVisible.value = true;
}

async function submitSub() {
	if (!props.selectedPageId || !subForm.target.trim()) {
		ElMessage.warning(t('message.bubu.statuspage.subTargetRequired'));
		return;
	}
	const payload: Record<string, any> = {
		channel_type: subForm.channel_type,
		target: subForm.target.trim(),
		is_active: subForm.is_active,
	};
	if (subForm.secret.trim()) {
		payload.secret = subForm.secret.trim();
	}
	if (editingSubId.value) {
		await statusPageApi.updateSubscriber(editingSubId.value, payload);
		ElMessage.success(t('message.bubu.statuspage.subUpdated'));
	} else {
		payload.status_page = props.selectedPageId;
		await statusPageApi.createSubscriber(payload);
		ElMessage.success(t('message.bubu.statuspage.subCreated'));
	}
	subDialogVisible.value = false;
	emit('refresh-details');
}

async function toggleSubActive(s: StatusSubscriberItem, active: boolean) {
	if (!props.selectedPageId || !props.canConfigure) return;
	await statusPageApi.updateSubscriber(s.id, { is_active: active });
	ElMessage.success(active ? t('message.bubu.statuspage.subEnabled') : t('message.bubu.statuspage.subDisabled'));
	emit('fetch', false);
}

async function testSub(s: StatusSubscriberItem) {
	if (!props.canConfigure) return;
	testingSubId.value = s.id;
	try {
		const res = await statusPageApi.testSubscriber(s.id);
		if (res.ok) {
			ElMessage.success(res.detail || t('message.bubu.statuspage.subTestSent', { target: s.target }));
		} else {
			ElMessage.error(res.detail || t('message.bubu.statuspage.subTestFailed'));
		}
	} finally {
		testingSubId.value = null;
	}
}

async function deleteSub(s: StatusSubscriberItem) {
	await ElMessageBox.confirm(
		t('message.bubu.statuspage.deleteSubConfirm', { target: s.target }),
		t('message.bubu.statuspage.deleteSubTitle'),
		{ type: 'warning' }
	);
	await statusPageApi.removeSubscriber(s.id);
	ElMessage.success(t('message.bubu.statuspage.removedSuccess'));
	emit('refresh-details');
}
</script>

<template>
	<div>
		<div
			class="tab-bar"
			style="display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap"
		>
			<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
				<el-button v-if="canConfigure" type="primary" size="small" @click="openCreateSub">
					{{ t('message.bubu.statuspage.addSubBtn') }}
				</el-button>
				<TableSearchInput
					:model-value="search"
					size="small"
					:placeholder="t('message.bubu.statuspage.subSearchPlaceholder')"
					width="220px"
					@update:model-value="(v) => emit('update:search', v)"
					@search="emit('fetch', true)"
				/>
			</div>
			<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px">
				<template v-if="selectedPage?.email_channel_name">
					<el-tag size="small" type="success" effect="light">
						{{ t('message.bubu.statuspage.emailChannelBound', { name: selectedPage.email_channel_name }) }}
					</el-tag>
					<el-button
						v-if="canConfigure && selectedPage"
						link
						type="primary"
						size="small"
						@click="emit('edit-page', selectedPage)"
					>
						{{ t('message.bubu.statuspage.changeEmailChannelBtn') }}
					</el-button>
				</template>
				<template v-else>
					<el-tag size="small" type="warning" effect="light">
						{{ t('message.bubu.statuspage.emailChannelMissing') }}
					</el-tag>
					<el-button
						v-if="canConfigure && selectedPage"
						link
						type="primary"
						size="small"
						@click="emit('edit-page', selectedPage)"
					>
						{{ t('message.bubu.statuspage.bindEmailChannelBtn') }}
					</el-button>
				</template>
			</div>
		</div>

		<el-table
			:data="subscribers"
			border
			:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
			@row-dblclick="(row: StatusSubscriberItem) => canConfigure && openEditSub(row)"
		>
			<el-table-column :label="t('message.bubu.statuspage.colSubType')" width="110">
				<template #default="{ row }">
					{{ subscriberChannelLabel(row.channel_type) }}
				</template>
			</el-table-column>
			<el-table-column prop="target" :label="t('message.bubu.statuspage.colSubTarget')" min-width="240" show-overflow-tooltip />
			<el-table-column prop="secret_preview" :label="t('message.bubu.statuspage.colSubSecret')" width="140" />
			<el-table-column :label="t('message.bubu.statuspage.colEnabled')" width="84">
				<template #default="{ row }">
					<div @click.stop>
						<el-switch
							:model-value="row.is_active"
							size="small"
							:disabled="!canConfigure"
							@change="(v: any) => toggleSubActive(row, Boolean(v))"
						/>
					</div>
				</template>
			</el-table-column>
			<el-table-column v-if="canConfigure" :label="t('message.bubu.statuspage.colActions')" width="205" fixed="right">
				<template #default="{ row }">
					<el-button
						link
						type="success"
						:loading="testingSubId === row.id"
						@click.stop="testSub(row)"
					>
						{{ t('message.bubu.statuspage.testPushBtn') }}
					</el-button>
					<el-button link type="primary" @click.stop="openEditSub(row)">
						{{ t('message.bubu.domain.actions.edit') }}
					</el-button>
					<el-button link type="danger" @click.stop="deleteSub(row)">
						{{ t('message.bubu.domain.actions.remove') }}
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
			v-model="subDialogVisible"
			:title="editingSubId ? t('message.bubu.statuspage.subDialogEditTitle') : t('message.bubu.statuspage.subDialogCreateTitle')"
			width="500px"
		>
			<el-form label-width="115px">
				<el-form-item :label="t('message.bubu.statuspage.fieldSubChannel')">
					<el-radio-group v-model="subForm.channel_type">
						<el-radio value="webhook">{{ t('message.bubu.statuspage.subTypeWebhook') }}</el-radio>
						<el-radio value="email">{{ t('message.bubu.statuspage.subTypeEmail') }}</el-radio>
					</el-radio-group>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldSubTarget')" required>
					<el-input
						v-model="subForm.target"
						:placeholder="subForm.channel_type === 'email' ? 'ops@example.com' : 'https://hooks.example.com/status'"
					/>
				</el-form-item>
				<el-form-item v-if="subForm.channel_type === 'webhook'" :label="t('message.bubu.statuspage.fieldSubSecret')">
					<el-input
						v-model="subForm.secret"
						type="password"
						show-password
						:placeholder="
							editingSubId
								? t('message.bubu.statuspage.fieldSecretKeepPlaceholder')
								: t('message.bubu.statuspage.fieldSecretOptionalPlaceholder')
						"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldSubActive')">
					<el-switch v-model="subForm.is_active" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="subDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitSub">
					{{ editingSubId ? t('message.bubu.statuspage.saveChangesBtn') : t('message.bubu.domain.actions.save') }}
				</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.tab-bar {
	margin-bottom: 10px;
}
</style>
