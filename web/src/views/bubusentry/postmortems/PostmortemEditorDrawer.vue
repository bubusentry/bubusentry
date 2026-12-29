<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	actionItemApi,
	postmortemApi,
	type ActionItemStatus,
	type PostmortemActionItem,
	type PostmortemItem,
	type PostmortemStatus,
} from '/@/api/bubusentry/insights';
import MarkdownEditor from '/@/components/bubusentry/MarkdownEditor.vue';
import { formatDateTime, formatDuration } from '/@/utils/bubusentryFormat';
import type { SelectableUser } from './postmortemUtils';

const props = defineProps<{
	canHandle: boolean;
	aiConfigured: boolean;
	selectableUsers: SelectableUser[];
	rootCauseCategories: string[];
	pmStatusMeta: Record<PostmortemStatus, { label: string; type: 'info' | 'warning' | 'success' }>;
	actionStatusMeta: Record<ActionItemStatus, { label: string; type: 'info' | 'warning' | 'success' | 'danger' }>;
	sevColor: Record<string, string>;
	getWorkspaceId?: () => number | null;
	getWorkspaceScopeGen?: () => number;
}>();

const emit = defineEmits<{
	(e: 'saved'): void;
	(e: 'open-markdown', pmId: number): void;
	(e: 'open-suggest', pm: PostmortemItem): void;
	(e: 'create-action', pmId: number): void;
	(e: 'edit-action', row: PostmortemActionItem): void;
	(e: 'toggle-action-done', row: PostmortemActionItem): void;
	(e: 'delete-action', row: PostmortemActionItem): void;
}>();

const { t } = useI18n();

const drawerVisible = ref(false);
const editingPm = ref<PostmortemItem | null>(null);
const pmSaving = ref(false);
const aiDraftLoading = ref(false);
const pmForm = reactive({
	title: '',
	status: 'draft' as PostmortemStatus,
	severity: 'P2' as 'P0' | 'P1' | 'P2' | 'P3' | 'P4',
	root_cause_category: '',
	owner: null as number | null,
	impact_summary: '',
	trigger_and_detection: '',
	root_cause: '',
	resolution_steps: '',
	lessons_learned: '',
});
const drawerActions = ref<PostmortemActionItem[]>([]);
let drawerSessionSeq = 0;
let loadGen = 0;

function currentWsId(): number | null {
	return props.getWorkspaceId ? props.getWorkspaceId() : null;
}

function currentScopeGen(): number {
	return props.getWorkspaceScopeGen ? props.getWorkspaceScopeGen() : 0;
}

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId === currentWsId() && reqScopeGen === currentScopeGen();
}

function isSessionValid(
	reqWsId: number | null,
	reqScopeGen: number,
	mySession: number,
	expectedPmId?: number
): boolean {
	if (!isScopeValid(reqWsId, reqScopeGen) || mySession !== drawerSessionSeq) return false;
	if (expectedPmId !== undefined && editingPm.value?.id !== expectedPmId) return false;
	return true;
}

function invalidateDrawerSession() {
	drawerSessionSeq += 1;
	loadGen += 1;
	activeWriteCount = 0;
	writeOpSeq = 0;
	fieldBaselineSeq = createZeroFieldSeq();
	pmSaving.value = false;
	aiDraftLoading.value = false;
}

type PmFormSnapshot = {
	title: string;
	status: PostmortemStatus;
	severity: 'P0' | 'P1' | 'P2' | 'P3' | 'P4';
	root_cause_category: string;
	owner: number | null;
	impact_summary: string;
	trigger_and_detection: string;
	root_cause: string;
	resolution_steps: string;
	lessons_learned: string;
};

const PM_EDITABLE_FIELDS: ReadonlyArray<keyof PmFormSnapshot> = [
	'title',
	'status',
	'severity',
	'root_cause_category',
	'owner',
	'impact_summary',
	'trigger_and_detection',
	'root_cause',
	'resolution_steps',
	'lessons_learned',
];

const REFRESH_DRAFT_FIELDS: ReadonlyArray<keyof PmFormSnapshot> = [
	'impact_summary',
	'trigger_and_detection',
	'root_cause',
	'resolution_steps',
	'root_cause_category',
];

let pmBaseline: PmFormSnapshot | null = null;
let writeOpSeq = 0;
let activeWriteCount = 0;
let fieldBaselineSeq: Record<keyof PmFormSnapshot, number> = createZeroFieldSeq();

function createZeroFieldSeq(): Record<keyof PmFormSnapshot, number> {
	return {
		title: 0,
		status: 0,
		severity: 0,
		root_cause_category: 0,
		owner: 0,
		impact_summary: 0,
		trigger_and_detection: 0,
		root_cause: 0,
		resolution_steps: 0,
		lessons_learned: 0,
	};
}

function normalizePmForm(): PmFormSnapshot {
	return {
		title: (pmForm.title || '').trim(),
		status: pmForm.status,
		severity: pmForm.severity,
		root_cause_category: (pmForm.root_cause_category || '').trim(),
		owner: pmForm.owner ?? null,
		impact_summary: pmForm.impact_summary || '',
		trigger_and_detection: pmForm.trigger_and_detection || '',
		root_cause: pmForm.root_cause || '',
		resolution_steps: pmForm.resolution_steps || '',
		lessons_learned: pmForm.lessons_learned || '',
	};
}

function normalizeFieldValue<K extends keyof PmFormSnapshot>(key: K, raw: any): PmFormSnapshot[K] {
	if (key === 'title' || key === 'root_cause_category') {
		return String(raw ?? '').trim() as PmFormSnapshot[K];
	}
	if (key === 'owner') {
		return (raw ?? null) as PmFormSnapshot[K];
	}
	if (key === 'status' || key === 'severity') {
		return raw as PmFormSnapshot[K];
	}
	return String(raw ?? '') as PmFormSnapshot[K];
}

function applyPmSnapshot(pm: PostmortemItem) {
	pmForm.title = pm.title ?? '';
	pmForm.status = pm.status;
	pmForm.severity = pm.severity;
	pmForm.root_cause_category = pm.root_cause_category || '';
	pmForm.owner = pm.owner ?? null;
	pmForm.impact_summary = pm.impact_summary || '';
	pmForm.trigger_and_detection = pm.trigger_and_detection || '';
	pmForm.root_cause = pm.root_cause || '';
	pmForm.resolution_steps = pm.resolution_steps || '';
	pmForm.lessons_learned = pm.lessons_learned || '';
	pmBaseline = normalizePmForm();
	writeOpSeq = 0;
	activeWriteCount = 0;
	fieldBaselineSeq = createZeroFieldSeq();
}

function applyServerWriteResponse(
	updated: Partial<PostmortemItem>,
	writeSeq: number,
	sentPatch: Partial<PmFormSnapshot>,
	ownedFields: ReadonlyArray<keyof PmFormSnapshot>,
	options: { allowPassiveSync?: boolean; overwriteDirtyOwned?: boolean } = {}
) {
	if (!pmBaseline || !editingPm.value) return;
	const { allowPassiveSync = true, overwriteDirtyOwned = false } = options;
	const currentNow = normalizePmForm();
	const nextBaseline: PmFormSnapshot = { ...pmBaseline };
	const nextEditing: Record<string, any> = { ...editingPm.value };
	const editableSet = new Set<string>(PM_EDITABLE_FIELDS);
	const ownedSet = new Set<keyof PmFormSnapshot>(ownedFields);
	const maxConfirmedSeq = Math.max(...Object.values(fieldBaselineSeq));
	for (const [rawKey, rawVal] of Object.entries(updated)) {
		if (rawVal === undefined) continue;
		if (!editableSet.has(rawKey)) {
			if (writeSeq >= maxConfirmedSeq || !allowPassiveSync) {
				nextEditing[rawKey] = rawVal;
			}
			continue;
		}
		const key = rawKey as keyof PmFormSnapshot;
		const isOwned = ownedSet.has(key);
		if (isOwned) {
			if (writeSeq < fieldBaselineSeq[key]) continue;
			const serverVal = normalizeFieldValue(key, rawVal);
			const expectedLocal = key in sentPatch ? (sentPatch as any)[key] : pmBaseline[key];
			(nextBaseline as any)[key] = serverVal;
			nextEditing[key] = rawVal;
			fieldBaselineSeq[key] = writeSeq;
			if (overwriteDirtyOwned || currentNow[key] === expectedLocal) {
				(pmForm as any)[key] = serverVal;
			}
		} else if (allowPassiveSync && fieldBaselineSeq[key] === 0) {
			const serverVal = normalizeFieldValue(key, rawVal);
			(nextBaseline as any)[key] = serverVal;
			nextEditing[key] = rawVal;
			if (currentNow[key] === pmBaseline[key]) {
				(pmForm as any)[key] = serverVal;
			}
		}
	}
	editingPm.value = nextEditing as PostmortemItem;
	pmBaseline = nextBaseline;
}

watch(
	drawerVisible,
	(val) => {
		if (!val) {
			invalidateDrawerSession();
			editingPm.value = null;
			pmBaseline = null;
			drawerActions.value = [];
		}
	},
	{ flush: 'sync' }
);

const formatTime = (val?: string | null) => formatDateTime(val);

async function loadDrawerActions(
	pmId: number,
	reqWsId: number | null,
	reqScopeGen: number,
	mySession: number,
	expectedGen?: number
) {
	const res = await actionItemApi.list({ postmortem: pmId, page_size: 100 });
	if (!isSessionValid(reqWsId, reqScopeGen, mySession, pmId)) return;
	if (expectedGen !== undefined && expectedGen !== loadGen) return;
	drawerActions.value = res.results || [];
}

async function open(pmOrId: PostmortemItem | number) {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	invalidateDrawerSession();
	const mySession = drawerSessionSeq;
	const gen = ++loadGen;
	const pmId = typeof pmOrId === 'number' ? pmOrId : pmOrId.id;
	const pm = await postmortemApi.get(pmId);
	if (!isScopeValid(reqWsId, reqScopeGen) || mySession !== drawerSessionSeq || gen !== loadGen) return;
	editingPm.value = pm;
	applyPmSnapshot(pm);
	drawerVisible.value = true;
	await loadDrawerActions(pm.id, reqWsId, reqScopeGen, mySession, gen);
}

async function reloadActions(pmId?: number) {
	const targetId = pmId ?? editingPm.value?.id;
	if (!targetId) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = drawerSessionSeq;
	await loadDrawerActions(targetId, reqWsId, reqScopeGen, mySession);
}

function close() {
	invalidateDrawerSession();
	drawerVisible.value = false;
	editingPm.value = null;
	pmBaseline = null;
	drawerActions.value = [];
}

function getEditingPmId(): number | null {
	return editingPm.value?.id ?? null;
}

function buildDirtyPatch(): Partial<PostmortemItem> | null {
	if (!pmBaseline) return null;
	const current = normalizePmForm();
	const patch: Partial<PostmortemItem> = {};
	for (const key of PM_EDITABLE_FIELDS) {
		if (current[key] !== pmBaseline[key]) {
			(patch as any)[key] = current[key];
		}
	}
	return patch;
}

async function savePm(): Promise<boolean> {
	if (!editingPm.value || !pmBaseline) return false;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return false;
	if (!pmForm.title.trim()) {
		ElMessage.warning(t('message.bubu.postmortems.pmTitleRequired'));
		return false;
	}
	const patch = buildDirtyPatch();
	if (!patch) return false;
	if (Object.keys(patch).length === 0) {
		return true;
	}
	const reqScopeGen = currentScopeGen();
	const mySession = drawerSessionSeq;
	const targetId = editingPm.value.id;
	const myWriteSeq = ++writeOpSeq;
	const ownedKeys = Object.keys(patch) as Array<keyof PmFormSnapshot>;
	activeWriteCount += 1;
	let released = false;
	const releaseSlot = () => {
		if (!released && mySession === drawerSessionSeq) {
			released = true;
			activeWriteCount = Math.max(0, activeWriteCount - 1);
		}
	};
	pmSaving.value = true;
	try {
		const updated = await postmortemApi.update(targetId, patch);
		releaseSlot();
		if (!isSessionValid(reqWsId, reqScopeGen, mySession, targetId)) {
			if (isScopeValid(reqWsId, reqScopeGen)) {
				emit('saved');
			}
			return false;
		}
		applyServerWriteResponse(updated, myWriteSeq, patch as Partial<PmFormSnapshot>, ownedKeys, {
			allowPassiveSync: activeWriteCount === 0,
		});
		ElMessage.success(t('message.bubu.postmortems.pmSaved'));
		emit('saved');
		return true;
	} finally {
		releaseSlot();
		if (isSessionValid(reqWsId, reqScopeGen, mySession, targetId)) {
			pmSaving.value = false;
		}
	}
}

async function refreshDraftFromIncident() {
	if (!editingPm.value || !pmBaseline) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = drawerSessionSeq;
	const targetId = editingPm.value.id;
	const incidentId = editingPm.value.incident;
	await ElMessageBox.confirm(
		t('message.bubu.postmortems.refreshDraftConfirm'),
		t('message.bubu.postmortems.refreshDraftTitle')
	);
	if (!isSessionValid(reqWsId, reqScopeGen, mySession, targetId)) return;
	const myWriteSeq = ++writeOpSeq;
	activeWriteCount += 1;
	let released = false;
	const releaseSlot = () => {
		if (!released && mySession === drawerSessionSeq) {
			released = true;
			activeWriteCount = Math.max(0, activeWriteCount - 1);
		}
	};
	try {
		const updated = await postmortemApi.generate(incidentId, true, targetId);
		releaseSlot();
		if (!isSessionValid(reqWsId, reqScopeGen, mySession, targetId)) return;
		applyServerWriteResponse(updated, myWriteSeq, {}, REFRESH_DRAFT_FIELDS, {
			allowPassiveSync: false,
			overwriteDirtyOwned: true,
		});
		ElMessage.success(t('message.bubu.postmortems.draftSynced'));
		emit('saved');
	} finally {
		releaseSlot();
	}
}

async function publishPm() {
	if (!editingPm.value || !pmBaseline) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = drawerSessionSeq;
	const targetId = editingPm.value.id;
	const saved = await savePm();
	if (!saved || !isSessionValid(reqWsId, reqScopeGen, mySession, targetId)) return;
	const myWriteSeq = ++writeOpSeq;
	activeWriteCount += 1;
	let released = false;
	const releaseSlot = () => {
		if (!released && mySession === drawerSessionSeq) {
			released = true;
			activeWriteCount = Math.max(0, activeWriteCount - 1);
		}
	};
	try {
		const published = await postmortemApi.publish(targetId);
		releaseSlot();
		if (!isSessionValid(reqWsId, reqScopeGen, mySession, targetId)) {
			if (isScopeValid(reqWsId, reqScopeGen)) {
				emit('saved');
			}
			return;
		}
		applyServerWriteResponse(published, myWriteSeq, {}, ['status'], {
			allowPassiveSync: activeWriteCount === 0,
		});
		ElMessage.success(t('message.bubu.postmortems.pmPublished'));
		emit('saved');
	} finally {
		releaseSlot();
	}
}

async function runAiPostmortemDraft() {
	if (!editingPm.value) return;
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = drawerSessionSeq;
	const targetId = editingPm.value.id;
	aiDraftLoading.value = true;
	try {
		const res = await postmortemApi.aiDraft(targetId);
		if (!isSessionValid(reqWsId, reqScopeGen, mySession, targetId)) return;
		const providerLabel = res.provider_name || res.model;
		const heading = t('message.bubu.postmortems.aiDraftHeading', { provider: providerLabel });
		pmForm.lessons_learned = pmForm.lessons_learned
			? `${pmForm.lessons_learned}\n\n---\n${heading}\n${res.content}`
			: res.content;
		ElMessage.success(t('message.bubu.postmortems.aiDraftAppended', { provider: providerLabel }));
	} catch (err: any) {
		if (isSessionValid(reqWsId, reqScopeGen, mySession, targetId)) {
			ElMessage.warning(err?.response?.data?.detail || t('message.bubu.postmortems.aiDraftFailed'));
		}
	} finally {
		if (isSessionValid(reqWsId, reqScopeGen, mySession, targetId)) {
			aiDraftLoading.value = false;
		}
	}
}

defineExpose({ open, reloadActions, close, getEditingPmId });
</script>

<template>
	<el-drawer v-model="drawerVisible" size="780px" destroy-on-close>
		<template #header>
			<div class="drawer-head">
				<div>
					<div class="drawer-title-row">
						<span v-if="editingPm" class="mono inc-tag">{{ editingPm.incident_no }}</span>
						<span class="drawer-title">{{ t('message.bubu.postmortems.drawerTitle') }}</span>
						<el-tag v-if="editingPm" size="small" :type="pmStatusMeta[editingPm.status]?.type || 'info'">
							{{ pmStatusMeta[editingPm.status]?.label || editingPm.status_label || editingPm.status }}
						</el-tag>
					</div>
					<div v-if="editingPm" class="drawer-meta mono">
						{{
							t('message.bubu.postmortems.drawerMeta', {
								mtta: formatDuration(editingPm.incident_mtta_seconds),
								mttr: formatDuration(editingPm.incident_mttr_seconds),
								alerts: editingPm.incident_alert_count,
							})
						}}
					</div>
				</div>
				<div v-if="editingPm" class="drawer-actions">
					<el-button size="small" plain @click="emit('open-markdown', editingPm.id)">
						{{ t('message.bubu.postmortems.exportMarkdownBtn') }}
					</el-button>
					<el-button v-if="canHandle" size="small" plain @click="refreshDraftFromIncident">
						{{ t('message.bubu.postmortems.refreshDraftBtn') }}
					</el-button>
					<el-button
						v-if="canHandle && aiConfigured"
						size="small"
						type="primary"
						plain
						:loading="aiDraftLoading"
						@click="runAiPostmortemDraft"
					>
						{{ t('message.bubu.postmortems.aiDraftBtn') }}
					</el-button>
					<el-button v-if="canHandle" size="small" type="primary" :loading="pmSaving" @click="savePm">
						{{ t('message.bubu.domain.actions.save') }}
					</el-button>
					<el-button
						v-if="canHandle && editingPm.status !== 'published'"
						size="small"
						type="success"
						@click="publishPm"
					>
						{{ t('message.bubu.postmortems.publishArchiveBtn') }}
					</el-button>
				</div>
			</div>
		</template>

		<div v-if="editingPm" class="drawer-body">
			<el-form label-position="top" :disabled="!canHandle">
				<el-form-item :label="t('message.bubu.postmortems.fieldPmTitle')">
					<el-input v-model="pmForm.title" />
				</el-form-item>
				<el-row :gutter="12">
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.postmortems.fieldPmSeverity')">
							<el-select v-model="pmForm.severity" style="width: 100%">
								<el-option v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :label="s" :value="s" />
							</el-select>
						</el-form-item>
					</el-col>
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.postmortems.fieldPmStatus')">
							<el-select v-model="pmForm.status" style="width: 100%">
								<el-option :label="t('message.bubu.postmortems.pmStatusDraft')" value="draft" />
								<el-option :label="t('message.bubu.postmortems.pmStatusInReview')" value="in_review" />
								<el-option :label="t('message.bubu.postmortems.pmStatusPublished')" value="published" />
							</el-select>
						</el-form-item>
					</el-col>
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.postmortems.fieldRootCauseCat')">
							<el-select
								v-model="pmForm.root_cause_category"
								filterable
								allow-create
								clearable
								:placeholder="t('message.bubu.postmortems.selectOrInputPlaceholder')"
								style="width: 100%"
							>
								<el-option v-for="c in rootCauseCategories" :key="c" :label="c" :value="c" />
							</el-select>
						</el-form-item>
					</el-col>
					<el-col :span="6">
						<el-form-item :label="t('message.bubu.postmortems.fieldOwner')">
							<el-select
								v-model="pmForm.owner"
								clearable
								filterable
								style="width: 100%"
								:placeholder="t('message.bubu.postmortems.searchUserPlaceholder')"
							>
								<el-option
									v-for="u in selectableUsers"
									:key="u.id"
									:label="u.dept_name ? `${u.name || u.username} (${u.dept_name})` : (u.name || u.username)"
									:value="u.id"
								/>
							</el-select>
						</el-form-item>
					</el-col>
				</el-row>

				<div v-if="editingPm.related_changes.length > 0" class="linked-changes-box">
					<div class="sub-hd">
						{{ t('message.bubu.postmortems.linkedChangesHeading', { count: editingPm.related_changes.length }) }}
					</div>
					<div v-for="c in editingPm.related_changes" :key="c.id" class="chg-mini">
						<el-tag size="small" effect="plain">{{ c.change_type_label }}</el-tag>
						<b>{{ c.title }}</b>
						<span v-if="c.service" class="mono svc-chip">{{ c.service }}</span>
						<span v-if="c.version" class="mono">{{ c.version }}</span>
						<span class="muted mono">{{ formatTime(c.occurred_at) }}</span>
					</div>
				</div>

				<el-form-item :label="t('message.bubu.postmortems.secImpactSummary')">
					<MarkdownEditor v-model="pmForm.impact_summary" mode="compact" :rows="3" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.postmortems.secTriggerDetection')">
					<MarkdownEditor v-model="pmForm.trigger_and_detection" mode="compact" :rows="3" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.postmortems.secRootCause')">
					<MarkdownEditor v-model="pmForm.root_cause" mode="full" :rows="5" :min-height="150" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.postmortems.secResolutionSteps')">
					<MarkdownEditor v-model="pmForm.resolution_steps" mode="compact" :rows="4" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.postmortems.secLessonsLearned')">
					<MarkdownEditor v-model="pmForm.lessons_learned" mode="full" :rows="5" :min-height="150" />
				</el-form-item>
			</el-form>

			<!-- Embedded Action Items Section -->
			<div class="drawer-actions-section">
				<div class="sub-bar">
					<span class="sub-hd">
						{{ t('message.bubu.postmortems.secActionItems', { count: drawerActions.length }) }}
					</span>
					<div v-if="canHandle" style="display: flex; gap: 8px">
						<el-button type="warning" size="small" plain @click="emit('open-suggest', editingPm)">
							✨ {{ t('message.bubu.postmortems.suggestActionsBtn') }}
						</el-button>
						<el-button type="primary" size="small" plain @click="emit('create-action', editingPm.id)">
							{{ t('message.bubu.postmortems.addActionPlusBtn') }}
						</el-button>
					</div>
				</div>
				<el-empty
					v-if="drawerActions.length === 0"
					:description="t('message.bubu.postmortems.drawerEmptyActions')"
					:image-size="56"
				/>
				<div v-else class="mini-action-list">
					<div
						v-for="ai in drawerActions"
						:key="ai.id"
						class="mini-action-row"
						@dblclick="emit('edit-action', ai)"
					>
						<span class="sev-badge" :style="{ backgroundColor: sevColor[ai.priority] || '#64748B' }">{{ ai.priority }}</span>
						<div class="mini-action-main">
							<div class="ai-title" :class="{ done: ai.status === 'done' }">{{ ai.title }}</div>
							<div class="mini-action-meta">
								<el-tag size="small" :type="actionStatusMeta[ai.status]?.type || 'info'">
									{{ actionStatusMeta[ai.status]?.label || ai.status_label || ai.status }}
								</el-tag>
								<span v-if="ai.category">{{ ai.category }}</span>
								<span>
									{{
										t('message.bubu.postmortems.miniAssignee', {
											name: ai.assignee_display || ai.assignee_name || t('message.bubu.postmortems.pendingAssign'),
										})
									}}
								</span>
								<span v-if="ai.due_date" :class="{ 'overdue-txt': ai.is_overdue }">
									{{ t('message.bubu.postmortems.miniDue', { date: ai.due_date }) }}
								</span>
							</div>
						</div>
						<div v-if="canHandle" class="mini-action-ops">
							<el-button link type="success" size="small" @click="emit('toggle-action-done', ai)">
								{{ ai.status === 'done' ? t('message.bubu.postmortems.reopenBtn') : t('message.bubu.postmortems.completeBtn') }}
							</el-button>
							<el-button link type="primary" size="small" @click="emit('edit-action', ai)">
								{{ t('message.bubu.domain.actions.edit') }}
							</el-button>
							<el-button link type="danger" size="small" @click="emit('delete-action', ai)">
								{{ t('message.bubu.domain.actions.delete') }}
							</el-button>
						</div>
					</div>
				</div>
			</div>
		</div>
	</el-drawer>
</template>

<style scoped>
.sev-badge {
	display: inline-block;
	padding: 1px 6px;
	border-radius: 4px;
	color: #ffffff;
	font-size: 11px;
	font-weight: 700;
}
.ai-title {
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.ai-title.done {
	text-decoration: line-through;
	color: #94a3b8;
}
.overdue-txt {
	color: #dc2626;
	font-weight: 600;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
}
.muted {
	color: #94a3b8;
}
.drawer-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 12px;
	width: 100%;
	flex-wrap: wrap;
}
.drawer-title-row {
	display: flex;
	align-items: center;
	gap: 8px;
}
.inc-tag {
	background: var(--ah-tint-info-bg, #eff6ff);
	color: var(--ah-tint-info-fg, #1d4ed8);
	padding: 2px 7px;
	border-radius: 5px;
	font-weight: 700;
}
.drawer-title {
	font-size: 16px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.drawer-meta {
	margin-top: 4px;
	color: var(--ah-ink-muted, #64748b);
}
.drawer-actions {
	display: flex;
	gap: 6px;
	flex-wrap: wrap;
}
.drawer-body {
	display: flex;
	flex-direction: column;
	gap: 12px;
}
.linked-changes-box {
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 10px 12px;
	margin-bottom: 12px;
}
.sub-hd {
	font-size: 13px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
}
.chg-mini {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	margin-top: 6px;
	font-size: 12px;
}
.svc-chip {
	background: var(--ah-tint-info-bg, #eff6ff);
	color: var(--ah-tint-info-fg, #1d4ed8);
	padding: 1px 6px;
	border-radius: 4px;
}
.drawer-actions-section {
	border-top: 1px solid var(--ah-border, #e2e8f0);
	padding-top: 14px;
}
.sub-bar {
	display: flex;
	justify-content: space-between;
	align-items: center;
	margin-bottom: 10px;
}
.mini-action-list {
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.mini-action-row {
	display: flex;
	align-items: flex-start;
	gap: 10px;
	padding: 10px 12px;
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	background: var(--ah-surface, #ffffff);
	cursor: pointer;
}
.mini-action-row:hover {
	border-color: var(--ah-tint-info-border, #93c5fd);
}
.mini-action-main {
	flex: 1;
	min-width: 0;
}
.mini-action-meta {
	display: flex;
	align-items: center;
	gap: 10px;
	flex-wrap: wrap;
	margin-top: 4px;
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.mini-action-ops {
	display: flex;
	gap: 4px;
}
</style>
