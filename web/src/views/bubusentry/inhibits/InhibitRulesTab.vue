<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { inhibitApi, type InhibitRuleItem, type MatcherItem } from '/@/api/bubusentry/alert';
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

const commonEqualLabels = ['host', 'cluster', 'env', 'service', 'idc', 'namespace'];

const loading = ref(false);
const rules = ref<InhibitRuleItem[]>([]);
const inhibitTotal = ref(0);
const inhibitPage = ref(1);
const inhibitPageSize = ref(20);
const inhibitSearch = ref('');

const dialogVisible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);
const prefillSource = ref('');
const form = reactive({
	name: '',
	description: '',
	priority: 100,
	is_active: true,
	source_matchers: [{ key: 'severity', op: '=', value: 'P0' }] as MatcherItem[],
	target_matchers: [{ key: 'severity', op: 'in', value: 'P1,P2,P3' }] as MatcherItem[],
	equal_labels: ['host'] as string[],
	source_max_age_minutes: 0,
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
	dialogVisible,
	(val) => {
		if (!val) invalidateDialogSession();
	},
	{ flush: 'sync' }
);

function resetWorkspaceState() {
	fetchGen += 1;
	dialogVisible.value = false;
	invalidateDialogSession();
	loading.value = false;
	rules.value = [];
	inhibitTotal.value = 0;
	inhibitPage.value = 1;
	editingId.value = null;
	emit('total-change', 0);
}

function closeDialogs() {
	dialogVisible.value = false;
}

async function fetchInhibits(resetPage = false) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	if (resetPage) inhibitPage.value = 1;
	fetchGen += 1;
	const myFetch = fetchGen;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: inhibitPage.value, page_size: inhibitPageSize.value };
		if (inhibitSearch.value.trim()) params.search = inhibitSearch.value.trim();
		const inhRes = await inhibitApi.list(params);
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== fetchGen) return;
		rules.value = inhRes.results || [];
		inhibitTotal.value = inhRes.count || 0;
		emit('total-change', inhibitTotal.value);
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === fetchGen) {
			loading.value = false;
		}
	}
}

function openCreate(prefill?: { name?: string; matchers?: MatcherItem[]; sourceLabel?: string }) {
	if (!props.canConfigure) return;
	invalidateDialogSession();
	editingId.value = null;
	form.name = prefill?.name ? String(prefill.name).trim() : '';
	form.description = '';
	form.priority = 100;
	form.is_active = true;
	form.source_matchers = [{ key: 'severity', op: '=', value: 'P0' }];
	form.target_matchers =
		prefill?.matchers && prefill.matchers.length > 0
			? prefill.matchers.map((m) => ({
					key: m.key,
					op: m.op,
					value: Array.isArray(m.value) ? m.value.join(',') : m.value,
				}))
			: [{ key: 'severity', op: 'in', value: 'P1,P2,P3' }];
	form.equal_labels = ['host'];
	form.source_max_age_minutes = 0;
	prefillSource.value = prefill?.sourceLabel || '';
	dialogVisible.value = true;
}

function openEdit(row: InhibitRuleItem) {
	if (!props.canConfigure) return;
	invalidateDialogSession();
	editingId.value = row.id;
	form.name = row.name;
	form.description = row.description || '';
	form.priority = row.priority;
	form.is_active = row.is_active;
	form.source_matchers = (row.source_matchers || []).map((m) => ({
		key: m.key,
		op: m.op,
		value: Array.isArray(m.value) ? m.value.join(',') : m.value,
	}));
	form.target_matchers = (row.target_matchers || []).map((m) => ({
		key: m.key,
		op: m.op,
		value: Array.isArray(m.value) ? m.value.join(',') : m.value,
	}));
	form.equal_labels = [...(row.equal_labels || [])];
	form.source_max_age_minutes = Number(row.source_max_age_minutes || 0);
	dialogVisible.value = true;
}

async function submitRule() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	if (!form.name.trim()) {
		ElMessage.warning(t('message.bubu.inhibits.inhibitNameRequired'));
		return;
	}
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = dialogSessionSeq;
	const targetEditId = editingId.value;
	const payload = {
		name: form.name.trim(),
		description: form.description.trim(),
		priority: form.priority,
		is_active: form.is_active,
		source_matchers: form.source_matchers,
		target_matchers: form.target_matchers,
		equal_labels: form.equal_labels,
		source_max_age_minutes: Number(form.source_max_age_minutes || 0),
	};
	saving.value = true;
	try {
		if (targetEditId) {
			await inhibitApi.update(targetEditId, payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
				ElMessage.success(t('message.bubu.inhibits.inhibitUpdated'));
			}
		} else {
			await inhibitApi.create(payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
				ElMessage.success(t('message.bubu.inhibits.inhibitCreated'));
			}
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			if (mySession === dialogSessionSeq) {
				dialogVisible.value = false;
			}
			await fetchInhibits();
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
			saving.value = false;
		}
	}
}

async function toggleActive(row: InhibitRuleItem) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const nextActive = row.is_active;
	try {
		await inhibitApi.update(row.id, { is_active: nextActive });
		if (isScopeValid(reqWsId, reqScopeGen)) {
			ElMessage.success(
				nextActive ? t('message.bubu.inhibits.inhibitEnabled') : t('message.bubu.inhibits.inhibitDisabled')
			);
		}
	} catch {
		if (isScopeValid(reqWsId, reqScopeGen)) {
			row.is_active = !nextActive;
		}
	}
}

async function deleteRule(row: InhibitRuleItem) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	await ElMessageBox.confirm(
		t('message.bubu.inhibits.deleteInhibitConfirm', { name: row.name }),
		t('message.bubu.inhibits.deleteInhibitTitle'),
		{ type: 'warning' }
	);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await inhibitApi.remove(row.id);
	if (isScopeValid(reqWsId, reqScopeGen)) {
		ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
		await fetchInhibits();
	}
}

defineExpose({ fetchInhibits, openCreate, resetWorkspaceState, closeDialogs });
</script>

<template>
	<el-card shadow="never" class="surface-card" v-loading="loading">
		<div style="display: flex; justify-content: flex-end; margin-bottom: 10px">
			<TableSearchInput
				v-model="inhibitSearch"
				:placeholder="t('message.bubu.inhibits.searchInhibitPlaceholder')"
				@search="fetchInhibits(true)"
			/>
		</div>
		<el-table
			:data="rules"
			stripe
			:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
			@row-dblclick="(row: InhibitRuleItem) => canConfigure && openEdit(row)"
		>
			<el-table-column prop="priority" :label="t('message.bubu.inhibits.colPriority')" width="80" align="center" />
			<el-table-column :label="t('message.bubu.inhibits.colRuleName')" min-width="180">
				<template #default="{ row }">
					<div class="cell-name">{{ row.name }}</div>
					<div class="cell-sub" v-if="row.description">{{ row.description }}</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.inhibits.colSourceMatchers')" min-width="220">
				<template #default="{ row }">
					<div class="chip-wrap">
						<el-tag v-for="(m, i) in row.source_matchers" :key="i" size="small" type="danger" effect="plain">
							{{ m.key }} {{ m.op }} {{ Array.isArray(m.value) ? m.value.join(',') : m.value }}
						</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.inhibits.colTargetMatchers')" min-width="220">
				<template #default="{ row }">
					<div class="chip-wrap">
						<el-tag v-for="(m, i) in row.target_matchers" :key="i" size="small" type="warning" effect="plain">
							{{ m.key }} {{ m.op }} {{ Array.isArray(m.value) ? m.value.join(',') : m.value }}
						</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.inhibits.colEqualLabels')" width="140">
				<template #default="{ row }">
					<div class="chip-wrap">
						<el-tag v-for="k in row.equal_labels" :key="k" size="small" effect="light">{{ k }}</el-tag>
					</div>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.inhibits.colSourceMaxAge')" width="125" align="center">
				<template #default="{ row }">
					<el-tag v-if="row.source_max_age_minutes > 0" size="small" type="warning" effect="plain">
						{{ t('message.bubu.inhibits.minutesText', { minutes: row.source_max_age_minutes }) }}
					</el-tag>
					<span v-else class="cell-sub">{{ t('message.bubu.inhibits.unlimitedText') }}</span>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.inhibits.colEnabled')" width="76" align="center">
				<template #default="{ row }">
					<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleActive(row)" />
				</template>
			</el-table-column>
			<el-table-column v-if="canConfigure" :label="t('message.bubu.inhibits.colActions')" width="130" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openEdit(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
					<el-button link type="danger" @click.stop="deleteRule(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
				</template>
			</el-table-column>
		</el-table>
		<PaginationBar
			v-model:page="inhibitPage"
			v-model:page-size="inhibitPageSize"
			:total="inhibitTotal"
			@change="fetchInhibits()"
		/>
	</el-card>

	<!-- Inhibit Dialog -->
	<el-dialog
		v-model="dialogVisible"
		:title="editingId ? t('message.bubu.inhibits.editInhibitTitle') : t('message.bubu.inhibits.createInhibitTitle')"
		width="680px"
	>
		<el-alert
			v-if="prefillSource && !editingId"
			type="info"
			show-icon
			:closable="false"
			style="margin-bottom: 14px"
			:title="t('message.bubu.workbench.rulePrefill.bannerTitle', { source: prefillSource, count: form.target_matchers.length })"
			:description="t('message.bubu.workbench.rulePrefill.inhibitBannerDesc')"
		/>
		<el-form label-position="top">
			<el-row :gutter="12">
				<el-col :span="14">
					<el-form-item :label="t('message.bubu.inhibits.fieldRuleName')" required>
						<el-input v-model="form.name" :placeholder="t('message.bubu.inhibits.inhibitNamePlaceholder')" />
					</el-form-item>
				</el-col>
				<el-col :span="6">
					<el-form-item :label="t('message.bubu.inhibits.fieldPriority')">
						<el-input-number v-model="form.priority" :min="1" :max="9999" style="width: 100%" />
						<div class="field-help">{{ t('message.bubu.inhibits.priorityHelp') }}</div>
					</el-form-item>
				</el-col>
				<el-col :span="4">
					<el-form-item :label="t('message.bubu.inhibits.fieldEnabled')">
						<el-switch v-model="form.is_active" />
					</el-form-item>
				</el-col>
			</el-row>

			<el-form-item :label="t('message.bubu.inhibits.fieldSourceMatchers')" required>
				<MatcherEditor v-model="form.source_matchers" :add-label="t('message.bubu.inhibits.addSourceMatcherBtn')" />
				<div class="field-help">{{ t('message.bubu.inhibits.sourceMatchersHelp') }}</div>
			</el-form-item>

			<el-form-item :label="t('message.bubu.inhibits.fieldTargetMatchers')" required>
				<MatcherEditor v-model="form.target_matchers" :add-label="t('message.bubu.inhibits.addTargetMatcherBtn')" />
				<div class="field-help">{{ t('message.bubu.inhibits.targetMatchersHelp') }}</div>
			</el-form-item>

			<el-form-item :label="t('message.bubu.inhibits.fieldEqualLabels')">
				<el-select
					v-model="form.equal_labels"
					multiple
					filterable
					allow-create
					default-first-option
					style="width: 100%"
					:placeholder="t('message.bubu.inhibits.equalLabelsPlaceholder')"
				>
					<el-option v-for="k in commonEqualLabels" :key="k" :label="k" :value="k" />
				</el-select>
				<div class="field-help">{{ t('message.bubu.inhibits.equalLabelsHelp') }}</div>
			</el-form-item>

			<el-form-item :label="t('message.bubu.inhibits.fieldSourceMaxAge')">
				<el-input-number v-model="form.source_max_age_minutes" :min="0" :max="43200" :step="10" style="width: 180px" />
				<div class="field-help">{{ t('message.bubu.inhibits.sourceMaxAgeHelp') }}</div>
			</el-form-item>

			<el-form-item :label="t('message.bubu.inhibits.fieldDescription')">
				<el-input
					v-model="form.description"
					type="textarea"
					:rows="2"
					:placeholder="t('message.bubu.inhibits.descriptionPlaceholder')"
				/>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="dialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="submitRule">
				{{ editingId ? t('message.bubu.inhibits.saveChangesBtn') : t('message.bubu.inhibits.createInhibitBtn') }}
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
