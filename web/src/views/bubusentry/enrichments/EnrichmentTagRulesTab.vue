<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { enrichmentApi, type TagRuleItem } from '/@/api/bubusentry/enrichment';
import type { MatcherItem } from '/@/api/bubusentry/alert';
import KeyValueEditor from '/@/components/bubusentry/KeyValueEditor.vue';
import MatcherEditor from '/@/components/bubusentry/MatcherEditor.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
	canConfigure: boolean;
	sourceLabelKeys: string[];
}>();

const emit = defineEmits<{
	(e: 'label-keys-change', keys: string[]): void;
}>();

const { t } = useI18n();

const tagRules = ref<TagRuleItem[]>([]);
const rulesTotal = ref(0);
const rulesPage = ref(1);
const rulesPageSize = ref(20);
const rulesLoading = ref(false);
const tagRulesSearch = ref('');

const ruleDialogVisible = ref(false);
const editingRuleId = ref<number | null>(null);
const ruleSaving = ref(false);
const ruleForm = reactive({
	name: '',
	description: '',
	priority: 100,
	stop_on_match: false,
	overwrite: true,
	is_active: true,
	matchers: [{ key: 'host', op: '=', value: '' }] as MatcherItem[],
	addLabels: {} as Record<string, string>,
	removeKeysText: '',
});

let fetchGen = 0;
let dialogSessionSeq = 0;

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId !== null && reqWsId === props.getWorkspaceId() && reqScopeGen === props.getWorkspaceScopeGen();
}

function invalidateDialogSession() {
	dialogSessionSeq += 1;
	ruleSaving.value = false;
}

watch(
	ruleDialogVisible,
	(val) => {
		if (!val) {
			invalidateDialogSession();
		}
	},
	{ flush: 'sync' }
);

function emitLabelKeys() {
	const set = new Set<string>();
	for (const r of tagRules.value) {
		for (const k of Object.keys(r.add_labels || {})) {
			if (k.trim()) set.add(k.trim());
		}
	}
	emit('label-keys-change', Array.from(set));
}

const sourceLabelKeySet = computed(() => new Set(props.sourceLabelKeys));
const ruleCrossSourceConflicts = computed(() => {
	return Object.keys(ruleForm.addLabels || {})
		.map((k) => k.trim())
		.filter((k) => k && sourceLabelKeySet.value.has(k));
});

function resetWorkspaceState() {
	fetchGen += 1;
	ruleDialogVisible.value = false;
	invalidateDialogSession();
	rulesLoading.value = false;
	tagRules.value = [];
	rulesTotal.value = 0;
	rulesPage.value = 1;
	editingRuleId.value = null;
	emit('label-keys-change', []);
}

function closeDialogs() {
	ruleDialogVisible.value = false;
}

async function fetchTagRules(resetPage = false) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	if (resetPage) rulesPage.value = 1;
	fetchGen += 1;
	const myFetch = fetchGen;
	rulesLoading.value = true;
	try {
		const params: Record<string, any> = { page: rulesPage.value, page_size: rulesPageSize.value };
		if (tagRulesSearch.value.trim()) params.search = tagRulesSearch.value.trim();
		const res = await enrichmentApi.listTagRules(params);
		if (!isScopeValid(reqWsId, reqScopeGen) || myFetch !== fetchGen) return;
		tagRules.value = res.results || [];
		rulesTotal.value = res.count || 0;
		emitLabelKeys();
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && myFetch === fetchGen) {
			rulesLoading.value = false;
		}
	}
}

function openCreateTagRule(prefill?: { key?: string; value?: string }) {
	if (!props.canConfigure) return;
	invalidateDialogSession();
	editingRuleId.value = null;
	if (prefill?.key) {
		const tagText = `${prefill.key}${prefill.value ? ':' + prefill.value : ''}`;
		ruleForm.name = t('message.bubu.enrichments.rulePrefillName', { tag: tagText });
		ruleForm.matchers = [
			{
				key: prefill.key,
				op: prefill.value ? '=' : '=~',
				value: prefill.value || '.+',
			},
		];
		ruleForm.addLabels = { [prefill.key]: prefill.value || '' };
		ruleForm.removeKeysText = '';
	} else {
		ruleForm.name = '';
		ruleForm.matchers = [{ key: 'host', op: '=', value: '' }];
		ruleForm.addLabels = {};
		ruleForm.removeKeysText = '';
	}
	ruleForm.description = '';
	ruleForm.priority = 100;
	ruleForm.stop_on_match = false;
	ruleForm.overwrite = true;
	ruleForm.is_active = true;
	ruleDialogVisible.value = true;
}

function openEditTagRule(row: TagRuleItem) {
	if (!props.canConfigure) return;
	invalidateDialogSession();
	editingRuleId.value = row.id;
	ruleForm.name = row.name;
	ruleForm.description = row.description || '';
	ruleForm.priority = row.priority;
	ruleForm.stop_on_match = row.stop_on_match;
	ruleForm.overwrite = row.overwrite ?? true;
	ruleForm.is_active = row.is_active;
	ruleForm.matchers =
		row.matchers && row.matchers.length > 0
			? row.matchers.map((m) => ({
					key: m.key,
					op: m.op,
					value: Array.isArray(m.value) ? m.value.join(',') : m.value,
				}))
			: [{ key: 'host', op: '=', value: '' }];
	ruleForm.addLabels = { ...(row.add_labels || {}) };
	ruleForm.removeKeysText = (row.remove_keys || []).join(', ');
	ruleDialogVisible.value = true;
}

async function submitTagRule() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	if (!ruleForm.name.trim()) {
		ElMessage.warning(t('message.bubu.enrichments.ruleNameRequired'));
		return;
	}
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = dialogSessionSeq;
	const targetEditId = editingRuleId.value;
	const removeKeys = ruleForm.removeKeysText
		.split(/[,，\s]+/)
		.map((s) => s.trim())
		.filter(Boolean);
	const payload = {
		name: ruleForm.name.trim(),
		description: ruleForm.description,
		priority: ruleForm.priority,
		stop_on_match: ruleForm.stop_on_match,
		overwrite: ruleForm.overwrite,
		is_active: ruleForm.is_active,
		matchers: ruleForm.matchers,
		add_labels: { ...ruleForm.addLabels },
		remove_keys: removeKeys,
	};
	ruleSaving.value = true;
	try {
		if (targetEditId) {
			await enrichmentApi.updateTagRule(targetEditId, payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
				ElMessage.success(t('message.bubu.enrichments.ruleUpdated'));
			}
		} else {
			await enrichmentApi.createTagRule(payload);
			if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
				ElMessage.success(t('message.bubu.enrichments.ruleCreated'));
			}
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			if (mySession === dialogSessionSeq) {
				ruleDialogVisible.value = false;
			}
			await fetchTagRules();
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === dialogSessionSeq) {
			ruleSaving.value = false;
		}
	}
}

async function toggleRuleActive(row: TagRuleItem) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const nextActive = row.is_active;
	try {
		await enrichmentApi.updateTagRule(row.id, { is_active: nextActive });
		if (isScopeValid(reqWsId, reqScopeGen)) {
			ElMessage.success(
				nextActive ? t('message.bubu.enrichments.ruleEnabled') : t('message.bubu.enrichments.ruleDisabled')
			);
		}
	} catch {
		if (isScopeValid(reqWsId, reqScopeGen)) {
			row.is_active = !nextActive;
		}
	}
}

async function deleteTagRule(row: TagRuleItem) {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !props.canConfigure) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	await ElMessageBox.confirm(
		t('message.bubu.enrichments.deleteRuleConfirm', { name: row.name }),
		t('message.bubu.enrichments.deleteRuleTitle'),
		{ type: 'warning' }
	);
	if (!isScopeValid(reqWsId, reqScopeGen)) return;
	await enrichmentApi.removeTagRule(row.id);
	if (isScopeValid(reqWsId, reqScopeGen)) {
		ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
		await fetchTagRules();
	}
}

defineExpose({ fetchTagRules, openCreateTagRule, resetWorkspaceState, closeDialogs });
</script>

<template>
	<div class="tab-actions" style="gap: 10px; align-items: center; flex-wrap: wrap">
		<TableSearchInput
			v-model="tagRulesSearch"
			:placeholder="t('message.bubu.enrichments.searchTagRulesPlaceholder')"
			@search="fetchTagRules(true)"
		/>
		<el-button v-if="canConfigure" type="primary" size="small" @click="openCreateTagRule()">
			{{ t('message.bubu.enrichments.newTagRuleBtn') }}
		</el-button>
	</div>

	<el-table
		:data="tagRules"
		v-loading="rulesLoading"
		border
		:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
		@row-dblclick="(row: TagRuleItem) => canConfigure && openEditTagRule(row)"
	>
		<el-table-column prop="priority" :label="t('message.bubu.enrichments.colPriority')" width="80" align="center" />
		<el-table-column prop="name" :label="t('message.bubu.enrichments.colRuleName')" min-width="160" />
		<el-table-column :label="t('message.bubu.enrichments.colMatchers')" min-width="240">
			<template #default="{ row }">
				<div class="chip-wrap">
					<el-tag v-for="(m, idx) in row.matchers" :key="idx" size="small" effect="plain">
						{{ m.key }} {{ m.op }} {{ Array.isArray(m.value) ? m.value.join(',') : m.value }}
					</el-tag>
				</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.enrichments.colAddMapLabels')" min-width="220">
			<template #default="{ row }">
				<div class="chip-wrap">
					<el-tag v-for="(v, k) in row.add_labels" :key="k" size="small" type="success">
						+ {{ k }}={{ v }}
					</el-tag>
					<el-tag v-for="rk in row.remove_keys || []" :key="`rm-${rk}`" size="small" type="danger" effect="plain">
						- {{ rk }}
					</el-tag>
				</div>
			</template>
		</el-table-column>
		<el-table-column :label="t('message.bubu.enrichments.colEnabled')" width="76" align="center">
			<template #default="{ row }">
				<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleRuleActive(row)" />
			</template>
		</el-table-column>
		<el-table-column v-if="canConfigure" :label="t('message.bubu.enrichments.colActions')" width="130" fixed="right">
			<template #default="{ row }">
				<el-button link type="primary" @click.stop="openEditTagRule(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
				<el-button link type="danger" @click.stop="deleteTagRule(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
			</template>
		</el-table-column>
	</el-table>

	<PaginationBar
		v-model:page="rulesPage"
		v-model:page-size="rulesPageSize"
		:total="rulesTotal"
		@change="fetchTagRules()"
	/>

	<!-- Create / Edit TagRule Dialog -->
	<el-dialog
		v-model="ruleDialogVisible"
		:title="editingRuleId ? t('message.bubu.enrichments.ruleEditTitle') : t('message.bubu.enrichments.ruleCreateTitle')"
		width="580px"
	>
		<el-form label-width="100px">
			<el-form-item :label="t('message.bubu.enrichments.fieldRuleName')" required>
				<el-input v-model="ruleForm.name" :placeholder="t('message.bubu.enrichments.ruleNamePlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.enrichments.fieldPriority')">
				<el-input-number v-model="ruleForm.priority" :min="1" :max="9999" />
				<el-checkbox v-model="ruleForm.stop_on_match" style="margin-left: 16px">
					{{ t('message.bubu.enrichments.stopOnMatchLabel') }}
				</el-checkbox>
				<el-switch v-model="ruleForm.is_active" :active-text="t('message.bubu.domain.actions.enable')" style="margin-left: 16px" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.enrichments.fieldMatchers')">
				<MatcherEditor v-model="ruleForm.matchers" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.enrichments.fieldAddLabels')">
				<KeyValueEditor v-model="ruleForm.addLabels" :add-label="t('message.bubu.enrichments.addLabelPairBtn')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.enrichments.fieldRemoveKeys')">
				<el-input
					v-model="ruleForm.removeKeysText"
					:placeholder="t('message.bubu.enrichments.removeKeysPlaceholder')"
				/>
				<div class="field-help">{{ t('message.bubu.enrichments.removeKeysHelp') }}</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.enrichments.fieldOverwrite')">
				<el-checkbox v-model="ruleForm.overwrite">{{ t('message.bubu.enrichments.overwriteCheckbox') }}</el-checkbox>
			</el-form-item>
			<el-alert
				v-if="ruleCrossSourceConflicts.length > 0"
				type="warning"
				:closable="false"
				show-icon
				style="margin-bottom: 12px"
				:title="
					ruleForm.overwrite
						? t('message.bubu.enrichments.ruleConflictAlertOverwrite', {
								keys: ruleCrossSourceConflicts.join(t('message.bubu.enrichments.listSeparator')),
							})
						: t('message.bubu.enrichments.ruleConflictAlertKeep', {
								keys: ruleCrossSourceConflicts.join(t('message.bubu.enrichments.listSeparator')),
							})
				"
			/>
			<el-form-item :label="t('message.bubu.enrichments.fieldDescription')">
				<el-input v-model="ruleForm.description" type="textarea" :rows="2" />
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="ruleDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="ruleSaving" @click="submitTagRule">
				{{ editingRuleId ? t('message.bubu.enrichments.saveChangesBtn') : t('message.bubu.enrichments.createRuleBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.tab-actions {
	display: flex;
	justify-content: flex-end;
	margin-bottom: 12px;
}
.chip-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
