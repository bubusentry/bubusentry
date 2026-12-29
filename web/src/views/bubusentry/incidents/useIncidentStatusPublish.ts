import { reactive, ref, type Ref } from 'vue';
import { ElMessage } from 'element-plus';
import type { IncidentItem } from '/@/api/bubusentry/incident';
import {
	statusPageApi,
	type NoticeImpact,
	type NoticeStatus,
	type StatusComponentItem,
	type StatusPageItem,
} from '/@/api/bubusentry/statuspage';

export function useIncidentStatusPublish(deps: {
	t: (key: string, params?: Record<string, any>) => string;
	activeIncident: Ref<IncidentItem | null>;
}) {
	const { t, activeIncident } = deps;

	const statusPublishVisible = ref(false);
	const statusPages = ref<StatusPageItem[]>([]);
	const statusPageComps = ref<StatusComponentItem[]>([]);
	const polishingDraft = ref(false);
	const publishingStatus = ref(false);
	const statusPublishForm = reactive({
		status_page: null as number | null,
		affected_component_ids: [] as number[],
		status: 'investigating' as NoticeStatus,
		impact: 'major' as NoticeImpact,
		title: '',
		initial_message: '',
		sync_component_status: true,
		notify_subscribers: true,
	});

	async function loadStatusPageComps(pageId: number | null) {
		if (!pageId) {
			statusPageComps.value = [];
			return;
		}
		const res = await statusPageApi.listComponents({ status_page: pageId, page_size: 100 });
		statusPageComps.value = res.results || [];
	}

	async function openStatusPublishDialog() {
		if (!activeIncident.value) return;
		const pRes = await statusPageApi.listPages({ page_size: 50 });
		statusPages.value = pRes.results || [];
		if (statusPages.value.length === 0) {
			ElMessage.warning(t('message.bubu.incidents.messages.noStatusPages'));
			return;
		}
		statusPublishForm.status_page = statusPages.value[0].id;
		statusPublishForm.affected_component_ids = [];
		statusPublishForm.status = activeIncident.value.status === 'resolved' ? 'resolved' : 'investigating';
		statusPublishForm.impact =
			activeIncident.value.severity === 'P0'
				? 'critical'
				: activeIncident.value.severity === 'P1'
					? 'major'
					: 'minor';
		statusPublishForm.title = '';
		statusPublishForm.initial_message = '';
		await loadStatusPageComps(statusPublishForm.status_page);
		statusPublishVisible.value = true;
	}

	async function handleAiPolishStatusDraft() {
		if (!activeIncident.value) return;
		polishingDraft.value = true;
		try {
			const res = await statusPageApi.polishDraft({
				incident_id: activeIncident.value.id,
				component_ids: statusPublishForm.affected_component_ids,
				status: statusPublishForm.status,
			});
			statusPublishForm.title = res.title;
			statusPublishForm.initial_message = res.message;
			if (res.suggested_impact) {
				statusPublishForm.impact = res.suggested_impact;
			}
			ElMessage.success(
				res.used_ai
					? t('message.bubu.incidents.messages.statusPolishAiDone', { provider: res.provider_name })
					: t('message.bubu.incidents.messages.statusPolishTemplateDone')
			);
		} finally {
			polishingDraft.value = false;
		}
	}

	async function submitStatusPublish() {
		if (!activeIncident.value || !statusPublishForm.status_page) return;
		if (!statusPublishForm.title.trim() || !statusPublishForm.initial_message.trim()) {
			ElMessage.warning(t('message.bubu.incidents.messages.statusPublishRequired'));
			return;
		}
		publishingStatus.value = true;
		try {
			await statusPageApi.createNotice({
				status_page: statusPublishForm.status_page,
				linked_incident: activeIncident.value.id,
				title: statusPublishForm.title.trim(),
				status: statusPublishForm.status,
				impact: statusPublishForm.impact,
				affected_component_ids: statusPublishForm.affected_component_ids,
				initial_message: statusPublishForm.initial_message.trim(),
				sync_component_status: statusPublishForm.sync_component_status,
				notify_subscribers: statusPublishForm.notify_subscribers,
				is_published: true,
			});
			ElMessage.success(t('message.bubu.incidents.messages.statusPublished'));
			statusPublishVisible.value = false;
		} finally {
			publishingStatus.value = false;
		}
	}

	return {
		statusPublishVisible,
		statusPages,
		statusPageComps,
		polishingDraft,
		publishingStatus,
		statusPublishForm,
		openStatusPublishDialog,
		loadStatusPageComps,
		handleAiPolishStatusDraft,
		submitStatusPublish,
	};
}
