import { reactive, ref, type ComputedRef, type Ref } from 'vue';
import type { Router } from 'vue-router';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	incidentApi,
	type IncidentItem,
	type IncidentTimelineItem,
} from '/@/api/bubusentry/incident';
import { postmortemApi, type CorrelatedChangeItem } from '/@/api/bubusentry/insights';
import type { TeamItem, WorkspaceAlertCapabilities } from '/@/api/bubusentry/workspace';
import { isAiAdoptedText, isMarkdownText } from '/@/utils/bubusentryFormat';

const TIMELINE_EVENT_KEY_MAP: Record<string, string> = {
	created: 'message.bubu.incidents.timeline.events.created',
	grouped: 'message.bubu.incidents.timeline.events.grouped',
	alert_grouped: 'message.bubu.incidents.timeline.events.grouped',
	notified: 'message.bubu.incidents.timeline.events.notified',
	escalated: 'message.bubu.incidents.timeline.events.escalated',
	acked: 'message.bubu.incidents.timeline.events.acked',
	acknowledged: 'message.bubu.incidents.timeline.events.acked',
	unacked: 'message.bubu.incidents.timeline.events.unacked',
	snoozed: 'message.bubu.incidents.timeline.events.snoozed',
	woken: 'message.bubu.incidents.timeline.events.woken',
	reassigned: 'message.bubu.incidents.timeline.events.reassigned',
	resolved: 'message.bubu.incidents.timeline.events.resolved',
	reopened: 'message.bubu.incidents.timeline.events.reopened',
	merged: 'message.bubu.incidents.timeline.events.merged',
	commented: 'message.bubu.incidents.timeline.events.commented',
	postmortem_created: 'message.bubu.incidents.timeline.events.postmortemCreated',
	postmortem_published: 'message.bubu.incidents.timeline.events.postmortemPublished',
	warroom_created: 'message.bubu.incidents.timeline.events.warroomCreated',
	warroom_archived: 'message.bubu.incidents.timeline.events.warroomArchived',
};

export function useIncidentActions(deps: {
	t: (key: string, params?: Record<string, any>) => string;
	router: Router;
	caps: ComputedRef<WorkspaceAlertCapabilities>;
	currentUserId: ComputedRef<number | null>;
	incidents: Ref<IncidentItem[]>;
	selectedIds: Ref<number[]>;
	activeIncident: Ref<IncidentItem | null>;
	detailDrawerVisible: Ref<boolean>;
	detailTab: Ref<'timeline' | 'alerts' | 'topology' | 'changes' | 'similar' | 'labels' | 'warroom'>;
	timelines: Ref<IncidentTimelineItem[]>;
	teams: Ref<TeamItem[]>;
	fetchIncidents: (silent?: boolean, append?: boolean) => Promise<void>;
	loadDetail: (incidentId: number) => Promise<void>;
}) {
	const {
		t,
		router,
		caps,
		currentUserId,
		incidents,
		selectedIds,
		activeIncident,
		detailDrawerVisible,
		detailTab,
		timelines,
		teams,
		fetchIncidents,
		loadDetail,
	} = deps;

	const commentInput = ref('');
	const commentSubmitting = ref(false);
	const postmortemGenerating = ref(false);

	const resolveVisible = ref(false);
	const resolveMode = ref<'single' | 'batch'>('single');
	const resolveForm = reactive({ comment: '', sync_close_alerts: true });

	const reassignVisible = ref(false);
	const reassignForm = reactive({
		assignee_id: null as number | null,
		team_id: null as number | null,
		comment: '',
	});

	const createVisible = ref(false);
	const createForm = reactive({
		title: '',
		severity: 'P2' as 'P0' | 'P1' | 'P2' | 'P3' | 'P4',
		description: '',
		team_id: null as number | null,
		assignee_id: null as number | null,
	});

	const snoozeVisible = ref(false);
	const snoozeForm = reactive({ minutes: 120, comment: '' });

	const mergeVisible = ref(false);
	const mergeForm = reactive({
		target_incident_id: null as number | null,
		comment: '',
	});

	const editIncVisible = ref(false);
	const editIncSaving = ref(false);
	const editIncForm = reactive({ id: 0, title: '', severity: 'P1', description: '' });

	const editTimelineVisible = ref(false);
	const editTimelineSaving = ref(false);
	const editTimelineTarget = ref<IncidentTimelineItem | null>(null);
	const editTimelineContent = ref('');

	const expandedTimelineIds = ref<Record<number, boolean>>({});

	function formatTimelineEventType(eventType: string): string {
		const key = TIMELINE_EVENT_KEY_MAP[eventType];
		return key ? t(key) : eventType;
	}

	function isAiAdoptedTimeline(item: IncidentTimelineItem): boolean {
		return isAiAdoptedText(item.content, item.meta);
	}

	const isMarkdownTimeline = isMarkdownText;

	function isLongTimeline(text?: string): boolean {
		if (!text) return false;
		return text.length > 260 || text.split('\n').length > 6;
	}

	function toggleExpandTimeline(id: number) {
		expandedTimelineIds.value[id] = !expandedTimelineIds.value[id];
	}

	function openEditIncident(inc: IncidentItem) {
		if (!caps.value.can_handle) return;
		editIncForm.id = inc.id;
		editIncForm.title = inc.title;
		editIncForm.severity = inc.severity;
		editIncForm.description = inc.description || '';
		editIncVisible.value = true;
	}

	async function submitEditIncident() {
		const title = editIncForm.title.trim();
		if (!title) {
			ElMessage.warning(t('message.bubu.incidents.messages.titleRequired'));
			return;
		}
		editIncSaving.value = true;
		try {
			const updated = await incidentApi.update(editIncForm.id, {
				title,
				severity: editIncForm.severity,
				description: editIncForm.description,
			});
			const item = incidents.value.find((i) => i.id === updated.id);
			if (item) {
				item.title = updated.title;
				item.severity = updated.severity;
				item.description = updated.description;
			}
			if (activeIncident.value?.id === updated.id) {
				activeIncident.value.title = updated.title;
				activeIncident.value.severity = updated.severity;
				activeIncident.value.description = updated.description;
			}
			editIncVisible.value = false;
			ElMessage.success(t('message.bubu.incidents.messages.incidentUpdated'));
			await loadDetail(updated.id);
		} finally {
			editIncSaving.value = false;
		}
	}

	async function recordChangeAsClue(chg: CorrelatedChangeItem) {
		if (!activeIncident.value) return;
		const text = t('message.bubu.incidents.changes.clueTimelineText', {
			title: chg.title,
			changeType: chg.change_type_label,
			service: chg.service || '-',
			version: chg.version || '-',
			delta: chg.delta_label,
			operator: chg.operator || '-',
		});
		await incidentApi.comment(activeIncident.value.id, text);
		ElMessage.success(t('message.bubu.incidents.messages.changeClueRecorded'));
		await loadDetail(activeIncident.value.id);
		detailTab.value = 'timeline';
	}

	async function openOrGeneratePostmortem(inc: IncidentItem) {
		if (inc.postmortem_id) {
			detailDrawerVisible.value = false;
			router.push({ path: '/bubusentry/postmortems', query: { postmortem_id: String(inc.postmortem_id) } });
			return;
		}
		postmortemGenerating.value = true;
		try {
			const pm = await postmortemApi.generate(inc.id, false);
			ElMessage.success(t('message.bubu.incidents.messages.postmortemDraftGenerated'));
			detailDrawerVisible.value = false;
			router.push({ path: '/bubusentry/postmortems', query: { postmortem_id: String(pm.id) } });
		} finally {
			postmortemGenerating.value = false;
		}
	}

	async function handleAck(inc: IncidentItem) {
		const updated = await incidentApi.ack(inc.id);
		activeIncident.value = updated;
		ElMessage.success(t('message.bubu.incidents.messages.ackSuccess', { no: inc.incident_no }));
		await Promise.all([fetchIncidents(true), loadDetail(inc.id)]);
	}

	function openReassign(inc: IncidentItem) {
		reassignForm.assignee_id = inc.assignee;
		reassignForm.team_id = inc.team;
		reassignForm.comment = '';
		reassignVisible.value = true;
	}

	async function submitReassign() {
		if (!activeIncident.value) return;
		if (!reassignForm.assignee_id && !reassignForm.team_id) {
			ElMessage.warning(t('message.bubu.incidents.messages.reassignTargetRequired'));
			return;
		}
		const updated = await incidentApi.reassign(activeIncident.value.id, {
			assignee_id: reassignForm.assignee_id,
			team_id: reassignForm.team_id,
			comment: reassignForm.comment.trim(),
		});
		reassignVisible.value = false;
		activeIncident.value = updated;
		ElMessage.success(t('message.bubu.incidents.messages.reassignSuccess'));
		await Promise.all([fetchIncidents(true), loadDetail(updated.id)]);
	}

	function openResolve(mode: 'single' | 'batch') {
		resolveMode.value = mode;
		resolveForm.comment = '';
		resolveForm.sync_close_alerts = true;
		resolveVisible.value = true;
	}

	function quickOpenResolve(inc: IncidentItem) {
		activeIncident.value = inc;
		openResolve('single');
	}

	async function submitResolve() {
		if (resolveMode.value === 'single') {
			if (!activeIncident.value) return;
			const updated = await incidentApi.resolve(activeIncident.value.id, {
				comment: resolveForm.comment.trim(),
				sync_close_alerts: resolveForm.sync_close_alerts,
			});
			activeIncident.value = updated;
			ElMessage.success(t('message.bubu.incidents.messages.resolveSingleSuccess', { no: updated.incident_no }));
			resolveVisible.value = false;
			await Promise.all([fetchIncidents(true), loadDetail(updated.id)]);
		} else {
			if (selectedIds.value.length === 0) return;
			await incidentApi.batchAction({
				incident_ids: selectedIds.value,
				action: 'resolve',
				comment: resolveForm.comment.trim(),
				sync_close_alerts: resolveForm.sync_close_alerts,
			});
			ElMessage.success(t('message.bubu.incidents.messages.resolveBatchSuccess', { count: selectedIds.value.length }));
			selectedIds.value = [];
			resolveVisible.value = false;
			await fetchIncidents(true);
		}
	}

	async function batchAck() {
		if (selectedIds.value.length === 0) return;
		await ElMessageBox.confirm(
			t('message.bubu.incidents.messages.batchAckConfirm', { count: selectedIds.value.length }),
			t('message.bubu.incidents.messages.batchAckTitle')
		);
		await incidentApi.batchAction({ incident_ids: selectedIds.value, action: 'ack' });
		ElMessage.success(t('message.bubu.incidents.messages.batchAckSuccess', { count: selectedIds.value.length }));
		selectedIds.value = [];
		await fetchIncidents(true);
	}

	async function submitComment() {
		if (!activeIncident.value || !commentInput.value.trim()) return;
		commentSubmitting.value = true;
		try {
			await incidentApi.comment(activeIncident.value.id, commentInput.value.trim());
			commentInput.value = '';
			ElMessage.success(t('message.bubu.incidents.messages.commentSaved'));
			await loadDetail(activeIncident.value.id);
		} finally {
			commentSubmitting.value = false;
		}
	}

	function canEditTimeline(item: IncidentTimelineItem): boolean {
		if (caps.value.can_edit_action_comment) return true;
		if (
			caps.value.allow_author_edit_own_comment &&
			currentUserId.value !== null &&
			(item as any).actor === currentUserId.value
		) {
			return true;
		}
		return false;
	}

	function openEditTimelineDialog(item: IncidentTimelineItem) {
		if (!canEditTimeline(item)) return;
		editTimelineTarget.value = item;
		editTimelineContent.value = item.content || '';
		editTimelineVisible.value = true;
	}

	async function submitEditTimeline() {
		if (!activeIncident.value || !editTimelineTarget.value) return;
		const content = editTimelineContent.value.trim();
		if (!content) {
			ElMessage.warning(t('message.bubu.incidents.messages.contentRequired'));
			return;
		}
		editTimelineSaving.value = true;
		try {
			const updated = await incidentApi.editTimeline(activeIncident.value.id, editTimelineTarget.value.id, content);
			const idx = timelines.value.findIndex((item) => item.id === updated.id);
			if (idx >= 0) timelines.value[idx] = updated;
			editTimelineVisible.value = false;
			ElMessage.success(t('message.bubu.incidents.messages.timelineEdited'));
		} finally {
			editTimelineSaving.value = false;
		}
	}

	function openCreateIncident() {
		createForm.title = '';
		createForm.severity = 'P2';
		createForm.description = '';
		createForm.team_id = teams.value[0]?.id ?? null;
		createForm.assignee_id = null;
		createVisible.value = true;
	}

	async function submitCreateIncident() {
		if (!createForm.title.trim()) {
			ElMessage.warning(t('message.bubu.incidents.messages.createTitleRequired'));
			return;
		}
		const created = await incidentApi.create({ ...createForm, title: createForm.title.trim() });
		createVisible.value = false;
		ElMessage.success(t('message.bubu.incidents.messages.createSuccess', { no: created.incident_no }));
		activeIncident.value = created;
		detailDrawerVisible.value = true;
		await Promise.all([fetchIncidents(true), loadDetail(created.id)]);
	}

	function openSnooze() {
		snoozeForm.minutes = 120;
		snoozeForm.comment = '';
		snoozeVisible.value = true;
	}

	async function submitSnooze() {
		if (!activeIncident.value) return;
		const updated = await incidentApi.snooze(activeIncident.value.id, {
			minutes: snoozeForm.minutes,
			comment: snoozeForm.comment.trim(),
		});
		activeIncident.value = updated;
		snoozeVisible.value = false;
		ElMessage.success(t('message.bubu.incidents.messages.snoozeSuccess', { minutes: snoozeForm.minutes }));
		await Promise.all([fetchIncidents(true), loadDetail(updated.id)]);
	}

	async function handleWake(inc: IncidentItem) {
		const updated = await incidentApi.wake(inc.id);
		activeIncident.value = updated;
		ElMessage.success(t('message.bubu.incidents.messages.wakeSuccess'));
		await Promise.all([fetchIncidents(true), loadDetail(updated.id)]);
	}

	async function handleUnack(inc: IncidentItem) {
		await ElMessageBox.confirm(
			t('message.bubu.incidents.messages.unackConfirm', { no: inc.incident_no }),
			t('message.bubu.incidents.messages.unackTitle')
		);
		const updated = await incidentApi.unack(inc.id);
		activeIncident.value = updated;
		ElMessage.success(t('message.bubu.incidents.messages.unackSuccess'));
		await Promise.all([fetchIncidents(true), loadDetail(updated.id)]);
	}

	async function handleReopen(inc: IncidentItem) {
		await ElMessageBox.confirm(
			t('message.bubu.incidents.messages.reopenConfirm', { no: inc.incident_no }),
			t('message.bubu.incidents.messages.reopenTitle')
		);
		const updated = await incidentApi.reopen(inc.id);
		activeIncident.value = updated;
		ElMessage.success(t('message.bubu.incidents.messages.reopenSuccess', { no: updated.incident_no }));
		await Promise.all([fetchIncidents(true), loadDetail(updated.id)]);
	}

	function openMergeDialog() {
		if (selectedIds.value.length < 2) {
			ElMessage.warning(t('message.bubu.incidents.messages.mergeMinRequired'));
			return;
		}
		mergeForm.target_incident_id = selectedIds.value[0];
		mergeForm.comment = '';
		mergeVisible.value = true;
	}

	async function submitMerge() {
		if (!mergeForm.target_incident_id) return;
		const sources = selectedIds.value.filter((id) => id !== mergeForm.target_incident_id);
		if (sources.length === 0) return;
		const merged = await incidentApi.merge({
			target_incident_id: mergeForm.target_incident_id,
			source_incident_ids: sources,
			comment: mergeForm.comment.trim(),
		});
		mergeVisible.value = false;
		selectedIds.value = [];
		activeIncident.value = merged;
		detailDrawerVisible.value = true;
		ElMessage.success(t('message.bubu.incidents.messages.mergeSuccess', { no: merged.incident_no }));
		await Promise.all([fetchIncidents(true), loadDetail(merged.id)]);
	}

	return {
		commentInput,
		commentSubmitting,
		postmortemGenerating,
		resolveVisible,
		resolveMode,
		resolveForm,
		reassignVisible,
		reassignForm,
		createVisible,
		createForm,
		snoozeVisible,
		snoozeForm,
		mergeVisible,
		mergeForm,
		editIncVisible,
		editIncSaving,
		editIncForm,
		editTimelineVisible,
		editTimelineSaving,
		editTimelineContent,
		expandedTimelineIds,
		formatTimelineEventType,
		isAiAdoptedTimeline,
		isMarkdownTimeline,
		isLongTimeline,
		toggleExpandTimeline,
		openEditIncident,
		submitEditIncident,
		recordChangeAsClue,
		openOrGeneratePostmortem,
		handleAck,
		openReassign,
		submitReassign,
		openResolve,
		quickOpenResolve,
		submitResolve,
		batchAck,
		submitComment,
		canEditTimeline,
		openEditTimelineDialog,
		submitEditTimeline,
		openCreateIncident,
		submitCreateIncident,
		openSnooze,
		submitSnooze,
		handleWake,
		handleUnack,
		handleReopen,
		openMergeDialog,
		submitMerge,
	};
}
