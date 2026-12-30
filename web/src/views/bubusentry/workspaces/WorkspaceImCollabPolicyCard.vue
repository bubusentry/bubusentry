<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	workspaceApi,
	type ImCardActionCode,
	type WorkspaceImCardPolicy,
	type WorkspaceWarRoomPolicy,
} from '/@/api/bubusentry/workspace';

const props = defineProps<{
	selectedId: number | null;
	getScopeGen: () => number;
}>();

const { t } = useI18n();

const DEFAULT_IM_CARD_POLICY: WorkspaceImCardPolicy = {
	show_cmdb_summary: true,
	show_recent_change: true,
	show_ai_summary: true,
	show_warroom_link: true,
	change_window_minutes: 30,
	enabled_actions: ['ack', 'resolve', 'snooze', 'reassign', 'severity', 'create_warroom', 'ai_triage'],
};

const DEFAULT_WARROOM_POLICY: WorkspaceWarRoomPolicy = {
	auto_sync_members_on_reassign: true,
	auto_sync_members_on_escalate: true,
	rename_on_resolve: false,
	resolved_name_prefix: '',
	auto_archive_after_days: 0,
};

const loading = ref(false);
const saving = ref(false);
const loadFailed = ref(false);
const canConfigure = ref(false);
const loadedWorkspaceId = ref<number | null>(null);
let fetchSeq = 0;

const serverDefaults = reactive<{
	im_card_policy: WorkspaceImCardPolicy;
	warroom_policy: WorkspaceWarRoomPolicy;
}>({
	im_card_policy: { ...DEFAULT_IM_CARD_POLICY, enabled_actions: [...DEFAULT_IM_CARD_POLICY.enabled_actions] },
	warroom_policy: { ...DEFAULT_WARROOM_POLICY },
});

const cardForm = reactive<WorkspaceImCardPolicy>({
	...DEFAULT_IM_CARD_POLICY,
	enabled_actions: [...DEFAULT_IM_CARD_POLICY.enabled_actions],
});

const warroomForm = reactive<WorkspaceWarRoomPolicy>({
	...DEFAULT_WARROOM_POLICY,
});

const baseline = ref<{
	im_card_policy: WorkspaceImCardPolicy;
	warroom_policy: WorkspaceWarRoomPolicy;
} | null>(null);

const cardActionOptions = computed<Array<{ value: ImCardActionCode; label: string }>>(() => [
	{ value: 'ack', label: t('message.bubu.workspaces.imCollabActAck') },
	{ value: 'resolve', label: t('message.bubu.workspaces.imCollabActResolve') },
	{ value: 'snooze', label: t('message.bubu.workspaces.imCollabActSnooze') },
	{ value: 'reassign', label: t('message.bubu.workspaces.imCollabActReassign') },
	{ value: 'severity', label: t('message.bubu.workspaces.imCollabActSeverity') },
	{ value: 'create_warroom', label: t('message.bubu.workspaces.imCollabActWarroom') },
	{ value: 'ai_triage', label: t('message.bubu.workspaces.imCollabActAiTriage') },
]);

function normalizeCardSnapshot(src: Partial<WorkspaceImCardPolicy> | undefined): WorkspaceImCardPolicy {
	const d = serverDefaults.im_card_policy;
	const actions = Array.isArray(src?.enabled_actions)
		? [...src.enabled_actions]
		: [...d.enabled_actions];
	return {
		show_cmdb_summary: Boolean(src?.show_cmdb_summary ?? d.show_cmdb_summary),
		show_recent_change: Boolean(src?.show_recent_change ?? d.show_recent_change),
		show_ai_summary: Boolean(src?.show_ai_summary ?? d.show_ai_summary),
		show_warroom_link: Boolean(src?.show_warroom_link ?? d.show_warroom_link),
		change_window_minutes: Number(src?.change_window_minutes ?? d.change_window_minutes),
		enabled_actions: actions,
	};
}

function normalizeWarroomSnapshot(src: Partial<WorkspaceWarRoomPolicy> | undefined): WorkspaceWarRoomPolicy {
	const d = serverDefaults.warroom_policy;
	return {
		auto_sync_members_on_reassign: Boolean(
			src?.auto_sync_members_on_reassign ?? d.auto_sync_members_on_reassign
		),
		auto_sync_members_on_escalate: Boolean(
			src?.auto_sync_members_on_escalate ?? d.auto_sync_members_on_escalate
		),
		rename_on_resolve: Boolean(src?.rename_on_resolve ?? d.rename_on_resolve),
		resolved_name_prefix: String(src?.resolved_name_prefix ?? d.resolved_name_prefix),
		auto_archive_after_days: Number(src?.auto_archive_after_days ?? d.auto_archive_after_days),
	};
}

function applySnapshots(card: WorkspaceImCardPolicy, warroom: WorkspaceWarRoomPolicy) {
	Object.assign(cardForm, { ...card, enabled_actions: [...card.enabled_actions] });
	Object.assign(warroomForm, { ...warroom });
}

function isEqualJson(a: unknown, b: unknown): boolean {
	return JSON.stringify(a) === JSON.stringify(b);
}

const isLoadedForSelected = computed(
	() =>
		props.selectedId !== null &&
		loadedWorkspaceId.value === props.selectedId &&
		baseline.value !== null &&
		!loading.value &&
		!loadFailed.value
);

const cardChanged = computed(() => {
	if (!baseline.value) return false;
	return !isEqualJson(normalizeCardSnapshot(cardForm), baseline.value.im_card_policy);
});

const warroomChanged = computed(() => {
	if (!baseline.value) return false;
	return !isEqualJson(normalizeWarroomSnapshot(warroomForm), baseline.value.warroom_policy);
});

const hasChanges = computed(() => cardChanged.value || warroomChanged.value);

const canSubmit = computed(
	() => isLoadedForSelected.value && canConfigure.value && !saving.value && hasChanges.value
);

async function fetchPolicy(wsId: number, expectedScopeGen?: number) {
	const scopeGen = expectedScopeGen ?? props.getScopeGen();
	const seq = ++fetchSeq;
	loading.value = true;
	loadFailed.value = false;
	canConfigure.value = false;
	loadedWorkspaceId.value = null;
	baseline.value = null;
	try {
		const res = await workspaceApi.getImCollabPolicy(wsId);
		if (seq !== fetchSeq || scopeGen !== props.getScopeGen() || props.selectedId !== wsId) {
			return;
		}
		if (res.workspace_id !== undefined && res.workspace_id !== null && Number(res.workspace_id) !== wsId) {
			return;
		}
		if (res.defaults?.im_card_policy) {
			Object.assign(serverDefaults.im_card_policy, {
				...res.defaults.im_card_policy,
				enabled_actions: [...(res.defaults.im_card_policy.enabled_actions || [])],
			});
		}
		if (res.defaults?.warroom_policy) {
			Object.assign(serverDefaults.warroom_policy, { ...res.defaults.warroom_policy });
		}
		const cardSnap = normalizeCardSnapshot(res.im_card_policy);
		const warroomSnap = normalizeWarroomSnapshot(res.warroom_policy);
		applySnapshots(cardSnap, warroomSnap);
		baseline.value = { im_card_policy: cardSnap, warroom_policy: warroomSnap };
		loadedWorkspaceId.value = wsId;
		canConfigure.value = Boolean(res.capabilities?.can_configure);
	} catch {
		if (seq === fetchSeq && scopeGen === props.getScopeGen() && props.selectedId === wsId) {
			loadFailed.value = true;
			applySnapshots(
				{ ...DEFAULT_IM_CARD_POLICY, enabled_actions: [...DEFAULT_IM_CARD_POLICY.enabled_actions] },
				{ ...DEFAULT_WARROOM_POLICY }
			);
		}
	} finally {
		if (seq === fetchSeq) loading.value = false;
	}
}

function resetWorkspaceState() {
	fetchSeq += 1;
	loading.value = false;
	saving.value = false;
	loadFailed.value = false;
	canConfigure.value = false;
	loadedWorkspaceId.value = null;
	baseline.value = null;
	applySnapshots(
		{ ...DEFAULT_IM_CARD_POLICY, enabled_actions: [...DEFAULT_IM_CARD_POLICY.enabled_actions] },
		{ ...DEFAULT_WARROOM_POLICY }
	);
}

function resetDefaults() {
	if (!canConfigure.value || !isLoadedForSelected.value) return;
	applySnapshots(
		normalizeCardSnapshot(serverDefaults.im_card_policy),
		normalizeWarroomSnapshot(serverDefaults.warroom_policy)
	);
}

function retryLoad() {
	if (props.selectedId) {
		void fetchPolicy(props.selectedId, props.getScopeGen());
	}
}

function diffChangedFields<T extends Record<string, any>>(next: T, base: T): Partial<T> {
	const patch: Partial<T> = {};
	for (const key of Object.keys(next) as Array<keyof T>) {
		if (!isEqualJson(next[key], base[key])) {
			patch[key] = Array.isArray(next[key]) ? ([...next[key]] as T[keyof T]) : next[key];
		}
	}
	return patch;
}

async function savePolicy() {
	const targetWsId = props.selectedId;
	const scopeGen = props.getScopeGen();
	if (
		!targetWsId ||
		!canConfigure.value ||
		!isLoadedForSelected.value ||
		saving.value ||
		!baseline.value
	) {
		return;
	}
	const payload: {
		im_card_policy?: Partial<WorkspaceImCardPolicy>;
		warroom_policy?: Partial<WorkspaceWarRoomPolicy>;
	} = {};
	const nextCard = normalizeCardSnapshot(cardForm);
	const nextWarroom = normalizeWarroomSnapshot(warroomForm);
	const cardPatch = diffChangedFields(nextCard, baseline.value.im_card_policy);
	if (Object.keys(cardPatch).length > 0) {
		payload.im_card_policy = cardPatch;
	}
	const warroomPatch = diffChangedFields(nextWarroom, baseline.value.warroom_policy);
	if (!nextWarroom.rename_on_resolve && !String(warroomPatch.resolved_name_prefix || '').trim()) {
		delete warroomPatch.resolved_name_prefix;
	}
	if (Object.keys(warroomPatch).length > 0) {
		payload.warroom_policy = warroomPatch;
	}
	if (!payload.im_card_policy && !payload.warroom_policy) {
		ElMessage.info(t('message.bubu.workspaces.imCollabNoChanges'));
		return;
	}
	saving.value = true;
	try {
		const res = await workspaceApi.updateImCollabPolicy(targetWsId, payload);
		if (props.selectedId !== targetWsId || props.getScopeGen() !== scopeGen) return;
		const cardSnap = normalizeCardSnapshot(res.im_card_policy);
		const warroomSnap = normalizeWarroomSnapshot(res.warroom_policy);
		applySnapshots(cardSnap, warroomSnap);
		baseline.value = { im_card_policy: cardSnap, warroom_policy: warroomSnap };
		ElMessage.success(t('message.bubu.workspaces.imCollabSaved'));
	} finally {
		if (props.getScopeGen() === scopeGen) saving.value = false;
	}
}

defineExpose({ fetchPolicy, resetWorkspaceState });
</script>

<template>
	<div v-loading="loading" class="im-collab-panel">
		<el-divider />
		<el-alert
			v-if="loadFailed"
			type="error"
			:closable="false"
			show-icon
			style="margin-bottom: 14px"
			:title="t('message.bubu.workspaces.imCollabLoadFailed')"
		>
			<template #default>
				<el-button size="small" type="primary" plain style="margin-top: 6px" @click="retryLoad">
					{{ t('message.bubu.workspaces.imCollabRetryBtn') }}
				</el-button>
			</template>
		</el-alert>
		<el-alert
			v-else
			type="info"
			:closable="false"
			show-icon
			style="margin-bottom: 14px"
			:title="t('message.bubu.workspaces.imCollabBanner')"
		/>

		<el-form label-position="top" :disabled="!canConfigure || !isLoadedForSelected">
			<section class="policy-card">
				<div class="policy-card-title">{{ t('message.bubu.workspaces.imCollabCardTitle') }}</div>
				<el-row :gutter="16">
					<el-col :xs="24" :md="12">
						<el-form-item :label="t('message.bubu.workspaces.imCollabShowCmdb')">
							<el-switch v-model="cardForm.show_cmdb_summary" />
							<div class="field-help">{{ t('message.bubu.workspaces.imCollabShowCmdbHelp') }}</div>
						</el-form-item>
					</el-col>
					<el-col :xs="24" :md="12">
						<el-form-item :label="t('message.bubu.workspaces.imCollabShowAi')">
							<el-switch v-model="cardForm.show_ai_summary" />
							<div class="field-help">{{ t('message.bubu.workspaces.imCollabShowAiHelp') }}</div>
						</el-form-item>
					</el-col>
				</el-row>

				<el-row :gutter="16">
					<el-col :xs="24" :md="12">
						<el-form-item :label="t('message.bubu.workspaces.imCollabShowChange')">
							<el-switch v-model="cardForm.show_recent_change" />
							<div class="field-help">{{ t('message.bubu.workspaces.imCollabShowChangeHelp') }}</div>
						</el-form-item>
					</el-col>
					<el-col :xs="24" :md="12">
						<el-form-item :label="t('message.bubu.workspaces.imCollabChangeWindow')">
							<el-input-number
								v-model="cardForm.change_window_minutes"
								:min="1"
								:max="1440"
								:disabled="!cardForm.show_recent_change"
							/>
							<div class="field-help">{{ t('message.bubu.workspaces.imCollabChangeWindowHelp') }}</div>
						</el-form-item>
					</el-col>
				</el-row>

				<el-form-item :label="t('message.bubu.workspaces.imCollabShowWarroomLink')">
					<el-switch v-model="cardForm.show_warroom_link" />
				</el-form-item>

				<el-form-item :label="t('message.bubu.workspaces.imCollabEnabledActions')">
					<el-checkbox-group v-model="cardForm.enabled_actions">
						<el-checkbox v-for="act in cardActionOptions" :key="act.value" :value="act.value">
							{{ act.label }}
						</el-checkbox>
					</el-checkbox-group>
					<div class="field-help">{{ t('message.bubu.workspaces.imCollabEnabledActionsHelp') }}</div>
				</el-form-item>
			</section>

			<section class="policy-card">
				<div class="policy-card-title">{{ t('message.bubu.workspaces.imCollabWarroomTitle') }}</div>
				<el-row :gutter="16">
					<el-col :xs="24" :md="12">
						<el-form-item :label="t('message.bubu.workspaces.imCollabSyncOnReassign')">
							<el-switch v-model="warroomForm.auto_sync_members_on_reassign" />
							<div class="field-help">{{ t('message.bubu.workspaces.imCollabSyncOnReassignHelp') }}</div>
						</el-form-item>
					</el-col>
					<el-col :xs="24" :md="12">
						<el-form-item :label="t('message.bubu.workspaces.imCollabSyncOnEscalate')">
							<el-switch v-model="warroomForm.auto_sync_members_on_escalate" />
							<div class="field-help">{{ t('message.bubu.workspaces.imCollabSyncOnEscalateHelp') }}</div>
						</el-form-item>
					</el-col>
				</el-row>

				<el-row :gutter="16">
					<el-col :xs="24" :md="12">
						<el-form-item :label="t('message.bubu.workspaces.imCollabRenameOnResolve')">
							<el-switch v-model="warroomForm.rename_on_resolve" />
							<div class="field-help">{{ t('message.bubu.workspaces.imCollabRenameOnResolveHelp') }}</div>
						</el-form-item>
					</el-col>
					<el-col :xs="24" :md="12">
						<el-form-item :label="t('message.bubu.workspaces.imCollabResolvedPrefix')">
							<el-input
								v-model="warroomForm.resolved_name_prefix"
								maxlength="32"
								:disabled="!warroomForm.rename_on_resolve"
								:placeholder="t('message.bubu.workspaces.imCollabResolvedPrefixPlaceholder')"
							/>
						</el-form-item>
					</el-col>
				</el-row>

				<el-form-item :label="t('message.bubu.workspaces.imCollabAutoArchiveDays')">
					<el-input-number v-model="warroomForm.auto_archive_after_days" :min="0" :max="90" />
					<div class="field-help">{{ t('message.bubu.workspaces.imCollabAutoArchiveDaysHelp') }}</div>
				</el-form-item>
			</section>
		</el-form>

		<div class="policy-footer">
			<span v-if="!canConfigure" class="policy-hint">
				{{ t('message.bubu.workspaces.policyReadOnlyHint') }}
			</span>
			<div style="display: flex; gap: 8px; margin-left: auto">
				<el-button :disabled="!canConfigure || !isLoadedForSelected" @click="resetDefaults">
					{{ t('message.bubu.workspaces.imCollabResetBtn') }}
				</el-button>
				<el-button type="primary" :loading="saving" :disabled="!canSubmit" @click="savePolicy">
					{{ t('message.bubu.workspaces.imCollabSaveBtn') }}
				</el-button>
			</div>
		</div>
	</div>
</template>

<style scoped lang="scss">
.im-collab-panel {
	display: flex;
	flex-direction: column;
	gap: 4px;
	margin-top: 8px;
}
.policy-card {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 14px 16px 4px;
	margin-bottom: 14px;
	background: var(--ah-surface-subtle, #fafbfc);
}
.policy-card-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	margin-bottom: 12px;
}
.policy-hint {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-left: 10px;
}
.policy-footer {
	display: flex;
	align-items: center;
	justify-content: space-between;
	padding-top: 4px;
}
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	line-height: 1.45;
	margin-top: 4px;
}
</style>
