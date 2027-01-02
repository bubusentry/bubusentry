<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { dropRuleApi, type DropRuleItem, type MatcherItem } from '/@/api/bubusentry/alert';
import MatcherEditor from '/@/components/bubusentry/MatcherEditor.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
	canConfigure: boolean;
}>();

const emit = defineEmits<{
	(e: 'total-change', total: number): void;
}>();

const { t } = useI18n();

const loading = ref(false);
const dropRules = ref<DropRuleItem[]>([]);
const dropTotal = ref(0);
const dropPage = ref(1);
const dropPageSize = ref(20);
const dropSearch = ref('');

const dropDialogVisible = ref(false);
const editingDropId = ref<number | null>(null);
const saving = ref(false);
const prefillSource = ref('');
const dropForm = reactive({
	name: '',
	description: '',
	priority: 100,
	is_active: true,
	matchers: [{ key: 'env', op: '=', value: 'test' }] as MatcherItem[],
});

let fetchGen = 0;
let dialogSessionSeq = 0;

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === props.getWorkspaceId() && reqScopeGen === props.getWorkspaceScopeGen();
}

function invalidateDialogSession() {
	dialogSessionSeq += 1;
	saving.value = false;
	prefillSource.value = '';
}

watch(
	dropDialogVisible,
	(val) => {
		if (!val) invalidateDialogSession();
	},
	{ flush: 'sync' }
);

function resetWorkspaceState() {
	fetchGen += 1;
	dropDialogVisible.value = false;
	invalidateDialogSession();
	loading.value = false;
	dropRules.value = [];
	dropTotal.value = 0;
	dropPage.value = 1;
	editingDropId.value = null;
	emit('total-change', 0);
}

function closeDialogs() {
	dropDialogVisible.value = false;
}

async function fetchDrops(resetPage = false) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	if (resetPage) dropPage.value = 1;
	fetchGen += 1;
	const myFetch = fetchGen;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: dropPage.value, page_size: dropPageSize.value };
		if (dropSearch.value.trim()) params.search = dropSearch.value.trim();
		const dropRes = await dropRuleApi.list(params);
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== fetchGen) return;
		dropRules.value = dropRes.results || [];
		dropTotal.value = dropRes.count || 0;
		emit('total-change', dropTotal.value);
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === fetchGen) {
			loading.value = false;
		}
	}
}

function openCreateDrop(prefill?: { name?: string; matchers?: MatcherItem[]; sourceLabel?: string }) {
	if (!props.canConfigure) return;
	invalidateDialogSession();
	editingDropId.value = null;
	dropForm.name = prefill?.name ? String(prefill.name).trim() : '';
	dropForm.description = '';
	dropForm.priority = 100;
	dropForm.is_active = true;
	dropForm.matchers =
		prefill?.matchers && prefill.matchers.length > 0
			? prefill.matchers.map((m) => ({
					key: m.key,
					op: m.op,
					value: Array.isArray(m.value) ? m.value.join(',') : m.value,
				}))
			: [{ key: 'env', op: '=', value: 'test' }];
	prefillSource.value = prefill?.sourceLabel || '';
	dropDialogVisible.value = true;
}

function openEditDrop(row: DropRuleItem) {
	if (!props.canConfigure) return;
	invalidateDialogSession();
	editingDropId.value = row.id;
	dropForm.name = row.name;
	dropForm.description = row.description || '';
	dropForm.priority = row.priority;
	dropForm.is_active = row.is_active;
	dropForm.matchers = (row.matchers || []).map((m) => ({
		key: m.key,
		op: m.op,
		value: Array.isArray(m.value) ? m.value.join(',') : m.value,
	}));
	dropDialogVisible.value = true;
}

async function submitDropRule() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	if (!dropForm.name.trim()) {
		ElMessage.warning(t('message.bubu.inhibits.dropNameRequired'));
		return;
	}
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = dialogSessionSeq;
	const targetEditId = editingDropId.value;
	const payload = {
		name: dropForm.name.trim(),
		description: dropForm.description.trim(),
		priority: dropForm.priority,
		is_active: dropForm.is_active,
		matchers: dropForm.matchers,
	};
	saving.value = true;
	try {
		if (targetEditId) {
			await dropRuleApi.update(targetEditId, payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
				ElMessage.success(t('message.bubu.inhibits.dropUpdated'));
			}
		} else {
			await dropRuleApi.create(payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
				ElMessage.success(t('message.bubu.inhibits.dropCreated'));
			}
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			if (mySession === dialogSessionSeq) {
				dropDialogVisible.value = false;
			}
			await fetchDrops();
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
			saving.value = false;
		}
	}
}

async function toggleDropActive(row: DropRuleItem) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const nextActive = row.is_active;
	try {
		await dropRuleApi.update(row.id, { is_active: nextActive });
		if (isScopeValid(reqWsId, reqScopeGen)) {
			ElMessage.success(
				nextActive ? t('message.bubu.inhibits.dropEnabled') : t('message.bubu.inhibits.dropDisabled')
			);
		}
	} catch {
		if (isScopeValid(reqWsId, reqScopeGen)) {
			row.is_active = !nextActive;
		}
	}
}

async function deleteDropRule(row: DropRuleItem) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	await ElMessageBox.confirm(
		t('message.bubu.inhibits.deleteDropConfirm', { name: row.name }),
		t('message.bubu.inhibits.deleteDropTitle'),
		{ type: 'warning' }
	);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await dropRuleApi.remove(row.id);
	if (isScopeValid(reqWsId, reqScopeGen)) {
		ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
		await fetchDrops();
	}
}

defineExpose({ fetchDrops, openCreateDrop, resetWorkspaceState, closeDialogs });
</script>

<template>
	<el-card shadow="never" class="surface-card" v-loading="loading">
		<div style="display: flex; justify-content: flex-end; margin-bottom: 10px">
			<TableSearchInput
				v-model="dropSearch"
				:placeholder="t('message.bubu.inhibits.searchDropPlaceholder')"
				@search="fetchDrops(true)"
			/>
		</div>
		<el-table
			:data="dropRules"
			stripe
			:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
			@row-dblclick="(row: DropRuleItem) => canConfigure && openEditDrop(row)"
		>
			<el-table-column prop="priority" :label="t('message.bubu.inhibits.colPriority')" width="80" align="center" />
			<el-table-column :label="t('message.bubu.inhibits.colDropName')" min-width="200">
				<template #default="{ row }">
					<div class="cell-name">{{ row.name }}</div>
					<div class="cell-sub" v-if="row.description">{{ row.description }}</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.inhibits.colDropMatchers')" min-width="280">
				<template #default="{ row }">
					<div class="chip-wrap">
						<el-tag v-for="(m, i) in row.matchers" :key="i" size="small" type="info" effect="plain">
							{{ m.key }} {{ m.op }} {{ Array.isArray(m.value) ? m.value.join(',') : m.value }}
						</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.inhibits.colDroppedCount')" width="120" align="center">
				<template #default="{ row }">
					<el-tag size="small" :type="row.dropped_count > 0 ? 'warning' : 'info'" effect="plain">
						{{ t('message.bubu.inhibits.droppedCountText', { count: row.dropped_count }) }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column prop="last_dropped_at" :label="t('message.bubu.inhibits.colLastDroppedAt')" width="170">
				<template #default="{ row }">
					<span class="cell-sub">{{ row.last_dropped_at || '-' }}</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.inhibits.colEnabled')" width="76" align="center">
				<template #default="{ row }">
					<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleDropActive(row)" />
				</template>
			</el-table-column>
			<el-table-column v-if="canConfigure" :label="t('message.bubu.inhibits.colActions')" width="130" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openEditDrop(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
					<el-button link type="danger" @click.stop="deleteDropRule(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
				</template>
			</el-table-column>
		</el-table>
		<PaginationBar
			v-model:page="dropPage"
			v-model:page-size="dropPageSize"
			:total="dropTotal"
			@change="fetchDrops()"
		/>
	</el-card>

	<!-- DropRule Dialog -->
	<el-dialog
		v-model="dropDialogVisible"
		:title="editingDropId ? t('message.bubu.inhibits.editDropTitle') : t('message.bubu.inhibits.createDropTitle')"
		width="680px"
	>
		<el-alert
			v-if="prefillSource && !editingDropId"
			type="warning"
			:closable="false"
			show-icon
			style="margin-bottom: 10px"
			:title="t('message.bubu.workbench.rulePrefill.bannerTitle', { source: prefillSource, count: dropForm.matchers.length })"
			:description="t('message.bubu.workbench.rulePrefill.bannerDesc')"
		/>
		<el-alert
			type="info"
			:closable="false"
			show-icon
			style="margin-bottom: 14px"
			:title="t('message.bubu.inhibits.dropAlertNotice')"
		/>
		<el-form label-position="top">
			<el-row :gutter="12">
				<el-col :span="14">
					<el-form-item :label="t('message.bubu.inhibits.fieldRuleName')" required>
						<el-input v-model="dropForm.name" :placeholder="t('message.bubu.inhibits.dropNamePlaceholder')" />
					</el-form-item>
				</el-col>
				<el-col :span="6">
					<el-form-item :label="t('message.bubu.inhibits.fieldPriority')">
						<el-input-number v-model="dropForm.priority" :min="1" :max="9999" style="width: 100%" />
						<div class="field-help">{{ t('message.bubu.inhibits.priorityHelp') }}</div>
					</el-form-item>
				</el-col>
				<el-col :span="4">
					<el-form-item :label="t('message.bubu.inhibits.fieldEnabled')">
						<el-switch v-model="dropForm.is_active" />
					</el-form-item>
				</el-col>
			</el-row>

			<el-form-item :label="t('message.bubu.inhibits.fieldDropMatchers')" required>
				<MatcherEditor v-model="dropForm.matchers" :add-label="t('message.bubu.inhibits.addDropMatcherBtn')" />
				<div class="field-help">{{ t('message.bubu.inhibits.dropMatchersHelp') }}</div>
			</el-form-item>

			<el-form-item :label="t('message.bubu.inhibits.fieldDropReason')">
				<el-input
					v-model="dropForm.description"
					type="textarea"
					:rows="2"
					:placeholder="t('message.bubu.inhibits.dropReasonPlaceholder')"
				/>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="dropDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="submitDropRule">
				{{ editingDropId ? t('message.bubu.inhibits.saveChangesBtn') : t('message.bubu.inhibits.createDropBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.surface-card {
	border-radius: 12px;
}
.cell-name {
	font-weight: 600;
	color: var(--ah-ink-strong, #18181b);
}
.cell-sub {
	font-size: 12px;
	color: #71717a;
	margin-top: 2px;
}
.chip-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.field-help {
	width: 100%;
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
