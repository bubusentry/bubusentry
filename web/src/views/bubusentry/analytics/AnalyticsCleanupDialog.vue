<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { analyticsApi } from '/@/api/bubusentry/analytics';
import { workspaceApi } from '/@/api/bubusentry/workspace';

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
}>();

const emit = defineEmits<{
	(e: 'cleaned'): void;
}>();

const { t } = useI18n();

function createDefaultCleanupForm() {
	return {
		include_raw_events: true,
		raw_event_days: 30,
		include_notification_logs: false,
		notification_log_days: 90,
		include_closed_alerts: false,
		closed_alert_days: 180,
	};
}

function createDefaultRetentionForm() {
	return {
		enabled: false,
		enable_raw_events: false,
		raw_event_days: 30,
		enable_notification_logs: false,
		notification_log_days: 90,
		enable_closed_alerts: false,
		closed_alert_days: 180,
		last_cleanup: null as null | {
			mode: string;
			actor: string;
			executed_at: string;
			raw_events_deleted: number;
			notification_logs_deleted: number;
			closed_alerts_deleted: number;
		},
	};
}

const visible = ref(false);
const cleanupTab = ref<'manual' | 'schedule'>('manual');
const cleanupRunning = ref(false);
const cleanupPreviewLoading = ref(false);
const cleanupPreview = ref<{
	raw_events_candidates: number;
	notification_logs_candidates: number;
	closed_alerts_candidates: number;
	cutoffs: {
		raw_events_before: string | null;
		notification_logs_before: string | null;
		closed_alerts_before: string | null;
	};
} | null>(null);
const cleanupForm = reactive(createDefaultCleanupForm());
const retentionLoading = ref(false);
const retentionSaving = ref(false);
const retentionForm = reactive(createDefaultRetentionForm());

let sessionSeq = 0;

function isSessionValid(reqWsId: number | null, reqScopeGen: number, mySession: number): boolean {
	return (
		reqWsId !== null &&
		reqWsId === props.getWorkspaceId() &&
		reqScopeGen === props.getWorkspaceScopeGen() &&
		mySession === sessionSeq
	);
}

function invalidateSession() {
	sessionSeq += 1;
	cleanupRunning.value = false;
	cleanupPreviewLoading.value = false;
	retentionLoading.value = false;
	retentionSaving.value = false;
}

watch(
	visible,
	(val) => {
		if (!val) {
			invalidateSession();
		}
	},
	{ flush: 'sync' }
);

function resetWorkspaceState() {
	visible.value = false;
	invalidateSession();
	cleanupTab.value = 'manual';
	cleanupPreview.value = null;
	Object.assign(cleanupForm, createDefaultCleanupForm());
	Object.assign(retentionForm, createDefaultRetentionForm());
}

function buildManualCleanupPayload(): Record<string, number> {
	const payload: Record<string, number> = {};
	if (cleanupForm.include_raw_events) payload.raw_event_days = Math.trunc(cleanupForm.raw_event_days);
	if (cleanupForm.include_notification_logs) payload.notification_log_days = Math.trunc(cleanupForm.notification_log_days);
	if (cleanupForm.include_closed_alerts) payload.closed_alert_days = Math.trunc(cleanupForm.closed_alert_days);
	return payload;
}

async function open() {
	if (!props.getWorkspaceId()) return;
	invalidateSession();
	cleanupPreview.value = null;
	Object.assign(retentionForm, createDefaultRetentionForm());
	visible.value = true;
	await loadRetentionPolicy();
}

function close() {
	visible.value = false;
}

async function loadRetentionPolicy() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = sessionSeq;
	retentionLoading.value = true;
	try {
		const res = await workspaceApi.getAlertPolicy(reqWsId);
		if (!isSessionValid(reqWsId, reqScopeGen, mySession)) return;
		const ret = (res?.policy as any)?.retention || {};
		retentionForm.enabled = ret.enabled === true;
		retentionForm.enable_raw_events = typeof ret.raw_event_days === 'number';
		retentionForm.raw_event_days = typeof ret.raw_event_days === 'number' ? ret.raw_event_days : 30;
		retentionForm.enable_notification_logs = typeof ret.notification_log_days === 'number';
		retentionForm.notification_log_days = typeof ret.notification_log_days === 'number' ? ret.notification_log_days : 90;
		retentionForm.enable_closed_alerts = typeof ret.closed_alert_days === 'number';
		retentionForm.closed_alert_days = typeof ret.closed_alert_days === 'number' ? ret.closed_alert_days : 180;
		retentionForm.last_cleanup = ret.last_cleanup || null;
	} finally {
		if (isSessionValid(reqWsId, reqScopeGen, mySession)) {
			retentionLoading.value = false;
		}
	}
}

async function previewCleanup() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const payload = buildManualCleanupPayload();
	if (Object.keys(payload).length === 0) {
		ElMessage.warning(t('message.bubu.analytics.msgSelectCleanupType'));
		return;
	}
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = sessionSeq;
	cleanupPreviewLoading.value = true;
	try {
		const res = await analyticsApi.runCleanup({ ...payload, dry_run: true });
		if (!isSessionValid(reqWsId, reqScopeGen, mySession)) return;
		cleanupPreview.value = {
			raw_events_candidates: res.raw_events_candidates || 0,
			notification_logs_candidates: res.notification_logs_candidates || 0,
			closed_alerts_candidates: res.closed_alerts_candidates || 0,
			cutoffs: res.cutoffs || {
				raw_events_before: null,
				notification_logs_before: null,
				closed_alerts_before: null,
			},
		};
	} finally {
		if (isSessionValid(reqWsId, reqScopeGen, mySession)) {
			cleanupPreviewLoading.value = false;
		}
	}
}

async function submitCleanup() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const payload = buildManualCleanupPayload();
	if (Object.keys(payload).length === 0) {
		ElMessage.warning(t('message.bubu.analytics.msgSelectCleanupType'));
		return;
	}
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = sessionSeq;
	cleanupRunning.value = true;
	try {
		const res = await analyticsApi.runCleanup({ ...payload, dry_run: false });
		ElMessage.success(
			t('message.bubu.analytics.msgCleanupDone', {
				raw: res.raw_events_deleted,
				logs: res.notification_logs_deleted,
				alerts: res.closed_alerts_deleted,
			})
		);
		if (reqWsId === props.getWorkspaceId() && reqScopeGen === props.getWorkspaceScopeGen()) {
			if (mySession === sessionSeq) {
				cleanupPreview.value = null;
				await loadRetentionPolicy();
			}
			emit('cleaned');
		}
	} finally {
		if (isSessionValid(reqWsId, reqScopeGen, mySession)) {
			cleanupRunning.value = false;
		}
	}
}

async function saveRetentionPolicy() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = sessionSeq;
	const enabled = Boolean(retentionForm.enabled);
	retentionSaving.value = true;
	try {
		await workspaceApi.updateAlertPolicy(reqWsId, {
			retention: {
				enabled,
				raw_event_days: retentionForm.enable_raw_events ? Math.trunc(retentionForm.raw_event_days) : null,
				notification_log_days: retentionForm.enable_notification_logs
					? Math.trunc(retentionForm.notification_log_days)
					: null,
				closed_alert_days: retentionForm.enable_closed_alerts ? Math.trunc(retentionForm.closed_alert_days) : null,
			},
		} as any);
		if (!isSessionValid(reqWsId, reqScopeGen, mySession)) return;
		ElMessage.success(
			enabled
				? t('message.bubu.analytics.msgRetentionEnabled')
				: t('message.bubu.analytics.msgRetentionDisabled')
		);
		await loadRetentionPolicy();
	} finally {
		if (isSessionValid(reqWsId, reqScopeGen, mySession)) {
			retentionSaving.value = false;
		}
	}
}

defineExpose({ open, close, resetWorkspaceState });
</script>

<template>
	<el-dialog v-model="visible" :title="t('message.bubu.analytics.cleanupDialogTitle')" width="580px">
		<el-tabs v-model="cleanupTab">
			<el-tab-pane :label="t('message.bubu.analytics.cleanupTabManual')" name="manual">
				<el-form label-width="155px">
					<el-form-item :label="t('message.bubu.analytics.cleanRawEvents')">
						<div class="cleanup-row">
							<el-checkbox v-model="cleanupForm.include_raw_events">{{ t('message.bubu.domain.actions.enable') }}</el-checkbox>
							<el-input-number
								v-model="cleanupForm.raw_event_days"
								:disabled="!cleanupForm.include_raw_events"
								:min="1"
								:max="3650"
								:precision="0"
								:step="1"
							/>
							<span class="dialog-desc">{{ t('message.bubu.analytics.daysAgoUnit') }}</span>
						</div>
					</el-form-item>
					<el-form-item :label="t('message.bubu.analytics.cleanNotificationLogs')">
						<div class="cleanup-row">
							<el-checkbox v-model="cleanupForm.include_notification_logs">{{ t('message.bubu.domain.actions.enable') }}</el-checkbox>
							<el-input-number
								v-model="cleanupForm.notification_log_days"
								:disabled="!cleanupForm.include_notification_logs"
								:min="1"
								:max="3650"
								:precision="0"
								:step="1"
							/>
							<span class="dialog-desc">{{ t('message.bubu.analytics.daysAgoUnit') }}</span>
						</div>
					</el-form-item>
					<el-form-item :label="t('message.bubu.analytics.cleanClosedAlerts')">
						<div class="cleanup-row">
							<el-checkbox v-model="cleanupForm.include_closed_alerts">{{ t('message.bubu.domain.actions.enable') }}</el-checkbox>
							<el-input-number
								v-model="cleanupForm.closed_alert_days"
								:disabled="!cleanupForm.include_closed_alerts"
								:min="1"
								:max="3650"
								:precision="0"
								:step="1"
							/>
							<span class="dialog-desc">{{ t('message.bubu.analytics.daysAgoUnit') }}</span>
						</div>
					</el-form-item>
				</el-form>
				<el-alert
					v-if="cleanupPreview"
					type="warning"
					:closable="false"
					show-icon
					style="margin-top: 8px"
					:title="
						t('message.bubu.analytics.cleanupPreviewTitle', {
							raw: cleanupPreview.raw_events_candidates,
							logs: cleanupPreview.notification_logs_candidates,
							alerts: cleanupPreview.closed_alerts_candidates,
						})
					"
				>
					<template #default>
						<div class="dialog-desc" style="margin-top: 4px">
							<div v-if="cleanupPreview.cutoffs.raw_events_before">
								{{ t('message.bubu.analytics.cutoffRawEvents', { cutoff: cleanupPreview.cutoffs.raw_events_before }) }}
							</div>
							<div v-if="cleanupPreview.cutoffs.notification_logs_before">
								{{ t('message.bubu.analytics.cutoffNotificationLogs', { cutoff: cleanupPreview.cutoffs.notification_logs_before }) }}
							</div>
							<div v-if="cleanupPreview.cutoffs.closed_alerts_before">
								{{ t('message.bubu.analytics.cutoffClosedAlerts', { cutoff: cleanupPreview.cutoffs.closed_alerts_before }) }}
							</div>
						</div>
					</template>
				</el-alert>
				<p class="dialog-desc" style="margin-top: 8px">
					{{ t('message.bubu.analytics.cleanupManualHint') }}
				</p>
			</el-tab-pane>

			<el-tab-pane :label="t('message.bubu.analytics.cleanupTabSchedule')" name="schedule">
				<div v-loading="retentionLoading">
					<el-form label-width="155px">
						<el-form-item :label="t('message.bubu.analytics.retentionEnableLabel')">
							<el-switch
								v-model="retentionForm.enabled"
								:active-text="t('message.bubu.analytics.retentionActiveText')"
								:inactive-text="t('message.bubu.analytics.retentionInactiveText')"
							/>
						</el-form-item>
						<el-form-item :label="t('message.bubu.analytics.retentionRawEvents')">
							<div class="cleanup-row">
								<el-checkbox v-model="retentionForm.enable_raw_events" :disabled="!retentionForm.enabled">
									{{ t('message.bubu.domain.actions.enable') }}
								</el-checkbox>
								<el-input-number
									v-model="retentionForm.raw_event_days"
									:disabled="!retentionForm.enabled || !retentionForm.enable_raw_events"
									:min="1"
									:max="3650"
									:precision="0"
								/>
								<span class="dialog-desc">{{ t('message.bubu.analytics.retentionDaysForeverHint') }}</span>
							</div>
						</el-form-item>
						<el-form-item :label="t('message.bubu.analytics.retentionNotificationLogs')">
							<div class="cleanup-row">
								<el-checkbox v-model="retentionForm.enable_notification_logs" :disabled="!retentionForm.enabled">
									{{ t('message.bubu.domain.actions.enable') }}
								</el-checkbox>
								<el-input-number
									v-model="retentionForm.notification_log_days"
									:disabled="!retentionForm.enabled || !retentionForm.enable_notification_logs"
									:min="1"
									:max="3650"
									:precision="0"
								/>
								<span class="dialog-desc">{{ t('message.bubu.analytics.retentionDaysUnit') }}</span>
							</div>
						</el-form-item>
						<el-form-item :label="t('message.bubu.analytics.retentionClosedAlerts')">
							<div class="cleanup-row">
								<el-checkbox v-model="retentionForm.enable_closed_alerts" :disabled="!retentionForm.enabled">
									{{ t('message.bubu.domain.actions.enable') }}
								</el-checkbox>
								<el-input-number
									v-model="retentionForm.closed_alert_days"
									:disabled="!retentionForm.enabled || !retentionForm.enable_closed_alerts"
									:min="1"
									:max="3650"
									:precision="0"
								/>
								<span class="dialog-desc">{{ t('message.bubu.analytics.retentionDaysUnit') }}</span>
							</div>
						</el-form-item>
					</el-form>
					<el-alert
						v-if="retentionForm.last_cleanup"
						type="info"
						:closable="false"
						style="margin-top: 8px"
						:title="
							t('message.bubu.analytics.lastCleanupTitle', {
								mode:
									retentionForm.last_cleanup.mode === 'scheduled'
										? t('message.bubu.analytics.cleanupModeScheduled')
										: t('message.bubu.analytics.cleanupModeManual'),
								time: retentionForm.last_cleanup.executed_at,
							})
						"
					>
						<template #default>
							{{
								t('message.bubu.analytics.lastCleanupSummary', {
									raw: retentionForm.last_cleanup.raw_events_deleted,
									logs: retentionForm.last_cleanup.notification_logs_deleted,
									alerts: retentionForm.last_cleanup.closed_alerts_deleted,
								})
							}}
						</template>
					</el-alert>
				</div>
			</el-tab-pane>
		</el-tabs>
		<template #footer>
			<template v-if="cleanupTab === 'manual'">
				<el-button @click="close">{{ t('message.bubu.domain.actions.close') }}</el-button>
				<el-button :loading="cleanupPreviewLoading" @click="previewCleanup">
					{{ t('message.bubu.analytics.previewCleanupBtn') }}
				</el-button>
				<el-button type="warning" :loading="cleanupRunning" @click="submitCleanup">
					{{ t('message.bubu.analytics.confirmCleanupBtn') }}
				</el-button>
			</template>
			<template v-else>
				<el-button @click="close">{{ t('message.bubu.domain.actions.close') }}</el-button>
				<el-button type="primary" :loading="retentionSaving" @click="saveRetentionPolicy">
					{{ t('message.bubu.analytics.saveRetentionBtn') }}
				</el-button>
			</template>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.cleanup-row {
	display: flex;
	align-items: center;
	gap: 10px;
}
.dialog-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #6b7280);
}
</style>
