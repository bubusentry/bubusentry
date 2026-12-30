<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	workspaceApi,
	type AlertHandleActionCode,
	type OrgRoleItem,
	type WorkspaceAlertPolicy,
	type WorkspaceRoleCode,
} from '/@/api/bubusentry/workspace';
import { useWorkspaceStore } from '/@/stores/workspace';
import WorkspaceImCollabPolicyCard from './WorkspaceImCollabPolicyCard.vue';

const props = defineProps<{
	selectedId: number | null;
	getScopeGen: () => number;
	orgRoles: OrgRoleItem[];
	workspaceRoleOptions: Array<{ value: WorkspaceRoleCode; label: string }>;
}>();

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();

const policyLoading = ref(false);
const policySaving = ref(false);
const policyCanConfigure = ref(false);
const policyLoadedWorkspaceId = ref<number | null>(null);
const imCollabRef = ref<InstanceType<typeof WorkspaceImCollabPolicyCard> | null>(null);
let policyFetchSeq = 0;
const policyForm = reactive<WorkspaceAlertPolicy>({
	require_comment_actions: ['process', 'close'],
	min_comment_length: 0,
	comment_exempt_roles: ['owner', 'admin'],
	comment_exempt_rbac_role_ids: [],
	edit_comment_roles: ['owner', 'admin'],
	edit_comment_rbac_role_ids: [],
	allow_author_edit_own_comment: false,
	batch_close_roles: ['owner', 'admin'],
	batch_close_rbac_role_ids: [],
	flapping_enabled: false,
	flapping_window_minutes: 15,
	flapping_threshold: 4,
	flapping_cooldown_minutes: 30,
	flapping_suppress_notifications: true,
});

const handleActionOptions = computed<Array<{ value: AlertHandleActionCode; label: string }>>(() => [
	{ value: 'process', label: t('message.bubu.workspaces.actionProcess') },
	{ value: 'observe', label: t('message.bubu.workspaces.actionObserve') },
	{ value: 'ignore', label: t('message.bubu.workspaces.actionIgnore') },
	{ value: 'close', label: t('message.bubu.workspaces.actionClose') },
	{ value: 'reopen', label: t('message.bubu.workspaces.actionReopen') },
	{ value: 'batch_close', label: t('message.bubu.workspaces.actionBatchClose') },
]);

async function fetchAlertPolicy(wsId: number, expectedScopeGen?: number) {
	const scopeGen = expectedScopeGen ?? props.getScopeGen();
	const seq = ++policyFetchSeq;
	policyLoading.value = true;
	policyCanConfigure.value = false;
	policyLoadedWorkspaceId.value = null;
	const imCollabPromise = imCollabRef.value?.fetchPolicy?.(wsId, scopeGen) ?? Promise.resolve();
	try {
		const res = await workspaceApi.getAlertPolicy(wsId);
		if (seq !== policyFetchSeq || scopeGen !== props.getScopeGen() || props.selectedId !== wsId) {
			return;
		}
		if (res.workspace_id !== undefined && res.workspace_id !== null && Number(res.workspace_id) !== wsId) {
			return;
		}
		const p = res.policy;
		policyForm.require_comment_actions = [...(p.require_comment_actions || [])];
		policyForm.min_comment_length = p.min_comment_length ?? 0;
		policyForm.comment_exempt_roles = [...(p.comment_exempt_roles || [])];
		policyForm.comment_exempt_rbac_role_ids = [...(p.comment_exempt_rbac_role_ids || [])];
		policyForm.edit_comment_roles = [...(p.edit_comment_roles || [])];
		policyForm.edit_comment_rbac_role_ids = [...(p.edit_comment_rbac_role_ids || [])];
		policyForm.allow_author_edit_own_comment = Boolean(p.allow_author_edit_own_comment);
		policyForm.batch_close_roles = [...(p.batch_close_roles || [])];
		policyForm.batch_close_rbac_role_ids = [...(p.batch_close_rbac_role_ids || [])];
		policyForm.flapping_enabled = Boolean(p.flapping_enabled);
		policyForm.flapping_window_minutes = p.flapping_window_minutes ?? 15;
		policyForm.flapping_threshold = p.flapping_threshold ?? 4;
		policyForm.flapping_cooldown_minutes = p.flapping_cooldown_minutes ?? 30;
		policyForm.flapping_suppress_notifications = p.flapping_suppress_notifications ?? true;
		policyLoadedWorkspaceId.value = wsId;
		policyCanConfigure.value = Boolean(res.capabilities?.can_configure);
	} finally {
		if (seq === policyFetchSeq) policyLoading.value = false;
		await imCollabPromise.catch(() => {});
	}
}

function resetWorkspaceState() {
	policyFetchSeq += 1;
	policyLoading.value = false;
	policySaving.value = false;
	policyCanConfigure.value = false;
	policyLoadedWorkspaceId.value = null;
	resetAlertPolicyDefaults();
	imCollabRef.value?.resetWorkspaceState?.();
}

function clearWritableState() {
	resetWorkspaceState();
}

async function saveAlertPolicy() {
	const targetWsId = props.selectedId;
	const scopeGen = props.getScopeGen();
	if (
		!targetWsId ||
		!policyCanConfigure.value ||
		policyLoading.value ||
		policyLoadedWorkspaceId.value !== targetWsId
	) {
		return;
	}
	policySaving.value = true;
	try {
		await workspaceApi.updateAlertPolicy(targetWsId, {
			require_comment_actions: [...policyForm.require_comment_actions],
			min_comment_length: policyForm.min_comment_length,
			comment_exempt_roles: [...policyForm.comment_exempt_roles],
			comment_exempt_rbac_role_ids: [...policyForm.comment_exempt_rbac_role_ids],
			edit_comment_roles: [...policyForm.edit_comment_roles],
			edit_comment_rbac_role_ids: [...policyForm.edit_comment_rbac_role_ids],
			allow_author_edit_own_comment: policyForm.allow_author_edit_own_comment,
			batch_close_roles: [...policyForm.batch_close_roles],
			batch_close_rbac_role_ids: [...policyForm.batch_close_rbac_role_ids],
			flapping_enabled: Boolean(policyForm.flapping_enabled),
			flapping_window_minutes: policyForm.flapping_window_minutes ?? 15,
			flapping_threshold: policyForm.flapping_threshold ?? 4,
			flapping_cooldown_minutes: policyForm.flapping_cooldown_minutes ?? 30,
			flapping_suppress_notifications: Boolean(policyForm.flapping_suppress_notifications),
		});
		if (props.selectedId !== targetWsId || props.getScopeGen() !== scopeGen) return;
		ElMessage.success(t('message.bubu.workspaces.policySaved'));
		await workspaceStore.fetchPermissions();
		if (props.selectedId !== targetWsId || props.getScopeGen() !== scopeGen) return;
		await fetchAlertPolicy(targetWsId, scopeGen);
	} finally {
		if (props.getScopeGen() === scopeGen) policySaving.value = false;
	}
}

function resetAlertPolicyDefaults() {
	policyForm.require_comment_actions = ['process', 'close'];
	policyForm.min_comment_length = 0;
	policyForm.comment_exempt_roles = ['owner', 'admin'];
	policyForm.comment_exempt_rbac_role_ids = [];
	policyForm.edit_comment_roles = ['owner', 'admin'];
	policyForm.edit_comment_rbac_role_ids = [];
	policyForm.allow_author_edit_own_comment = false;
	policyForm.batch_close_roles = ['owner', 'admin'];
	policyForm.batch_close_rbac_role_ids = [];
	policyForm.flapping_enabled = false;
	policyForm.flapping_window_minutes = 15;
	policyForm.flapping_threshold = 4;
	policyForm.flapping_cooldown_minutes = 30;
	policyForm.flapping_suppress_notifications = true;
}

defineExpose({ fetchAlertPolicy, clearWritableState, resetWorkspaceState });
</script>

<template>
	<div v-loading="policyLoading" class="policy-panel">
		<el-alert
			type="info"
			:closable="false"
			show-icon
			style="margin-bottom: 16px"
			:title="t('message.bubu.workspaces.policyBanner')"
		/>

		<el-form label-position="top" :disabled="!policyCanConfigure">
			<section class="policy-card">
				<div class="policy-card-title">{{ t('message.bubu.workspaces.policySection1') }}</div>
				<el-form-item :label="t('message.bubu.workspaces.fieldRequireCommentActions')">
					<el-checkbox-group v-model="policyForm.require_comment_actions">
						<el-checkbox v-for="act in handleActionOptions" :key="act.value" :value="act.value">
							{{ act.label }}
						</el-checkbox>
					</el-checkbox-group>
				</el-form-item>

				<el-form-item :label="t('message.bubu.workspaces.fieldMinCommentLength')">
					<el-input-number v-model="policyForm.min_comment_length" :min="0" :max="500" />
					<div class="field-help">{{ t('message.bubu.workspaces.minCommentLengthHelp') }}</div>
				</el-form-item>

				<el-form-item :label="t('message.bubu.workspaces.fieldCommentExemptRoles')">
					<el-checkbox-group v-model="policyForm.comment_exempt_roles">
						<el-checkbox v-for="r in workspaceRoleOptions" :key="r.value" :value="r.value">
							{{ r.label }}
						</el-checkbox>
					</el-checkbox-group>
				</el-form-item>

				<el-form-item :label="t('message.bubu.workspaces.fieldCommentExemptRbac')">
					<el-select
						v-model="policyForm.comment_exempt_rbac_role_ids"
						multiple
						filterable
						clearable
						style="width: 100%; max-width: 520px"
						:placeholder="t('message.bubu.workspaces.selectRbacRolesPlaceholder')"
					>
						<el-option v-for="r in orgRoles" :key="r.id" :label="`${r.name} [${r.key}]`" :value="r.id" />
					</el-select>
					<div class="field-help">{{ t('message.bubu.workspaces.commentExemptRbacHelp') }}</div>
				</el-form-item>
			</section>

			<section class="policy-card">
				<div class="policy-card-title">{{ t('message.bubu.workspaces.policySection2') }}</div>
				<el-form-item :label="t('message.bubu.workspaces.fieldEditCommentRoles')">
					<el-checkbox-group v-model="policyForm.edit_comment_roles">
						<el-checkbox v-for="r in workspaceRoleOptions" :key="r.value" :value="r.value">
							{{ r.label }}
						</el-checkbox>
					</el-checkbox-group>
				</el-form-item>

				<el-form-item :label="t('message.bubu.workspaces.fieldEditCommentRbac')">
					<el-select
						v-model="policyForm.edit_comment_rbac_role_ids"
						multiple
						filterable
						clearable
						style="width: 100%; max-width: 520px"
						:placeholder="t('message.bubu.workspaces.selectRbacRolesPlaceholder')"
					>
						<el-option v-for="r in orgRoles" :key="r.id" :label="`${r.name} [${r.key}]`" :value="r.id" />
					</el-select>
					<div class="field-help">{{ t('message.bubu.workspaces.editCommentRbacHelp') }}</div>
				</el-form-item>

				<el-form-item :label="t('message.bubu.workspaces.fieldAuthorEditOwn')">
					<el-switch v-model="policyForm.allow_author_edit_own_comment" />
					<div class="field-help">{{ t('message.bubu.workspaces.authorEditOwnHelp') }}</div>
				</el-form-item>
			</section>

			<section class="policy-card">
				<div class="policy-card-title">{{ t('message.bubu.workspaces.policySection3') }}</div>
				<el-form-item :label="t('message.bubu.workspaces.fieldBatchCloseRoles')">
					<el-checkbox-group v-model="policyForm.batch_close_roles">
						<el-checkbox v-for="r in workspaceRoleOptions" :key="r.value" :value="r.value">
							{{ r.label }}
						</el-checkbox>
					</el-checkbox-group>
				</el-form-item>

				<el-form-item :label="t('message.bubu.workspaces.fieldBatchCloseRbac')">
					<el-select
						v-model="policyForm.batch_close_rbac_role_ids"
						multiple
						filterable
						clearable
						style="width: 100%; max-width: 520px"
						:placeholder="t('message.bubu.workspaces.selectRbacRolesPlaceholder')"
					>
						<el-option v-for="r in orgRoles" :key="r.id" :label="`${r.name} [${r.key}]`" :value="r.id" />
					</el-select>
					<div class="field-help">{{ t('message.bubu.workspaces.batchCloseRbacHelp') }}</div>
				</el-form-item>
			</section>

			<section class="policy-card">
				<div class="policy-card-title">{{ t('message.bubu.workspaces.policySection4') }}</div>
				<el-form-item :label="t('message.bubu.workspaces.fieldFlappingEnabled')">
					<el-switch
						v-model="policyForm.flapping_enabled"
						:active-text="t('message.bubu.workspaces.flappingActiveText')"
					/>
				</el-form-item>
				<el-row :gutter="16">
					<el-col :span="8">
						<el-form-item :label="t('message.bubu.workspaces.fieldFlappingWindow')">
							<el-input-number
								v-model="policyForm.flapping_window_minutes"
								:min="1"
								:max="1440"
								:disabled="!policyForm.flapping_enabled"
								style="width: 100%"
							/>
						</el-form-item>
					</el-col>
					<el-col :span="8">
						<el-form-item :label="t('message.bubu.workspaces.fieldFlappingThreshold')">
							<el-input-number
								v-model="policyForm.flapping_threshold"
								:min="2"
								:max="100"
								:disabled="!policyForm.flapping_enabled"
								style="width: 100%"
							/>
						</el-form-item>
					</el-col>
					<el-col :span="8">
						<el-form-item :label="t('message.bubu.workspaces.fieldFlappingCooldown')">
							<el-input-number
								v-model="policyForm.flapping_cooldown_minutes"
								:min="1"
								:max="1440"
								:disabled="!policyForm.flapping_enabled"
								style="width: 100%"
							/>
						</el-form-item>
					</el-col>
				</el-row>
				<el-form-item :label="t('message.bubu.workspaces.fieldFlappingNotify')">
					<el-checkbox
						v-model="policyForm.flapping_suppress_notifications"
						:disabled="!policyForm.flapping_enabled"
					>
						{{ t('message.bubu.workspaces.flappingSuppressLabel') }}
					</el-checkbox>
				</el-form-item>
			</section>
		</el-form>

		<div class="policy-footer">
			<span v-if="!policyCanConfigure" class="policy-hint">
				{{ t('message.bubu.workspaces.policyReadOnlyHint') }}
			</span>
			<div style="display: flex; gap: 8px; margin-left: auto">
				<el-button :disabled="!policyCanConfigure" @click="resetAlertPolicyDefaults">
					{{ t('message.bubu.workspaces.resetPolicyBtn') }}
				</el-button>
				<el-button
					type="primary"
					:loading="policySaving"
					:disabled="!policyCanConfigure"
					@click="saveAlertPolicy"
				>
					{{ t('message.bubu.workspaces.savePolicyBtn') }}
				</el-button>
			</div>
		</div>

		<WorkspaceImCollabPolicyCard
			ref="imCollabRef"
			:selected-id="selectedId"
			:get-scope-gen="getScopeGen"
		/>
	</div>
</template>

<style scoped lang="scss">
.policy-panel {
	display: flex;
	flex-direction: column;
	gap: 4px;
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
	padding-top: 8px;
}
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	line-height: 1.45;
	margin-top: 4px;
}
</style>
