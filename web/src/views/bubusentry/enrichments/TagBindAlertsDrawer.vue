<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { alertApi, type AlertItem } from '/@/api/bubusentry/alert';
import { enrichmentApi } from '/@/api/bubusentry/enrichment';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { handlingStatusLabel } from '/@/utils/bubuDomainI18n';

const props = defineProps<{
	canHandle: boolean;
	tagBadgeStyle: (color?: string) => Record<string, string>;
	getWorkspaceId?: () => number | null;
	getWorkspaceScopeGen?: () => number;
}>();

const emit = defineEmits<{
	(e: 'changed'): void;
}>();

const { t } = useI18n();

const bindDrawerVisible = ref(false);
const bindTarget = ref<{ label_key: string; label_value: string; color: string; managed: boolean } | null>(null);
const bindCustomValue = ref('');
const bindActiveTab = ref<'bound' | 'candidate'>('bound');

const boundLoading = ref(false);
const boundAlerts = ref<AlertItem[]>([]);
const boundTotal = ref(0);
const boundPage = ref(1);
const boundPageSize = ref(20);
const boundSelectedIds = ref<number[]>([]);
const boundSearch = ref('');
const boundIncludeClosed = ref(false);

const candidateLoading = ref(false);
const candidateAlerts = ref<AlertItem[]>([]);
const candidateTotal = ref(0);
const candidatePage = ref(1);
const candidatePageSize = ref(20);
const candidateSelectedIds = ref<number[]>([]);
const candidateSearch = ref('');
const candidateHost = ref('');
const candidateSeverity = ref('');
const candidateIncludeClosed = ref(false);
const bindSubmitting = ref(false);

let sessionSeq = 0;
let boundFetchGen = 0;
let candidateFetchGen = 0;

function currentWsId(): number | null {
	return props.getWorkspaceId ? props.getWorkspaceId() : null;
}

function currentScopeGen(): number {
	return props.getWorkspaceScopeGen ? props.getWorkspaceScopeGen() : 0;
}

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId === currentWsId() && reqScopeGen === currentScopeGen();
}

function invalidateSession() {
	sessionSeq += 1;
	boundFetchGen += 1;
	candidateFetchGen += 1;
	boundLoading.value = false;
	candidateLoading.value = false;
	bindSubmitting.value = false;
}

watch(
	bindDrawerVisible,
	(val) => {
		if (!val) {
			invalidateSession();
			bindTarget.value = null;
			boundSelectedIds.value = [];
			candidateSelectedIds.value = [];
		}
	},
	{ flush: 'sync' }
);

function close() {
	invalidateSession();
	bindDrawerVisible.value = false;
	bindTarget.value = null;
}

function resetWorkspaceState() {
	close();
	bindCustomValue.value = '';
	boundAlerts.value = [];
	boundTotal.value = 0;
	boundPage.value = 1;
	boundSelectedIds.value = [];
	candidateAlerts.value = [];
	candidateTotal.value = 0;
	candidatePage.value = 1;
	candidateSelectedIds.value = [];
}

const effectiveBindValue = computed(() => {
	if (!bindTarget.value) return '';
	return (bindTarget.value.label_value || bindCustomValue.value).trim();
});

async function open(row: { label_key: string; label_value: string; color?: string; managed?: boolean }) {
	if (props.getWorkspaceId && !currentWsId()) return;
	invalidateSession();
	bindTarget.value = {
		label_key: row.label_key,
		label_value: row.label_value,
		color: row.color || '',
		managed: Boolean(row.managed),
	};
	bindCustomValue.value = '';
	bindActiveTab.value = row.label_value || !props.canHandle ? 'bound' : 'candidate';
	boundSelectedIds.value = [];
	candidateSelectedIds.value = [];
	boundSearch.value = '';
	candidateSearch.value = '';
	candidateHost.value = '';
	candidateSeverity.value = '';
	boundAlerts.value = [];
	boundTotal.value = 0;
	candidateAlerts.value = [];
	candidateTotal.value = 0;
	bindDrawerVisible.value = true;
	if (props.canHandle) {
		await Promise.all([fetchBoundAlerts(), fetchCandidateAlerts()]);
	} else {
		await fetchBoundAlerts();
	}
}

async function fetchBoundAlerts(resetPage = false) {
	if (!bindTarget.value) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = sessionSeq;
	if (resetPage) boundPage.value = 1;
	const val = effectiveBindValue.value;
	if (!val) {
		boundAlerts.value = [];
		boundTotal.value = 0;
		return;
	}
	const myFetch = ++boundFetchGen;
	boundLoading.value = true;
	try {
		const res = await alertApi.list({
			label: `${bindTarget.value.label_key}:${val}`,
			search: boundSearch.value.trim() || undefined,
			include_closed: boundIncludeClosed.value ? 'true' : 'false',
			include_silenced: 'true',
			page: boundPage.value,
			page_size: boundPageSize.value,
		});
		if (!isScopeValid(reqWsId, reqScopeGen) || mySession !== sessionSeq || myFetch !== boundFetchGen) return;
		boundAlerts.value = res.results || [];
		boundTotal.value = res.count || 0;
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq && myFetch === boundFetchGen) {
			boundLoading.value = false;
		}
	}
}

async function fetchCandidateAlerts(resetPage = false) {
	if (!bindTarget.value) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = sessionSeq;
	if (resetPage) candidatePage.value = 1;
	const myFetch = ++candidateFetchGen;
	candidateLoading.value = true;
	try {
		const res = await alertApi.list({
			search: candidateSearch.value.trim() || undefined,
			host: candidateHost.value.trim() || undefined,
			severity: candidateSeverity.value || undefined,
			include_closed: candidateIncludeClosed.value ? 'true' : 'false',
			include_silenced: 'true',
			page: candidatePage.value,
			page_size: candidatePageSize.value,
		});
		if (!isScopeValid(reqWsId, reqScopeGen) || mySession !== sessionSeq || myFetch !== candidateFetchGen) return;
		candidateAlerts.value = res.results || [];
		candidateTotal.value = res.count || 0;
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq && myFetch === candidateFetchGen) {
			candidateLoading.value = false;
		}
	}
}

function alertAlreadyHasTargetTag(alert: AlertItem): boolean {
	if (!bindTarget.value) return false;
	const val = effectiveBindValue.value;
	if (!val) return false;
	return (alert.labels_json || {})[bindTarget.value.label_key] === val;
}

async function handleBindSelected() {
	if (!props.canHandle || !bindTarget.value) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const val = effectiveBindValue.value;
	if (!val) {
		ElMessage.warning(t('message.bubu.tagDialog.bindValRequired'));
		return;
	}
	if (candidateSelectedIds.value.length === 0) {
		ElMessage.warning(t('message.bubu.tagDialog.bindSelectRequired'));
		return;
	}
	const reqScopeGen = currentScopeGen();
	const mySession = sessionSeq;
	const labelKey = bindTarget.value.label_key;
	const ensureDef = !bindTarget.value.managed;
	bindSubmitting.value = true;
	try {
		const res = await enrichmentApi.bindAlerts({
			alert_ids: candidateSelectedIds.value,
			labels: { [labelKey]: val },
			ensure_definition: ensureDef,
		});
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq) {
			ElMessage.success(
				t('message.bubu.tagDialog.bindSuccessMsg', {
					count: res.updated_count,
					tag: `${labelKey}:${val}`,
				})
			);
			candidateSelectedIds.value = [];
			await Promise.all([fetchBoundAlerts(), fetchCandidateAlerts()]);
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			emit('changed');
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq) {
			bindSubmitting.value = false;
		}
	}
}

async function handleUnbindAlerts(alertIds: number[]) {
	if (!props.canHandle || !bindTarget.value || alertIds.length === 0) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = sessionSeq;
	const labelKey = bindTarget.value.label_key;
	const val = effectiveBindValue.value;
	bindSubmitting.value = true;
	try {
		const res = await enrichmentApi.unbindAlerts({
			label_key: labelKey,
			label_value: val,
			alert_ids: alertIds,
		});
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq) {
			ElMessage.success(t('message.bubu.tagDialog.unbindSuccessMsg', { count: res.updated_count }));
			boundSelectedIds.value = [];
			await Promise.all([fetchBoundAlerts(), fetchCandidateAlerts()]);
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			emit('changed');
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === sessionSeq) {
			bindSubmitting.value = false;
		}
	}
}

defineExpose({ open, close, resetWorkspaceState });
</script>

<template>
	<el-drawer
		v-model="bindDrawerVisible"
		size="820px"
		destroy-on-close
		:title="
			bindTarget
				? t('message.bubu.tagDialog.drawerTitleWithTag', {
						tag: `${bindTarget.label_key}${effectiveBindValue ? ':' + effectiveBindValue : ''}`,
				  })
				: t('message.bubu.tagDialog.drawerTitle')
		"
	>
		<div v-if="bindTarget" class="bind-drawer-body">
			<div class="bind-header-bar">
				<span class="tag-chip mono" :style="tagBadgeStyle(bindTarget.color)">
					{{ bindTarget.label_key }}:{{ effectiveBindValue || t('message.bubu.tagDialog.drawerNeedValTag') }}
				</span>
				<el-input
					v-if="!bindTarget.label_value"
					v-model="bindCustomValue"
					size="small"
					:placeholder="t('message.bubu.tagDialog.drawerKeyValPlaceholder')"
					style="width: 280px"
					@change="fetchBoundAlerts"
				/>
			</div>

			<el-tabs v-model="bindActiveTab">
				<el-tab-pane :label="t('message.bubu.tagDialog.drawerBoundTab', { count: boundTotal })" name="bound">
					<div class="drawer-filter-row">
						<TableSearchInput
							v-model="boundSearch"
							size="small"
							:placeholder="t('message.bubu.tagDialog.drawerSearchBoundPlaceholder')"
							width="220px"
							@search="fetchBoundAlerts(true)"
						/>
						<el-checkbox v-model="boundIncludeClosed" @change="fetchBoundAlerts(true)">
							{{ t('message.bubu.tagDialog.drawerIncludeClosed') }}
						</el-checkbox>
						<el-button size="small" @click="fetchBoundAlerts(true)">{{ t('message.bubu.domain.actions.search') }}</el-button>
						<el-button
							v-if="canHandle"
							type="danger"
							size="small"
							:disabled="boundSelectedIds.length === 0"
							:loading="bindSubmitting"
							@click="handleUnbindAlerts(boundSelectedIds)"
						>
							{{ t('message.bubu.tagDialog.drawerBatchUnbind', { count: boundSelectedIds.length }) }}
						</el-button>
					</div>

					<el-table
						:data="boundAlerts"
						v-loading="boundLoading"
						border
						size="small"
						max-height="460"
						@selection-change="(rows: AlertItem[]) => (boundSelectedIds = rows.map((r) => r.id))"
					>
						<el-table-column v-if="canHandle" type="selection" width="44" />
						<el-table-column prop="severity" :label="t('message.bubu.enrichments.tagTab.colSeverity')" width="66" align="center" />
						<el-table-column prop="title" :label="t('message.bubu.enrichments.tagTab.colAlertTitle')" min-width="240" show-overflow-tooltip />
						<el-table-column prop="host" :label="t('message.bubu.enrichments.tagTab.colHost')" width="140" show-overflow-tooltip />
						<el-table-column :label="t('message.bubu.enrichments.tagTab.colStatus')" width="100" align="center">
							<template #default="{ row }">
								{{ handlingStatusLabel(row.handling_status) }}
							</template>
						</el-table-column>
						<el-table-column v-if="canHandle" :label="t('message.bubu.enrichments.tagTab.colActions')" width="80" align="center">
							<template #default="{ row }">
								<el-button link type="danger" @click="handleUnbindAlerts([row.id])">
									{{ t('message.bubu.enrichments.tagTab.unbindBtn') }}
								</el-button>
							</template>
						</el-table-column>
					</el-table>
					<PaginationBar
						v-model:page="boundPage"
						v-model:page-size="boundPageSize"
						:total="boundTotal"
						small
						@change="fetchBoundAlerts()"
					/>
				</el-tab-pane>

				<el-tab-pane v-if="canHandle" :label="t('message.bubu.tagDialog.drawerCandidateTab')" name="candidate">
					<div class="drawer-filter-row">
						<TableSearchInput
							v-model="candidateSearch"
							size="small"
							:placeholder="t('message.bubu.tagDialog.drawerSearchCandidatePlaceholder')"
							width="190px"
							@search="fetchCandidateAlerts(true)"
						/>
						<el-input
							v-model="candidateHost"
							size="small"
							clearable
							:placeholder="t('message.bubu.tagDialog.drawerHostPlaceholder')"
							style="width: 130px"
							@keyup.enter="fetchCandidateAlerts(true)"
							@clear="fetchCandidateAlerts(true)"
						/>
						<el-select
							v-model="candidateSeverity"
							size="small"
							clearable
							:placeholder="t('message.bubu.tagDialog.drawerSeverityPlaceholder')"
							style="width: 88px"
							@change="fetchCandidateAlerts(true)"
						>
							<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="s" :value="s" />
						</el-select>
						<el-checkbox v-model="candidateIncludeClosed" @change="fetchCandidateAlerts(true)">
							{{ t('message.bubu.tagDialog.drawerIncludeClosed') }}
						</el-checkbox>
						<el-button size="small" @click="fetchCandidateAlerts(true)">{{ t('message.bubu.domain.actions.search') }}</el-button>
						<el-button
							type="primary"
							size="small"
							:disabled="candidateSelectedIds.length === 0 || !effectiveBindValue"
							:loading="bindSubmitting"
							@click="handleBindSelected"
						>
							{{ t('message.bubu.tagDialog.drawerBatchBind', { count: candidateSelectedIds.length }) }}
						</el-button>
					</div>

					<el-table
						:data="candidateAlerts"
						v-loading="candidateLoading"
						border
						size="small"
						max-height="460"
						@selection-change="(rows: AlertItem[]) => (candidateSelectedIds = rows.map((r) => r.id))"
					>
						<el-table-column
							type="selection"
							width="44"
							:selectable="(row: AlertItem) => !alertAlreadyHasTargetTag(row)"
						/>
						<el-table-column prop="severity" :label="t('message.bubu.enrichments.tagTab.colSeverity')" width="66" align="center" />
						<el-table-column prop="title" :label="t('message.bubu.enrichments.tagTab.colAlertTitle')" min-width="230" show-overflow-tooltip />
						<el-table-column prop="host" :label="t('message.bubu.enrichments.tagTab.colHost')" width="130" show-overflow-tooltip />
						<el-table-column :label="t('message.bubu.enrichments.tagTab.colBindStatus')" width="96" align="center">
							<template #default="{ row }">
								<el-tag v-if="alertAlreadyHasTargetTag(row)" size="small" type="success" effect="plain">
									{{ t('message.bubu.tagDialog.drawerBoundBadge') }}
								</el-tag>
								<span v-else class="muted">{{ t('message.bubu.tagDialog.drawerUnboundBadge') }}</span>
							</template>
						</el-table-column>
					</el-table>
					<PaginationBar
						v-model:page="candidatePage"
						v-model:page-size="candidatePageSize"
						:total="candidateTotal"
						small
						@change="fetchCandidateAlerts()"
					/>
				</el-tab-pane>
			</el-tabs>
		</div>
	</el-drawer>
</template>

<style scoped lang="scss">
.tag-chip {
	display: inline-flex;
	align-items: center;
	gap: 6px;
	padding: 2px 8px;
	border-radius: 6px;
	border: 1px solid var(--ah-border-strong, #cbd5e1);
	background: var(--ah-surface-subtle, #f8fafc);
	color: var(--ah-ink, #1e293b);
	font-size: 12px;
	font-weight: 500;
}
.muted {
	color: #94a3b8;
	font-size: 12px;
}
.mono {
	font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace;
}
.bind-header-bar {
	display: flex;
	align-items: center;
	gap: 12px;
	margin-bottom: 14px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
}
.drawer-filter-row {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	margin-bottom: 10px;
}
</style>
