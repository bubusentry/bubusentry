<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { actionItemApi, insightApi, postmortemApi } from '/@/api/bubusentry/insights';
import { incidentApi, type IncidentItem } from '/@/api/bubusentry/incident';
import { notificationApi, type NotificationChannelItem } from '/@/api/bubusentry/oncall';
import MarkdownView from '/@/components/bubusentry/MarkdownView.vue';
import type { SelectableUser } from './postmortemUtils';

const props = defineProps<{
	selectableUsers: SelectableUser[];
	getWorkspaceId?: () => number | null;
	getWorkspaceScopeGen?: () => number;
}>();

const emit = defineEmits<{
	(e: 'generated', pmId: number): void;
	(e: 'policy-saved', channelId: number | null): void;
	(e: 'scanned'): void;
	(e: 'jump-reminder-logs', channelId: number | null): void;
}>();

const { t } = useI18n();

// Generate from incident dialog
const genDialogVisible = ref(false);
const recentIncidents = ref<IncidentItem[]>([]);
const selectedIncidentId = ref<number | null>(null);
const generating = ref(false);

// Markdown Preview Dialog
const mdDialogVisible = ref(false);
const mdFilename = ref('postmortem.md');
const mdContent = ref('');
const mdPreviewMode = ref<'rendered' | 'raw'>('rendered');

// Workspace Reminder & Escalation Policy Dialog
const policyDialogVisible = ref(false);
const policyLoading = ref(false);
const policyLoaded = ref(false);
const policyLoadError = ref('');
const policySaving = ref(false);
const scanningReminders = ref(false);
const channels = ref<NotificationChannelItem[]>([]);
const reminderPolicyForm = reactive({
	action_reminder_enabled: false,
	action_reminder_channel: null as number | null,
	action_default_escalation_chain: [] as number[],
	action_notify_on_assign: false,
	action_remind_before_days: 1,
	high_priorities: ['P0', 'P1'] as string[],
	high_l2_overdue_days: 1,
	high_l3_overdue_days: 3,
	low_digest_interval_days: 3,
	cooldown_hours: 24,
	workdays_only: true,
});

let genSessionSeq = 0;
let mdSessionSeq = 0;
let policySessionSeq = 0;
let policyLoadedSession: number | null = null;
let policyLoadedWsId: number | null = null;
let policyLoadedScopeGen: number | null = null;

function resetReminderPolicyForm() {
	reminderPolicyForm.action_reminder_enabled = false;
	reminderPolicyForm.action_reminder_channel = null;
	reminderPolicyForm.action_default_escalation_chain = [];
	reminderPolicyForm.action_notify_on_assign = false;
	reminderPolicyForm.action_remind_before_days = 1;
	reminderPolicyForm.high_priorities = ['P0', 'P1'];
	reminderPolicyForm.high_l2_overdue_days = 1;
	reminderPolicyForm.high_l3_overdue_days = 3;
	reminderPolicyForm.low_digest_interval_days = 3;
	reminderPolicyForm.cooldown_hours = 24;
	reminderPolicyForm.workdays_only = true;
}

function resetReminderPolicyState() {
	policyLoading.value = false;
	policyLoaded.value = false;
	policyLoadError.value = '';
	policyLoadedSession = null;
	policyLoadedWsId = null;
	policyLoadedScopeGen = null;
	channels.value = [];
	resetReminderPolicyForm();
}

function currentWsId(): number | null {
	return props.getWorkspaceId ? props.getWorkspaceId() : null;
}

function currentScopeGen(): number {
	return props.getWorkspaceScopeGen ? props.getWorkspaceScopeGen() : 0;
}

function isScopeValid(reqWsId: number | null, reqScopeGen: number): boolean {
	return reqWsId === currentWsId() && reqScopeGen === currentScopeGen();
}

watch(
	genDialogVisible,
	(val) => {
		if (!val) {
			genSessionSeq += 1;
			generating.value = false;
			recentIncidents.value = [];
			selectedIncidentId.value = null;
		}
	},
	{ flush: 'sync' }
);

watch(
	mdDialogVisible,
	(val) => {
		if (!val) {
			mdSessionSeq += 1;
		}
	},
	{ flush: 'sync' }
);

watch(
	policyDialogVisible,
	(val) => {
		if (!val) {
			policySessionSeq += 1;
			policySaving.value = false;
			scanningReminders.value = false;
			resetReminderPolicyState();
		}
	},
	{ flush: 'sync' }
);

async function openGenerate() {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = ++genSessionSeq;
	const res = await incidentApi.list({ page: 1, page_size: 50 });
	if (!isScopeValid(reqWsId, reqScopeGen) || mySession !== genSessionSeq) return;
	recentIncidents.value = res.results || [];
	selectedIncidentId.value = recentIncidents.value.find((i) => !i.postmortem_id)?.id ?? recentIncidents.value[0]?.id ?? null;
	genDialogVisible.value = true;
}

async function submitGenerate() {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	if (!selectedIncidentId.value) {
		ElMessage.warning(t('message.bubu.postmortems.selectIncidentRequired'));
		return;
	}
	const reqScopeGen = currentScopeGen();
	const mySession = genSessionSeq;
	const incidentId = selectedIncidentId.value;
	generating.value = true;
	try {
		const pm = await postmortemApi.generate(incidentId, false);
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === genSessionSeq) {
			genDialogVisible.value = false;
			ElMessage.success(t('message.bubu.postmortems.draftGenerated'));
			emit('generated', pm.id);
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === genSessionSeq) {
			generating.value = false;
		}
	}
}

async function openMarkdownPreview(pmId: number) {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = ++mdSessionSeq;
	const res = await postmortemApi.exportMarkdown(pmId);
	if (!isScopeValid(reqWsId, reqScopeGen) || mySession !== mdSessionSeq) return;
	mdFilename.value = res.filename;
	mdContent.value = res.markdown;
	mdDialogVisible.value = true;
}

function downloadMarkdown() {
	const blob = new Blob([mdContent.value], { type: 'text/markdown;charset=utf-8' });
	const url = URL.createObjectURL(blob);
	const a = document.createElement('a');
	a.href = url;
	a.download = mdFilename.value || 'postmortem.md';
	a.click();
	URL.revokeObjectURL(url);
}

async function copyMarkdown() {
	try {
		await navigator.clipboard.writeText(mdContent.value);
		ElMessage.success(t('message.bubu.postmortems.mdCopied'));
	} catch {
		ElMessage.warning(t('message.bubu.postmortems.mdCopyManual'));
	}
}

async function openReminderPolicy() {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = ++policySessionSeq;
	policySaving.value = false;
	scanningReminders.value = false;
	resetReminderPolicyState();
	policyLoading.value = true;
	policyDialogVisible.value = true;
	try {
		const [cfg, chRes] = await Promise.all([
			insightApi.getConfig(),
			notificationApi.listChannels({ page_size: 100 }),
		]);
		if (!isScopeValid(reqWsId, reqScopeGen) || mySession !== policySessionSeq) return;
		channels.value = chRes.results || [];
		reminderPolicyForm.action_reminder_enabled = Boolean(cfg.action_reminder_enabled);
		reminderPolicyForm.action_reminder_channel = cfg.action_reminder_channel ?? null;
		reminderPolicyForm.action_default_escalation_chain = [...(cfg.action_default_escalation_chain || [])];
		reminderPolicyForm.action_notify_on_assign = Boolean(cfg.action_notify_on_assign);
		reminderPolicyForm.action_remind_before_days = cfg.action_remind_before_days ?? 1;
		const pol = cfg.action_overdue_policy || ({} as any);
		reminderPolicyForm.high_priorities = pol.high_priorities?.length ? [...pol.high_priorities] : ['P0', 'P1'];
		reminderPolicyForm.high_l2_overdue_days = pol.high_l2_overdue_days ?? 1;
		reminderPolicyForm.high_l3_overdue_days = pol.high_l3_overdue_days ?? 3;
		reminderPolicyForm.low_digest_interval_days = pol.low_digest_interval_days ?? 3;
		reminderPolicyForm.cooldown_hours = pol.cooldown_hours ?? 24;
		reminderPolicyForm.workdays_only = pol.workdays_only !== false;
		policyLoadedSession = mySession;
		policyLoadedWsId = reqWsId;
		policyLoadedScopeGen = reqScopeGen;
		policyLoaded.value = true;
	} catch (err: any) {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === policySessionSeq) {
			resetReminderPolicyState();
			policyLoadError.value = err?.response?.data?.detail || t('message.bubu.postmortems.policyLoadFailed');
			ElMessage.warning(policyLoadError.value);
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === policySessionSeq) {
			policyLoading.value = false;
		}
	}
}

async function saveReminderPolicy() {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = policySessionSeq;
	if (
		!policyLoaded.value ||
		policyLoading.value ||
		Boolean(policyLoadError.value) ||
		policyLoadedSession !== mySession ||
		policyLoadedWsId !== reqWsId ||
		policyLoadedScopeGen !== reqScopeGen
	) {
		return;
	}
	const channelId = reminderPolicyForm.action_reminder_channel;
	policySaving.value = true;
	try {
		await insightApi.updateConfig({
			action_reminder_enabled: reminderPolicyForm.action_reminder_enabled,
			action_reminder_channel: channelId,
			action_default_escalation_chain: reminderPolicyForm.action_default_escalation_chain,
			action_notify_on_assign: reminderPolicyForm.action_notify_on_assign,
			action_remind_before_days: reminderPolicyForm.action_remind_before_days,
			action_overdue_policy: {
				high_priorities: reminderPolicyForm.high_priorities,
				high_l2_overdue_days: reminderPolicyForm.high_l2_overdue_days,
				high_l3_overdue_days: reminderPolicyForm.high_l3_overdue_days,
				low_digest_interval_days: reminderPolicyForm.low_digest_interval_days,
				cooldown_hours: reminderPolicyForm.cooldown_hours,
				workdays_only: reminderPolicyForm.workdays_only,
			},
		});
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === policySessionSeq) {
			ElMessage.success(t('message.bubu.postmortems.policySaved'));
			policyDialogVisible.value = false;
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			emit('policy-saved', channelId);
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === policySessionSeq) {
			policySaving.value = false;
		}
	}
}

async function triggerScanRemindersNow() {
	const reqWsId = currentWsId();
	if (props.getWorkspaceId && !reqWsId) return;
	const reqScopeGen = currentScopeGen();
	const mySession = policySessionSeq;
	scanningReminders.value = true;
	try {
		const res = await actionItemApi.runReminders();
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === policySessionSeq) {
			ElMessage.success(t('message.bubu.postmortems.scanCompleted', { checked: res.checked, sent: res.sent }));
		}
		if (isScopeValid(reqWsId, reqScopeGen)) {
			emit('scanned');
		}
	} finally {
		if (isScopeValid(reqWsId, reqScopeGen) && mySession === policySessionSeq) {
			scanningReminders.value = false;
		}
	}
}

function handleViewAuditLogs() {
	const channelId =
		policyLoaded.value && !policyLoading.value && !policyLoadError.value
			? reminderPolicyForm.action_reminder_channel
			: null;
	policyDialogVisible.value = false;
	emit('jump-reminder-logs', channelId);
}

function closeAll() {
	genSessionSeq += 1;
	mdSessionSeq += 1;
	policySessionSeq += 1;
	generating.value = false;
	policySaving.value = false;
	scanningReminders.value = false;
	recentIncidents.value = [];
	selectedIncidentId.value = null;
	mdFilename.value = 'postmortem.md';
	mdContent.value = '';
	resetReminderPolicyState();
	genDialogVisible.value = false;
	mdDialogVisible.value = false;
	policyDialogVisible.value = false;
}

defineExpose({ openGenerate, openMarkdownPreview, openReminderPolicy, closeAll });
</script>

<template>
	<!-- Generate from Incident Dialog -->
	<el-dialog v-model="genDialogVisible" :title="t('message.bubu.postmortems.genDialogTitle')" width="540px">
		<el-form label-position="top">
			<el-form-item :label="t('message.bubu.postmortems.genSelectIncidentLabel')" required>
				<el-select v-model="selectedIncidentId" filterable style="width: 100%">
					<el-option
						v-for="inc in recentIncidents"
						:key="inc.id"
						:label="`${inc.incident_no} [${inc.severity}] ${inc.title}${inc.postmortem_id ? t('message.bubu.postmortems.hasPostmortemSuffix') : ''}`"
						:value="inc.id"
					/>
				</el-select>
				<div class="field-help">{{ t('message.bubu.postmortems.genSelectIncidentHelp') }}</div>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="genDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="generating" @click="submitGenerate">
				{{ t('message.bubu.postmortems.genSubmitBtn') }}
			</el-button>
		</template>
	</el-dialog>

	<!-- Markdown Export Preview Dialog -->
	<el-dialog v-model="mdDialogVisible" :title="t('message.bubu.postmortems.mdDialogTitle', { filename: mdFilename })" width="800px">
		<div style="display: flex; justify-content: flex-end; margin-bottom: 10px">
			<el-radio-group v-model="mdPreviewMode" size="small">
				<el-radio-button value="rendered">{{ t('message.bubu.postmortems.mdModeRendered') }}</el-radio-button>
				<el-radio-button value="raw">{{ t('message.bubu.postmortems.mdModeRaw') }}</el-radio-button>
			</el-radio-group>
		</div>
		<div v-if="mdPreviewMode === 'rendered'" class="md-rendered-box">
			<MarkdownView :content="mdContent" />
		</div>
		<pre v-else class="md-preview">{{ mdContent }}</pre>
		<template #footer>
			<el-button @click="copyMarkdown">{{ t('message.bubu.postmortems.copyMarkdownBtn') }}</el-button>
			<el-button type="primary" @click="downloadMarkdown">{{ t('message.bubu.postmortems.downloadMarkdownBtn') }}</el-button>
		</template>
	</el-dialog>

	<!-- Workspace Reminder & Escalation Policy Dialog -->
	<el-dialog v-model="policyDialogVisible" :title="t('message.bubu.postmortems.policyDialogTitle')" width="660px">
		<div v-loading="policyLoading">
			<el-alert
				v-if="policyLoadError"
				type="error"
				:closable="false"
				:title="policyLoadError"
				style="margin-bottom: 12px"
			>
				<template #default>
					<el-button size="small" type="primary" plain style="margin-top: 6px" @click="openReminderPolicy">
						{{ t('message.bubu.postmortems.retryLoadBtn') }}
					</el-button>
				</template>
			</el-alert>
			<el-form label-width="195px" :disabled="!policyLoaded || policyLoading || Boolean(policyLoadError)">
			<el-form-item :label="t('message.bubu.postmortems.fieldAutoRemindEnabled')">
				<el-switch v-model="reminderPolicyForm.action_reminder_enabled" />
				<span class="muted" style="margin-left: 10px; font-size: 12px">
					{{ t('message.bubu.postmortems.autoRemindDefaultHint') }}
				</span>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldRemindChannel')">
				<el-select
					v-model="reminderPolicyForm.action_reminder_channel"
					clearable
					filterable
					style="width: 100%"
					:placeholder="t('message.bubu.postmortems.remindChannelPlaceholder')"
				>
					<el-option v-for="ch in channels" :key="ch.id" :label="`${ch.name} (${ch.channel_type})`" :value="ch.id" />
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldDefaultChain')">
				<el-select
					v-model="reminderPolicyForm.action_default_escalation_chain"
					multiple
					clearable
					filterable
					style="width: 100%"
					:placeholder="t('message.bubu.postmortems.defaultChainPlaceholder')"
				>
					<el-option
						v-for="u in selectableUsers"
						:key="u.id"
						:label="u.dept_name ? `${u.name || u.username} (${u.dept_name})` : `${u.name || u.username} (${u.username})`"
						:value="u.id"
					/>
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldNotifyOnAssign')">
				<el-switch v-model="reminderPolicyForm.action_notify_on_assign" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldRemindBeforeDays')">
				<el-input-number v-model="reminderPolicyForm.action_remind_before_days" :min="0" :max="14" />
				<span class="muted" style="margin-left: 8px; font-size: 12px">
					{{ t('message.bubu.postmortems.remindBeforeDaysUnit') }}
				</span>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldHighPriorities')">
				<el-checkbox-group v-model="reminderPolicyForm.high_priorities">
					<el-checkbox value="P0">P0</el-checkbox>
					<el-checkbox value="P1">P1</el-checkbox>
					<el-checkbox value="P2">P2</el-checkbox>
					<el-checkbox value="P3">P3</el-checkbox>
				</el-checkbox-group>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldHighOverdueEscalation')">
				<span>{{ t('message.bubu.postmortems.overduePrefix') }}</span>
				<el-input-number v-model="reminderPolicyForm.high_l2_overdue_days" :min="1" :max="30" size="small" style="width: 90px; margin: 0 6px" />
				<span>{{ t('message.bubu.postmortems.overdueL2Mid') }}</span>
				<el-input-number v-model="reminderPolicyForm.high_l3_overdue_days" :min="1" :max="60" size="small" style="width: 90px; margin: 0 6px" />
				<span>{{ t('message.bubu.postmortems.overdueL3Suffix') }}</span>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldLowDigestInterval')">
				<el-input-number v-model="reminderPolicyForm.low_digest_interval_days" :min="1" :max="30" size="small" />
				<span class="muted" style="margin-left: 8px; font-size: 12px">
					{{ t('message.bubu.postmortems.lowDigestUnit') }}
				</span>
			</el-form-item>
			<el-form-item :label="t('message.bubu.postmortems.fieldCooldownWorkdays')">
				<el-input-number v-model="reminderPolicyForm.cooldown_hours" :min="1" :max="168" size="small" style="width: 100px" />
				<span class="muted" style="margin: 0 12px 0 6px; font-size: 12px">
					{{ t('message.bubu.postmortems.cooldownHoursUnit') }}
				</span>
				<el-checkbox v-model="reminderPolicyForm.workdays_only">
					{{ t('message.bubu.postmortems.workdaysOnlyCheck') }}
				</el-checkbox>
			</el-form-item>
			</el-form>
		</div>
		<template #footer>
			<div style="display: flex; align-items: center; width: 100%; gap: 8px">
				<el-button plain :loading="scanningReminders" @click="triggerScanRemindersNow">
					{{ t('message.bubu.postmortems.scanNowBtn') }}
				</el-button>
				<el-button type="primary" link @click="handleViewAuditLogs">
					{{ t('message.bubu.postmortems.viewAuditLogsBtn') }}
				</el-button>
				<span style="flex: 1" />
				<el-button @click="policyDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button
					type="primary"
					:loading="policySaving"
					:disabled="!policyLoaded || policyLoading || Boolean(policyLoadError)"
					@click="saveReminderPolicy"
				>
					{{ t('message.bubu.postmortems.savePolicyBtn') }}
				</el-button>
			</div>
		</template>
	</el-dialog>
</template>

<style scoped>
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.5;
	color: var(--ah-ink-muted, #64748b);
}
.muted {
	color: #94a3b8;
}
.md-rendered-box {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 16px 20px;
	max-height: 62vh;
	overflow: auto;
}
.md-preview {
	background: #0f172a;
	color: #e2e8f0;
	padding: 16px;
	border-radius: 8px;
	max-height: 62vh;
	overflow: auto;
	font-size: 12.5px;
	line-height: 1.6;
	white-space: pre-wrap;
	word-break: break-word;
	margin: 0;
}
</style>
