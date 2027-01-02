import { computed, reactive, ref, type ComputedRef, type Ref } from 'vue';
import type { Router } from 'vue-router';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	alertApi,
	silenceApi,
	type AlertActionLogItem,
	type AlertItem,
	type LabelFacetItem,
} from '/@/api/bubusentry/alert';
import { enrichmentApi } from '/@/api/bubusentry/enrichment';
import { incidentApi, type IncidentItem } from '/@/api/bubusentry/incident';
import type { AlertHandleActionCode, WorkspaceAlertCapabilities } from '/@/api/bubusentry/workspace';
import { highestSeverityOf } from './useAlertFormatters';

export function resolveAlertShortcutTargetIds(opts: {
	canHandle: boolean;
	detailDrawerVisible: boolean;
	selectedAlert: { id: number; handling_status?: string | null } | null;
	checkedAlertIds: number[];
	alerts: Array<{ id: number; handling_status?: string | null }>;
}): number[] {
	if (!opts.canHandle) return [];
	if (opts.detailDrawerVisible && opts.selectedAlert) {
		return opts.selectedAlert.handling_status !== 'closed' ? [opts.selectedAlert.id] : [];
	}
	if (!opts.detailDrawerVisible && opts.checkedAlertIds.length > 0) {
		const statusById = new Map(opts.alerts.map((a) => [a.id, a.handling_status]));
		return Array.from(new Set(opts.checkedAlertIds)).filter((id) => statusById.get(id) !== 'closed');
	}
	return [];
}

export function useAlertActions(deps: {
	t: (key: string, params?: Record<string, any>) => string;
	router: Router;
	caps: ComputedRef<WorkspaceAlertCapabilities>;
	alerts: Ref<AlertItem[]>;
	selectedAlert: Ref<AlertItem | null>;
	detailDrawerVisible: Ref<boolean>;
	checkedAlertIds: Ref<number[]>;
	actionLogs: Ref<AlertActionLogItem[]>;
	selectedLabels: Ref<string[]>;
	hostFilter: Ref<string>;
	searchText: Ref<string>;
	selectedSeverities: Ref<string[]>;
	selectedIntegrationIds: Ref<number[]>;
	timeField: Ref<'last_fired_at' | 'first_fired_at'>;
	timeRange: Ref<[Date, Date] | null>;
	isCommentRequired: (action: AlertHandleActionCode) => boolean;
	canEditActionLog: (row: AlertActionLogItem) => boolean;
	getHandlingStatusLabel: (status?: string | null) => string;
	getActionDialogTitle: (action: string) => string;
	fetchAlerts: (append?: boolean) => Promise<void>;
	fetchFacets: () => Promise<void>;
	loadAlertDetailTabs: (alertId: number) => Promise<void>;
	scheduleFacetsRefresh: () => void;
}) {
	const {
		t,
		router,
		caps,
		alerts,
		selectedAlert,
		detailDrawerVisible,
		checkedAlertIds,
		actionLogs,
		selectedLabels,
		hostFilter,
		searchText,
		selectedSeverities,
		selectedIntegrationIds,
		timeField,
		timeRange,
		isCommentRequired,
		canEditActionLog,
		getHandlingStatusLabel,
		getActionDialogTitle,
		fetchAlerts,
		fetchFacets,
		loadAlertDetailTabs,
		scheduleFacetsRefresh,
	} = deps;

	const handleDialogVisible = ref(false);
	const handleSubmitting = ref(false);
	const handleTargetIds = ref<number[]>([]);
	const handleForm = reactive({
		action: 'process' as 'process' | 'observe' | 'ignore' | 'close' | 'reopen',
		comment: '',
	});

	const handleDialogTitle = computed(() => {
		const base = getActionDialogTitle(handleForm.action);
		const count = handleTargetIds.value.length;
		return count > 1 ? t('message.bubu.alerts.handleDialog.batchTitle', { action: base, count }) : base;
	});

	const editLogDialogVisible = ref(false);
	const editingLog = ref<AlertActionLogItem | null>(null);
	const editLogComment = ref('');
	const editLogSaving = ref(false);

	const quickSilenceVisible = ref(false);
	const quickSilenceForm = reactive({ durationHours: 2, reason: '' });

	const addLabelVisible = ref(false);
	const addLabelForm = reactive({ key: '', value: '' });

	const attachIncidentVisible = ref(false);
	const openIncidents = ref<IncidentItem[]>([]);
	const attachTargetIncidentId = ref<number | null>(null);
	const attachAlertIds = ref<number[]>([]);
	const attachContextLabel = ref('');
	const attachingIncident = ref(false);

	const mergeIncidentVisible = ref(false);
	const mergeIncidentSaving = ref(false);
	const mergeIncidentAlertIds = ref<number[]>([]);
	const mergeIncidentForm = reactive({ title: '', severity: 'P1', description: '' });
	const escalating = ref(false);

	function resolveHandleTargetIds(explicitTargetIds?: number[]): number[] {
		if (Array.isArray(explicitTargetIds) && explicitTargetIds.length > 0) {
			return Array.from(new Set(explicitTargetIds));
		}
		if (checkedAlertIds.value.length > 0) {
			return Array.from(new Set(checkedAlertIds.value));
		}
		return selectedAlert.value ? [selectedAlert.value.id] : [];
	}

	function openHandleDialog(
		action: 'process' | 'observe' | 'ignore' | 'close' | 'reopen',
		explicitTargetIds?: number[]
	) {
		if (!caps.value.can_handle) {
			ElMessage.warning(t('message.bubu.alerts.messages.readonlyNoHandle'));
			return;
		}
		const targetIds = resolveHandleTargetIds(explicitTargetIds);
		if (targetIds.length === 0) return;

		handleTargetIds.value = targetIds;
		if (targetIds.length === 1) {
			if (action === 'observe' && !isCommentRequired('observe')) {
				submitHandle('observe', t('message.bubu.alerts.handleDialog.defaultObserveComment'), targetIds);
				return;
			}
			if (action === 'reopen' && !isCommentRequired('reopen')) {
				submitHandle('reopen', t('message.bubu.alerts.handleDialog.defaultReopenComment'), targetIds);
				return;
			}
		}
		handleForm.action = action;
		handleForm.comment = '';
		handleDialogVisible.value = true;
	}

	async function submitHandle(
		action: 'process' | 'observe' | 'ignore' | 'close' | 'reopen' = handleForm.action,
		comment: string = handleForm.comment,
		explicitTargetIds?: number[]
	) {
		const targetIds =
			Array.isArray(explicitTargetIds) && explicitTargetIds.length > 0
				? explicitTargetIds
				: handleTargetIds.value.length > 0
					? handleTargetIds.value
					: resolveHandleTargetIds();
		if (targetIds.length === 0) return;

		const trimmed = (comment || '').trim();
		if (isCommentRequired(action)) {
			const minLen = caps.value.min_comment_length || 0;
			if (!trimmed) {
				ElMessage.warning(t('message.bubu.alerts.messages.commentRequired'));
				return;
			}
			if (minLen > 0 && trimmed.length < minLen) {
				ElMessage.warning(t('message.bubu.alerts.messages.commentMinLength', { min: minLen }));
				return;
			}
		}

		handleSubmitting.value = true;
		try {
			if (targetIds.length > 1) {
				const res = await alertApi.batchHandle({ alert_ids: targetIds, action, comment: trimmed });
				handleDialogVisible.value = false;
				handleTargetIds.value = [];
				checkedAlertIds.value = checkedAlertIds.value.filter((id) => !res.alert_ids.includes(id));

				const updatedMap = new Map(res.alerts.map((a) => [a.id, a]));
				if (selectedAlert.value && updatedMap.has(selectedAlert.value.id)) {
					selectedAlert.value = updatedMap.get(selectedAlert.value.id)!;
				}
				const statusLabel = getHandlingStatusLabel(res.handling_status) || res.handling_status;
				ElMessage.success(
					t('message.bubu.alerts.messages.batchHandleSuccess', {
						count: res.updated_count,
						status: statusLabel,
					})
				);
				await Promise.all([
					fetchAlerts(),
					fetchFacets(),
					selectedAlert.value && updatedMap.has(selectedAlert.value.id)
						? loadAlertDetailTabs(selectedAlert.value.id)
						: Promise.resolve(),
				]);
			} else {
				const targetId = targetIds[0];
				const updated = await alertApi.handle(targetId, { action, comment: trimmed });
				handleDialogVisible.value = false;
				handleTargetIds.value = [];
				checkedAlertIds.value = checkedAlertIds.value.filter((id) => id !== targetId);
				if (selectedAlert.value?.id === updated.id) {
					selectedAlert.value = updated;
				}
				ElMessage.success(t('message.bubu.alerts.messages.handleUpdated'));
				await Promise.all([
					fetchAlerts(),
					fetchFacets(),
					selectedAlert.value?.id === updated.id ? loadAlertDetailTabs(updated.id) : Promise.resolve(),
				]);
			}
		} finally {
			handleSubmitting.value = false;
		}
	}

	function openEditLogDialog(row: AlertActionLogItem) {
		if (!canEditActionLog(row)) return;
		editingLog.value = row;
		editLogComment.value = row.comment || '';
		editLogDialogVisible.value = true;
	}

	async function submitEditLogComment() {
		if (!selectedAlert.value || !editingLog.value) return;
		editLogSaving.value = true;
		try {
			const updatedLog = await alertApi.updateActionLog(
				selectedAlert.value.id,
				editingLog.value.id,
				editLogComment.value.trim()
			);
			editLogDialogVisible.value = false;
			const idx = actionLogs.value.findIndex((l) => l.id === updatedLog.id);
			if (idx >= 0) {
				actionLogs.value[idx] = updatedLog;
			} else {
				await loadAlertDetailTabs(selectedAlert.value.id);
			}
			ElMessage.success(t('message.bubu.alerts.messages.logCommentUpdated'));
		} finally {
			editLogSaving.value = false;
		}
	}

	async function confirmBatchClose() {
		if (!caps.value.can_batch_close) {
			ElMessage.warning(t('message.bubu.alerts.messages.noBatchClosePermission'));
			return;
		}
		const hasChecked = checkedAlertIds.value.length > 0;
		if (
			!hasChecked &&
			!hostFilter.value.trim() &&
			!searchText.value.trim() &&
			selectedLabels.value.length === 0 &&
			selectedSeverities.value.length === 0 &&
			selectedIntegrationIds.value.length === 0 &&
			!(timeRange.value && timeRange.value.length === 2)
		) {
			ElMessage.warning(t('message.bubu.alerts.messages.batchCloseFilterRequired'));
			return;
		}
		const required = isCommentRequired('batch_close');
		const minLen = caps.value.min_comment_length || 0;
		const scopeText = hasChecked
			? t('message.bubu.alerts.batchClose.scopeSelected', { count: checkedAlertIds.value.length })
			: t('message.bubu.alerts.batchClose.scopeFiltered');
		const promptMsg = required
			? minLen > 0
				? t('message.bubu.alerts.batchClose.promptRequiredMin', { scope: scopeText, min: minLen })
				: t('message.bubu.alerts.batchClose.promptRequired', { scope: scopeText })
			: t('message.bubu.alerts.batchClose.promptOptional', { scope: scopeText });
		const { value: reason } = await ElMessageBox.prompt(promptMsg, t('message.bubu.alerts.batchClose.dialogTitle'), {
			inputValue: '',
			inputPlaceholder: required
				? t('message.bubu.alerts.batchClose.placeholderRequired')
				: t('message.bubu.alerts.batchClose.placeholderOptional'),
			confirmButtonText: t('message.bubu.alerts.batchClose.confirmBtn'),
			cancelButtonText: t('message.bubu.domain.actions.cancel'),
			inputValidator: (val: string) => {
				if (!required) return true;
				const trimmedVal = (val || '').trim();
				if (!trimmedVal) return t('message.bubu.alerts.batchClose.reasonRequired');
				if (minLen > 0 && trimmedVal.length < minLen) {
					return t('message.bubu.alerts.batchClose.reasonMinLength', { min: minLen });
				}
				return true;
			},
		});
		const res = await alertApi.batchClose(
			hasChecked
				? { alert_ids: [...checkedAlertIds.value], comment: (reason || '').trim() }
				: {
						integration_ids: selectedIntegrationIds.value,
						host: hostFilter.value.trim(),
						title: searchText.value.trim(),
						severity: selectedSeverities.value.length === 1 ? selectedSeverities.value[0] : '',
						labels: selectedLabels.value,
						...(timeRange.value && timeRange.value.length === 2
							? {
									time_field: timeField.value,
									starts_from: timeRange.value[0].toISOString(),
									ends_at: timeRange.value[1].toISOString(),
								}
							: {}),
						comment: (reason || '').trim(),
					}
		);
		if (hasChecked) {
			checkedAlertIds.value = checkedAlertIds.value.filter((id) => !res.alert_ids.includes(id));
		}
		ElMessage.success(t('message.bubu.alerts.batchClose.success', { count: res.closed_count }));
		await Promise.all([fetchAlerts(), fetchFacets()]);
	}

	function openQuickSilence() {
		if (!selectedAlert.value) return;
		quickSilenceForm.durationHours = 2;
		quickSilenceForm.reason = '';
		quickSilenceVisible.value = true;
	}

	async function submitQuickSilence() {
		if (!selectedAlert.value) return;
		if (!quickSilenceForm.reason.trim()) {
			ElMessage.warning(t('message.bubu.alerts.quickSilence.reasonRequired'));
			return;
		}
		const now = new Date();
		const end = new Date(now.getTime() + quickSilenceForm.durationHours * 3600 * 1000);
		const matchers: any[] = [{ key: 'title', op: '=', value: selectedAlert.value.title }];
		if (selectedAlert.value.host) {
			matchers.push({ key: 'host', op: '=', value: selectedAlert.value.host });
		}
		await silenceApi.create({
			name: t('message.bubu.alerts.quickSilence.ruleName', { title: selectedAlert.value.title.slice(0, 48) }),
			mode: 'once',
			starts_at: now.toISOString(),
			ends_at: end.toISOString(),
			matchers,
			reason: quickSilenceForm.reason.trim(),
			apply_existing: true,
		});
		quickSilenceVisible.value = false;
		ElMessage.success(t('message.bubu.alerts.quickSilence.success', { hours: quickSilenceForm.durationHours }));
		await Promise.all([fetchAlerts(), fetchFacets()]);
	}

	async function submitAddLabel() {
		if (!selectedAlert.value) return;
		if (!addLabelForm.key.trim() || !addLabelForm.value.trim()) {
			ElMessage.warning(t('message.bubu.alerts.addLabel.keyValueRequired'));
			return;
		}
		const updated = await alertApi.addLabels(selectedAlert.value.id, {
			[addLabelForm.key.trim()]: addLabelForm.value.trim(),
		});
		addLabelVisible.value = false;
		addLabelForm.key = '';
		addLabelForm.value = '';
		selectedAlert.value = updated;
		ElMessage.success(t('message.bubu.alerts.addLabel.success'));
		await loadAlertDetailTabs(updated.id);
		scheduleFacetsRefresh();
	}

	async function handleRemoveSingleLabel(key: string) {
		if (!selectedAlert.value) return;
		await ElMessageBox.confirm(
			t('message.bubu.alerts.removeLabel.confirmMessage', { key }),
			t('message.bubu.alerts.removeLabel.confirmTitle'),
			{
				type: 'warning',
				confirmButtonText: t('message.bubu.domain.actions.remove'),
				cancelButtonText: t('message.bubu.domain.actions.cancel'),
			}
		);
		const updated = await alertApi.removeLabels(selectedAlert.value.id, [key]);
		selectedAlert.value = updated;
		ElMessage.success(t('message.bubu.alerts.removeLabel.success', { key }));
		await Promise.all([loadAlertDetailTabs(updated.id), fetchAlerts()]);
		scheduleFacetsRefresh();
	}

	function openMergeToIncidentDialog(targetAlerts: AlertItem[], groupTitleHint = '') {
		if (!caps.value.can_handle || targetAlerts.length === 0) return;
		mergeIncidentAlertIds.value = targetAlerts.map((a) => a.id);
		mergeIncidentForm.severity = highestSeverityOf(targetAlerts);
		if (groupTitleHint) {
			mergeIncidentForm.title = t('message.bubu.alerts.mergeDialog.defaultTitleFromGroup', {
				group: groupTitleHint,
				count: targetAlerts.length,
			});
		} else if (targetAlerts.length === 1) {
			mergeIncidentForm.title = targetAlerts[0].title;
		} else {
			mergeIncidentForm.title = t('message.bubu.alerts.mergeDialog.defaultTitleMultiple', {
				title: targetAlerts[0].title,
				count: targetAlerts.length,
			});
		}
		mergeIncidentForm.description = targetAlerts
			.slice(0, 6)
			.map((a) => `- [${a.severity}] #${a.id} ${a.title}${a.host ? ` (${a.host})` : ''}`)
			.join('\n');
		mergeIncidentVisible.value = true;
	}

	function openMergeSelectedAlerts() {
		const items = alerts.value.filter((a) => checkedAlertIds.value.includes(a.id));
		if (items.length === 0) return;
		openMergeToIncidentDialog(items);
	}

	async function submitMergeIncident() {
		const title = mergeIncidentForm.title.trim();
		if (!title) {
			ElMessage.warning(t('message.bubu.alerts.mergeDialog.titleRequired'));
			return;
		}
		if (mergeIncidentAlertIds.value.length === 0) return;
		mergeIncidentSaving.value = true;
		try {
			const targetItems = alerts.value.filter((a) => mergeIncidentAlertIds.value.includes(a.id));
			const mergedLabels: Record<string, string> = {};
			for (const a of targetItems) Object.assign(mergedLabels, a.labels_json || {});
			const inc = await incidentApi.create({
				title,
				severity: mergeIncidentForm.severity,
				description: mergeIncidentForm.description.trim(),
				labels: mergedLabels,
				alert_ids: mergeIncidentAlertIds.value,
			});
			mergeIncidentVisible.value = false;
			checkedAlertIds.value = [];
			ElMessage.success(
				t('message.bubu.alerts.mergeDialog.createSuccess', {
					count: mergeIncidentAlertIds.value.length,
					incidentNo: inc.incident_no,
				})
			);
			await fetchAlerts();
			if (selectedAlert.value && mergeIncidentAlertIds.value.includes(selectedAlert.value.id)) {
				selectedAlert.value = { ...selectedAlert.value, incident: inc.id, incident_no: inc.incident_no };
			}
		} finally {
			mergeIncidentSaving.value = false;
		}
	}

	async function escalateAlertToIncident() {
		if (!selectedAlert.value) return;
		escalating.value = true;
		try {
			const inc = await incidentApi.create({
				title: selectedAlert.value.title,
				severity: selectedAlert.value.severity,
				description: selectedAlert.value.description || '',
				labels: selectedAlert.value.labels_json || {},
				alert_ids: [selectedAlert.value.id],
			});
			selectedAlert.value = { ...selectedAlert.value, incident: inc.id, incident_no: inc.incident_no };
			ElMessage.success(t('message.bubu.alerts.messages.escalatedToIncident', { incidentNo: inc.incident_no }));
			await fetchAlerts();
		} finally {
			escalating.value = false;
		}
	}

	async function openAttachIncidentDialog(targetIds?: number[] | Event, label = '') {
		const ids =
			Array.isArray(targetIds) && targetIds.length > 0
				? targetIds
				: selectedAlert.value
					? [selectedAlert.value.id]
					: [];
		if (ids.length === 0) return;
		attachAlertIds.value = ids;
		attachContextLabel.value =
			label ||
			(ids.length === 1
				? t('message.bubu.alerts.attachDialog.singleAlertLabel', { id: ids[0] })
				: t('message.bubu.alerts.attachDialog.multiAlertLabel', { count: ids.length }));
		const res = await incidentApi.list({ status: 'triggered,acknowledged', page_size: 50 });
		openIncidents.value = res.results || [];
		attachTargetIncidentId.value = openIncidents.value[0]?.id ?? null;
		attachIncidentVisible.value = true;
	}

	async function submitAttachToIncident() {
		if (attachAlertIds.value.length === 0 || !attachTargetIncidentId.value) {
			ElMessage.warning(t('message.bubu.alerts.attachDialog.selectRequired'));
			return;
		}
		attachingIncident.value = true;
		try {
			const inc = await incidentApi.attachAlerts(attachTargetIncidentId.value, attachAlertIds.value);
			if (selectedAlert.value && attachAlertIds.value.includes(selectedAlert.value.id)) {
				selectedAlert.value = { ...selectedAlert.value, incident: inc.id, incident_no: inc.incident_no };
			}
			attachIncidentVisible.value = false;
			checkedAlertIds.value = checkedAlertIds.value.filter((id) => !attachAlertIds.value.includes(id));
			ElMessage.success(
				t('message.bubu.alerts.attachDialog.success', {
					count: attachAlertIds.value.length,
					incidentNo: inc.incident_no,
				})
			);
			await fetchAlerts();
		} finally {
			attachingIncident.value = false;
		}
	}

	function handleFacetMenuCommand(cmd: string, facet: LabelFacetItem) {
		if (cmd === 'focus' || cmd === 'edit' || cmd === 'bind' || cmd === 'rename') {
			router.push({
				path: '/bubusentry/enrichments',
				query: { tab: 'tags', action: cmd, key: facet.label_key, value: facet.label_value },
			});
			return;
		}
		if (cmd === 'createRule') {
			router.push({
				path: '/bubusentry/enrichments',
				query: { tab: 'tagRules', action: 'createRule', key: facet.label_key, value: facet.label_value },
			});
			return;
		}
		if (cmd === 'purgeActive') {
			ElMessageBox.confirm(
				t('message.bubu.alerts.facets.purgeConfirmMessage', { label: facet.label }),
				t('message.bubu.alerts.facets.purgeConfirmTitle'),
				{
					type: 'warning',
					confirmButtonText: t('message.bubu.alerts.facets.purgeConfirmBtn'),
					cancelButtonText: t('message.bubu.domain.actions.cancel'),
				}
			).then(async () => {
				const res = await enrichmentApi.unbindAlerts({
					label_key: facet.label_key,
					label_value: facet.label_value,
					apply_all_active: true,
				});
				ElMessage.success(
					t('message.bubu.alerts.facets.purgeSuccess', { count: res.updated_count, label: facet.label })
				);
				selectedLabels.value = selectedLabels.value.filter((lv) => lv !== facet.label);
				await Promise.all([fetchAlerts(), fetchFacets()]);
			});
		}
	}

	function triggerAlertShortcutAction(action: 'process' | 'close') {
		const targetIds = resolveAlertShortcutTargetIds({
			canHandle: caps.value.can_handle,
			detailDrawerVisible: detailDrawerVisible.value,
			selectedAlert: selectedAlert.value,
			checkedAlertIds: checkedAlertIds.value,
			alerts: alerts.value,
		});
		if (targetIds.length === 0) return;
		openHandleDialog(action, targetIds);
	}

	return {
		triggerAlertShortcutAction,
		handleDialogVisible,
		handleSubmitting,
		handleTargetIds,
		handleForm,
		handleDialogTitle,
		editLogDialogVisible,
		editingLog,
		editLogComment,
		editLogSaving,
		quickSilenceVisible,
		quickSilenceForm,
		addLabelVisible,
		addLabelForm,
		attachIncidentVisible,
		openIncidents,
		attachTargetIncidentId,
		attachAlertIds,
		attachContextLabel,
		attachingIncident,
		mergeIncidentVisible,
		mergeIncidentSaving,
		mergeIncidentAlertIds,
		mergeIncidentForm,
		escalating,
		openHandleDialog,
		submitHandle,
		openEditLogDialog,
		submitEditLogComment,
		confirmBatchClose,
		openQuickSilence,
		submitQuickSilence,
		submitAddLabel,
		handleRemoveSingleLabel,
		openMergeToIncidentDialog,
		openMergeSelectedAlerts,
		submitMergeIncident,
		escalateAlertToIncident,
		openAttachIncidentDialog,
		submitAttachToIncident,
		handleFacetMenuCommand,
	};
}
