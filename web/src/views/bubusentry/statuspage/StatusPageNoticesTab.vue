<script setup lang="ts">
import { computed, reactive, ref, toRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	statusPageApi,
	type NoticeImpact,
	type NoticeStatus,
	type StatusComponentItem,
	type StatusNoticeItem,
} from '/@/api/bubusentry/statuspage';
import { useWorkspaceStore } from '/@/stores/workspace';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

const props = defineProps<{
	selectedPageId: number | null;
	notices: StatusNoticeItem[];
	allPageComponents: StatusComponentItem[];
	compSelectorLoading: boolean;
	compSelectorError: string;
	total: number;
	page: number;
	pageSize: number;
	search: string;
	canHandle: boolean;
	searchNoticeComponents: (query?: string) => void;
	mergeComponentOptions: (
		items: Array<Partial<StatusComponentItem> & { id: number; name: string }>,
		explicitSourcePageId?: number | null
	) => void;
}>();

const emit = defineEmits<{
	(e: 'update:page', val: number): void;
	(e: 'update:pageSize', val: number): void;
	(e: 'update:search', val: string): void;
	(e: 'fetch', resetPage?: boolean): void;
	(e: 'refresh-details'): void;
	(e: 'open-deliveries', notice: StatusNoticeItem): void;
}>();

const { t } = useI18n();
const workspaceStore = useWorkspaceStore();
const selectedPageId = toRef(props, 'selectedPageId');
const canHandle = toRef(props, 'canHandle');

let editNoticeGen = 0;
const noticeDetailLoading = ref(false);
const noticeDetailError = ref('');
const noticeRepublishExisting = ref(false);

const noticeDialogVisible = ref(false);
const editingNoticeId = ref<number | null>(null);
const editingNoticeObj = ref<StatusNoticeItem | null>(null);
const noticeForm = reactive({
	title: '',
	status: 'investigating' as NoticeStatus,
	impact: 'minor' as NoticeImpact,
	affected_component_ids: [] as number[],
	initial_message: '',
	publish_update_id: null as number | null,
	sync_component_status: true,
	notify_subscribers: true,
	is_published: true,
});

const editingNoticeDraftRevisions = computed(() =>
	(editingNoticeObj.value?.updates || []).filter((u) => u.is_public === false)
);
const editingNoticePublicUpdates = computed(() =>
	(editingNoticeObj.value?.updates || []).filter((u) => u.is_public !== false)
);
const noticePreviewComponentNames = computed(() => {
	const idSet = new Set(noticeForm.affected_component_ids || []);
	return props.allPageComponents.filter((c) => idSet.has(c.id)).map((c) => c.name);
});

const updateDialogVisible = ref(false);
const updatingNotice = ref<StatusNoticeItem | null>(null);
const updateForm = reactive({
	status: 'identified' as NoticeStatus,
	message: '',
	sync_component_status: true,
	notify_subscribers: true,
});

const noticeStatusOptions = computed<Array<{ value: NoticeStatus; label: string }>>(() => [
	{ value: 'investigating', label: t('message.bubu.statuspage.noticeInvestigating') },
	{ value: 'identified', label: t('message.bubu.statuspage.noticeIdentified') },
	{ value: 'monitoring', label: t('message.bubu.statuspage.noticeMonitoring') },
	{ value: 'resolved', label: t('message.bubu.statuspage.noticeResolved') },
	{ value: 'scheduled', label: t('message.bubu.statuspage.noticeScheduled') },
]);

const impactOptions = computed<Array<{ value: NoticeImpact; label: string }>>(() => [
	{ value: 'none', label: t('message.bubu.statuspage.impactNone') },
	{ value: 'minor', label: t('message.bubu.statuspage.impactMinor') },
	{ value: 'major', label: t('message.bubu.statuspage.impactMajor') },
	{ value: 'critical', label: t('message.bubu.statuspage.impactCritical') },
	{ value: 'maintenance', label: t('message.bubu.statuspage.impactMaintenance') },
]);

function noticeStageLabel(status: string, fallback?: string): string {
	return noticeStatusOptions.value.find((o) => o.value === status)?.label || fallback || status;
}

function noticeImpactLabel(impact: string, fallback?: string): string {
	return impactOptions.value.find((o) => o.value === impact)?.label || fallback || impact;
}

function fetchDetails(_pageId: number) {
	emit('refresh-details');
}

function mergeComponentOptions(
	items: Array<Partial<StatusComponentItem> & { id: number; name: string }>,
	explicitSourcePageId?: number | null
) {
	props.mergeComponentOptions(items, explicitSourcePageId);
}

function resetEditorState() {
	editNoticeGen += 1;
	noticeDialogVisible.value = false;
	updateDialogVisible.value = false;
	noticeDetailLoading.value = false;
	noticeDetailError.value = '';
	noticeRepublishExisting.value = false;
}

function openCreateNotice() {
	if (!selectedPageId.value || !canHandle.value) return;
	editNoticeGen += 1;
	noticeDetailLoading.value = false;
	noticeDetailError.value = '';
	noticeRepublishExisting.value = false;
	editingNoticeId.value = null;
	editingNoticeObj.value = null;
	noticeForm.title = '';
	noticeForm.status = 'investigating';
	noticeForm.impact = 'minor';
	noticeForm.affected_component_ids = [];
	noticeForm.initial_message = '';
	noticeForm.publish_update_id = null;
	noticeForm.sync_component_status = true;
	noticeForm.notify_subscribers = true;
	noticeForm.is_published = true;
	noticeDialogVisible.value = true;
}

function hydrateNoticeEditor(fullNotice: StatusNoticeItem, forcePublish = false) {
	editingNoticeId.value = fullNotice.id;
	editingNoticeObj.value = fullNotice;
	noticeForm.title = fullNotice.title;
	noticeForm.status = fullNotice.status;
	noticeForm.impact = fullNotice.impact;
	noticeForm.affected_component_ids = (fullNotice.affected_components_info || []).map((c) => c.id);
	mergeComponentOptions(fullNotice.affected_components_info || [], fullNotice.status_page);
	const draftRevs = (fullNotice.updates || []).filter((u) => u.is_public === false);
	noticeForm.initial_message = !fullNotice.is_published && draftRevs.length > 0 ? draftRevs[0].message : '';
	noticeForm.publish_update_id = !fullNotice.is_published && draftRevs.length > 0 ? draftRevs[0].id : null;
	noticeRepublishExisting.value = false;
	noticeForm.sync_component_status = true;
	noticeForm.notify_subscribers = forcePublish || !fullNotice.is_published;
	noticeForm.is_published = forcePublish ? true : fullNotice.is_published;
}

async function openEditNotice(n: StatusNoticeItem, forcePublish = false) {
	if (!canHandle.value) return;
	const reqWsId = workspaceStore.activeWorkspaceId;
	const reqPageId = selectedPageId.value;
	if (!reqWsId || !reqPageId) return;
	editNoticeGen += 1;
	const myGen = editNoticeGen;
	noticeDetailError.value = '';
	noticeRepublishExisting.value = false;

	if (Array.isArray(n.updates)) {
		noticeDetailLoading.value = false;
		hydrateNoticeEditor(n, forcePublish);
		noticeDialogVisible.value = true;
		return;
	}

	editingNoticeId.value = n.id;
	editingNoticeObj.value = n;
	noticeForm.title = n.title;
	noticeForm.status = n.status;
	noticeForm.impact = n.impact;
	noticeForm.affected_component_ids = (n.affected_components_info || []).map((c) => c.id);
	noticeForm.initial_message = '';
	noticeForm.publish_update_id = null;
	noticeForm.sync_component_status = true;
	noticeForm.notify_subscribers = forcePublish || !n.is_published;
	noticeForm.is_published = forcePublish ? true : n.is_published;
	noticeDetailLoading.value = true;
	noticeDialogVisible.value = true;

	try {
		const fullNotice = await statusPageApi.getNotice(n.id);
		if (
			myGen !== editNoticeGen ||
			reqPageId !== selectedPageId.value ||
			reqWsId !== workspaceStore.activeWorkspaceId ||
			!noticeDialogVisible.value
		) {
			return;
		}
		if (fullNotice.status_page && fullNotice.status_page !== selectedPageId.value) {
			return;
		}
		hydrateNoticeEditor(fullNotice, forcePublish);
	} catch (err: any) {
		if (
			myGen !== editNoticeGen ||
			reqPageId !== selectedPageId.value ||
			reqWsId !== workspaceStore.activeWorkspaceId
		) {
			return;
		}
		noticeDetailError.value = err?.message || t('message.bubu.statuspage.noticeDetailLoadFailed');
	} finally {
		if (myGen === editNoticeGen) {
			noticeDetailLoading.value = false;
		}
	}
}

function retryLoadEditingNotice() {
	if (!editingNoticeObj.value) return;
	openEditNotice(editingNoticeObj.value, Boolean(noticeForm.is_published));
}

function applyDraftRevisionToEditor(revId: number | null) {
	noticeForm.publish_update_id = revId;
	if (!revId) return;
	const found = editingNoticeDraftRevisions.value.find((u) => u.id === revId);
	if (found) {
		noticeForm.initial_message = found.message;
		noticeRepublishExisting.value = false;
	}
}

async function submitNotice() {
	if (noticeDetailLoading.value || noticeDetailError.value) {
		ElMessage.warning(t('message.bubu.statuspage.noticeDetailNotReady'));
		return;
	}
	if (!selectedPageId.value || !noticeForm.title.trim()) {
		ElMessage.warning(t('message.bubu.statuspage.noticeTitleRequired'));
		return;
	}
	const trimmedMsg = noticeForm.initial_message.trim();
	if (!editingNoticeId.value && !trimmedMsg) {
		ElMessage.warning(t('message.bubu.statuspage.noticeMessageRequired'));
		return;
	}
	const isDraftToPublic = Boolean(
		editingNoticeObj.value && !editingNoticeObj.value.is_published && noticeForm.is_published
	);
	if (isDraftToPublic && !trimmedMsg && !noticeRepublishExisting.value) {
		ElMessage.warning(t('message.bubu.statuspage.noticeDraftPublishGuard'));
		return;
	}

	const payload: Record<string, any> = {
		title: noticeForm.title.trim(),
		status: noticeForm.status,
		impact: noticeForm.impact,
		affected_component_ids: noticeForm.affected_component_ids,
		sync_component_status: noticeForm.sync_component_status,
		notify_subscribers: noticeForm.notify_subscribers,
		is_published: noticeForm.is_published,
	};
	const selectedRev = editingNoticeDraftRevisions.value.find((u) => u.id === noticeForm.publish_update_id);
	if (isDraftToPublic && selectedRev && trimmedMsg === selectedRev.message.trim()) {
		payload.publish_update_id = selectedRev.id;
	} else if (trimmedMsg) {
		payload.initial_message = trimmedMsg;
	} else if (isDraftToPublic && noticeRepublishExisting.value) {
		payload.republish_existing = true;
	}
	if (editingNoticeId.value) {
		if (typeof editingNoticeObj.value?.revision === 'number') {
			payload.expected_revision = editingNoticeObj.value.revision;
		}
		try {
			await statusPageApi.updateNotice(editingNoticeId.value, payload);
			ElMessage.success(
				noticeForm.is_published
					? t('message.bubu.statuspage.noticeUpdatedPublished')
					: t('message.bubu.statuspage.noticeDraftSavedHidden')
			);
		} catch (err: any) {
			if (err?.response?.status === 409) {
				ElMessage.warning(err?.response?.data?.detail || t('message.bubu.statuspage.noticeConflictReload'));
				fetchDetails(selectedPageId.value);
				noticeDialogVisible.value = false;
				return;
			}
			throw err;
		}
	} else {
		payload.status_page = selectedPageId.value;
		await statusPageApi.createNotice(payload);
		ElMessage.success(
			noticeForm.is_published
				? t('message.bubu.statuspage.noticeCreatedPublished')
				: t('message.bubu.statuspage.noticeCreatedDraft')
		);
	}
	noticeDialogVisible.value = false;
	fetchDetails(selectedPageId.value);
}

async function toggleNoticePublish(n: StatusNoticeItem) {
	if (!selectedPageId.value || !canHandle.value) return;
	if (!n.is_published) {
		openEditNotice(n, true);
		return;
	}
	await ElMessageBox.confirm(
		t('message.bubu.statuspage.unpublishConfirm', { title: n.title }),
		t('message.bubu.statuspage.unpublishTitle'),
		{ type: 'warning' }
	);
	try {
		await statusPageApi.updateNotice(n.id, {
			is_published: false,
			sync_component_status: true,
			notify_subscribers: false,
			expected_revision: typeof n.revision === 'number' ? n.revision : undefined,
		});
		ElMessage.success(t('message.bubu.statuspage.unpublishSuccess'));
	} catch (err: any) {
		if (err?.response?.status === 409) {
			ElMessage.warning(err?.response?.data?.detail || t('message.bubu.statuspage.noticeConflictRefresh'));
		} else {
			throw err;
		}
	}
	fetchDetails(selectedPageId.value);
}

function openAddNoticeUpdate(n: StatusNoticeItem) {
	updatingNotice.value = n;
	updateForm.status = n.status;
	updateForm.message = '';
	updateForm.sync_component_status = true;
	updateForm.notify_subscribers = Boolean(n.is_published);
	updateDialogVisible.value = true;
}

async function submitNoticeUpdate() {
	if (!updatingNotice.value || !updateForm.message.trim()) {
		ElMessage.warning(t('message.bubu.statuspage.updateMessageRequired'));
		return;
	}
	const targetNotice = updatingNotice.value;
	const notifyChecked = Boolean(updateForm.notify_subscribers);
	try {
		const res = await statusPageApi.addNoticeUpdate(targetNotice.id, {
			...updateForm,
			expected_revision:
				typeof targetNotice.revision === 'number' ? targetNotice.revision : undefined,
		});
		if (!targetNotice.is_published) {
			ElMessage.success(t('message.bubu.statuspage.updateSavedDraft'));
		} else if (!notifyChecked) {
			ElMessage.success(t('message.bubu.statuspage.updatePostedNoNotify'));
		} else {
			const delivery = res?.subscriber_delivery;
			const queued = Number(delivery?.queued ?? delivery?.sent ?? 0);
			if (queued > 0 && delivery?.task_enqueued === false) {
				ElMessage.warning(t('message.bubu.statuspage.updatePostedQueueDegraded', { count: queued }));
			} else if (queued > 0) {
				ElMessage.success(t('message.bubu.statuspage.updatePostedQueued', { count: queued }));
			} else {
				ElMessage.success(t('message.bubu.statuspage.updatePostedNoSubs'));
			}
		}
		updateDialogVisible.value = false;
		if (selectedPageId.value) await fetchDetails(selectedPageId.value);
	} catch (err: any) {
		if (err?.response?.status === 409) {
			ElMessage.warning(err?.response?.data?.detail || t('message.bubu.statuspage.updateConflict'));
			updateDialogVisible.value = false;
			if (selectedPageId.value) await fetchDetails(selectedPageId.value);
			return;
		}
		throw err;
	}
}

async function deleteNotice(n: StatusNoticeItem) {
	await ElMessageBox.confirm(
		t('message.bubu.statuspage.deleteNoticeConfirm', { title: n.title }),
		t('message.bubu.statuspage.deleteNoticeTitle'),
		{ type: 'warning' }
	);
	await statusPageApi.removeNotice(n.id);
	ElMessage.success(t('message.bubu.statuspage.deletedSuccess'));
	if (selectedPageId.value) fetchDetails(selectedPageId.value);
}

defineExpose({ resetEditorState });
</script>

<template>
	<div>
		<div class="tab-bar" style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
			<el-button v-if="canHandle" type="primary" size="small" @click="openCreateNotice">
				{{ t('message.bubu.statuspage.createNoticeBtn') }}
			</el-button>
			<TableSearchInput
				:model-value="search"
				size="small"
				:placeholder="t('message.bubu.statuspage.noticeSearchPlaceholder')"
				width="220px"
				@update:model-value="(v) => emit('update:search', v)"
				@search="emit('fetch', true)"
			/>
		</div>
		<el-table
			:data="notices"
			border
			:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
			@row-dblclick="(row: StatusNoticeItem) => canHandle && openEditNotice(row)"
		>
			<el-table-column prop="title" :label="t('message.bubu.statuspage.colNoticeTitle')" min-width="200" show-overflow-tooltip />
			<el-table-column :label="t('message.bubu.statuspage.colPublishStatus')" width="96">
				<template #default="{ row }">
					<el-tag size="small" :type="row.is_published ? 'success' : 'info'" effect="plain">
						{{ row.is_published ? t('message.bubu.statuspage.statusPublished') : t('message.bubu.statuspage.statusDraft') }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.statuspage.colStage')" width="138">
				<template #default="{ row }">
					<el-tag size="small" :type="row.status === 'resolved' ? 'success' : 'danger'">
						{{ noticeStageLabel(row.status, row.status_label) }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.statuspage.colImpact')" width="110">
				<template #default="{ row }">
					{{ noticeImpactLabel(row.impact, row.impact_label) }}
				</template>
			</el-table-column>
			<el-table-column :label="t('message.bubu.statuspage.colAffectedComponents')" min-width="160">
				<template #default="{ row }">
					<el-tag
						v-for="c in row.affected_components_info"
						:key="c.id"
						size="small"
						effect="plain"
						style="margin-right: 4px"
					>
						{{ c.name }}
					</el-tag>
				</template>
			</el-table-column>
			<el-table-column prop="linked_incident_no" :label="t('message.bubu.statuspage.colLinkedIncident')" width="145" />
			<el-table-column :label="t('message.bubu.statuspage.colDeliveries')" width="170">
				<template #default="{ row }">
					<div style="display: flex; gap: 4px; align-items: center; flex-wrap: wrap">
						<el-tag
							v-if="(row.delivery_summary?.unknown || 0) > 0"
							size="small"
							type="danger"
							effect="dark"
						>
							{{ t('message.bubu.statuspage.deliveryUnknownBadge', { count: row.delivery_summary.unknown }) }}
						</el-tag>
						<el-tag
							v-if="(row.delivery_summary?.failed || 0) > 0"
							size="small"
							type="warning"
							effect="plain"
						>
							{{ t('message.bubu.statuspage.deliveryFailedBadge', { count: row.delivery_summary.failed }) }}
						</el-tag>
						<el-button link type="primary" size="small" @click.stop="emit('open-deliveries', row)">
							{{ t('message.bubu.statuspage.deliveryDetailBtn') }}
						</el-button>
					</div>
				</template>
			</el-table-column>
			<el-table-column v-if="canHandle" :label="t('message.bubu.statuspage.colActions')" width="245" fixed="right">
				<template #default="{ row }">
					<el-button link type="primary" @click.stop="openEditNotice(row)">
						{{ t('message.bubu.domain.actions.edit') }}
					</el-button>
					<el-button link type="primary" @click.stop="openAddNoticeUpdate(row)">
						{{ t('message.bubu.statuspage.addUpdateBtn') }}
					</el-button>
					<el-button
						link
						:type="row.is_published ? 'warning' : 'success'"
						@click.stop="toggleNoticePublish(row)"
					>
						{{ row.is_published ? t('message.bubu.statuspage.unpublishBtn') : t('message.bubu.statuspage.publishBtn') }}
					</el-button>
					<el-button link type="danger" @click.stop="deleteNotice(row)">
						{{ t('message.bubu.domain.actions.delete') }}
					</el-button>
				</template>
			</el-table-column>
		</el-table>
		<PaginationBar
			:page="page"
			:page-size="pageSize"
			:total="total"
			@update:page="(v) => emit('update:page', v)"
			@update:page-size="(v) => emit('update:pageSize', v)"
			@change="emit('fetch', false)"
		/>

		<el-dialog
			v-model="noticeDialogVisible"
			:title="editingNoticeId ? t('message.bubu.statuspage.noticeDialogEditTitle') : t('message.bubu.statuspage.noticeDialogCreateTitle')"
			width="680px"
		>
			<el-form label-width="130px">
				<el-form-item :label="t('message.bubu.statuspage.fieldNoticeTitle')" required>
					<el-input v-model="noticeForm.title" :placeholder="t('message.bubu.statuspage.fieldNoticeTitlePlaceholder')" />
				</el-form-item>
				<el-row :gutter="12">
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.statuspage.fieldNoticeStage')">
							<el-select v-model="noticeForm.status" style="width: 100%">
								<el-option v-for="o in noticeStatusOptions" :key="o.value" :label="o.label" :value="o.value" />
							</el-select>
						</el-form-item>
					</el-col>
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.statuspage.fieldNoticeImpact')">
							<el-select v-model="noticeForm.impact" style="width: 100%">
								<el-option v-for="o in impactOptions" :key="o.value" :label="o.label" :value="o.value" />
							</el-select>
						</el-form-item>
					</el-col>
				</el-row>
				<el-form-item :label="t('message.bubu.statuspage.fieldAffectedComponents')">
					<el-select
						v-model="noticeForm.affected_component_ids"
						multiple
						filterable
						remote
						reserve-keyword
						:remote-method="searchNoticeComponents"
						:loading="compSelectorLoading"
						:placeholder="t('message.bubu.statuspage.compSelectPlaceholder')"
						style="width: 100%"
					>
						<el-option
							v-for="c in allPageComponents"
							:key="c.id"
							:label="`${c.group_name ? `${c.group_name} / ` : ''}${c.name}${c.is_active === false ? t('message.bubu.statuspage.compDisabledTag') : ''}`"
							:value="c.id"
						/>
					</el-select>
					<div v-if="compSelectorError" style="margin-top: 4px; font-size: 12px; color: #dc2626">
						{{ compSelectorError }}
						<el-button link type="primary" size="small" @click="searchNoticeComponents('')">
							{{ t('message.bubu.domain.actions.retry') }}
						</el-button>
					</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldPublishMode')">
					<el-switch
						v-model="noticeForm.is_published"
						:active-text="t('message.bubu.statuspage.publishSwitchActive')"
						:inactive-text="t('message.bubu.statuspage.publishSwitchInactive')"
					/>
				</el-form-item>
				<el-form-item
					v-if="editingNoticeDraftRevisions.length > 1 && editingNoticeObj && !editingNoticeObj.is_published"
					:label="t('message.bubu.statuspage.fieldDraftRevision')"
				>
					<el-select
						:model-value="noticeForm.publish_update_id"
						style="width: 100%"
						:placeholder="t('message.bubu.statuspage.draftRevisionPlaceholder')"
						@change="applyDraftRevisionToEditor"
					>
						<el-option
							v-for="(rev, idx) in editingNoticeDraftRevisions"
							:key="rev.id"
							:label="
								t('message.bubu.statuspage.draftRevisionOption', {
									index: editingNoticeDraftRevisions.length - idx,
									time: rev.created_at.slice(0, 19).replace('T', ' '),
									excerpt: rev.message.slice(0, 42),
								})
							"
							:value="rev.id"
						/>
					</el-select>
				</el-form-item>
				<el-form-item
					:label="
						editingNoticeObj && !editingNoticeObj.is_published
							? t('message.bubu.statuspage.fieldMessageFinal')
							: editingNoticeId
							? t('message.bubu.statuspage.fieldMessageAppend')
							: t('message.bubu.statuspage.fieldMessageInitial')
					"
					:required="!editingNoticeId"
				>
					<el-input
						v-model="noticeForm.initial_message"
						type="textarea"
						:rows="4"
						:placeholder="
							editingNoticeObj && !editingNoticeObj.is_published
								? t('message.bubu.statuspage.fieldMessageFinalPlaceholder')
								: editingNoticeId
								? t('message.bubu.statuspage.fieldMessageAppendPlaceholder')
								: t('message.bubu.statuspage.fieldMessageInitialPlaceholder')
						"
					/>
				</el-form-item>
				<el-alert
					v-if="noticeDetailError"
					type="error"
					:closable="false"
					show-icon
					style="margin-bottom: 12px"
				>
					<template #title>
						<span>{{ noticeDetailError }}</span>
						<el-button link type="primary" size="small" style="margin-left: 8px" @click="retryLoadEditingNotice">
							{{ t('message.bubu.statuspage.retryLoadDetailBtn') }}
						</el-button>
					</template>
				</el-alert>
				<el-form-item
					v-if="editingNoticeObj && !editingNoticeObj.is_published && noticeForm.is_published && editingNoticePublicUpdates.length > 0 && !noticeForm.initial_message.trim()"
					:label="t('message.bubu.statuspage.fieldRepublishExisting')"
				>
					<el-checkbox v-model="noticeRepublishExisting">
						{{ t('message.bubu.statuspage.republishExistingCheck') }}
					</el-checkbox>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldLinkageOptions')">
					<el-checkbox v-model="noticeForm.sync_component_status">
						{{ t('message.bubu.statuspage.syncComponentCheck') }}
					</el-checkbox>
					<el-checkbox
						v-model="noticeForm.notify_subscribers"
						:disabled="Boolean(editingNoticeObj && editingNoticeObj.is_published && !noticeForm.initial_message.trim())"
					>
						{{ t('message.bubu.statuspage.notifySubscribersCheck') }}
					</el-checkbox>
				</el-form-item>
			</el-form>
			<div v-if="noticeForm.is_published" class="public-preview-box">
				<div class="public-preview-head">
					<b>{{ t('message.bubu.statuspage.previewBoxTitle') }}</b>
					<el-tag v-if="editingNoticeDraftRevisions.length > 0" size="small" type="info" effect="plain">
						{{
							t('message.bubu.statuspage.previewHiddenDrafts', {
								count: Math.max(
									0,
									editingNoticeDraftRevisions.length - (editingNoticeObj && !editingNoticeObj.is_published ? 1 : 0)
								),
							})
						}}
					</el-tag>
				</div>
				<div class="public-preview-title">{{ noticeForm.title || t('message.bubu.statuspage.previewUntitled') }}</div>
				<div class="public-preview-meta">
					{{
						t('message.bubu.statuspage.previewAffectedComponents', {
							names: noticePreviewComponentNames.length
								? noticePreviewComponentNames.join(t('message.bubu.statuspage.listSeparator'))
								: t('message.bubu.statuspage.previewNoComponents'),
						})
					}}
				</div>
				<div v-if="noticeForm.initial_message.trim()" class="public-preview-entry">
					<el-tag size="small" type="success" effect="plain">
						{{ t('message.bubu.statuspage.previewCurrentEntryTag') }}
					</el-tag>
					<span>{{ noticeForm.initial_message.trim() }}</span>
				</div>
				<div v-for="u in editingNoticePublicUpdates" :key="u.id" class="public-preview-entry">
					<el-tag size="small" type="info" effect="plain">
						{{ t('message.bubu.statuspage.previewExistingEntryTag') }}
					</el-tag>
					<span>{{ u.message }}</span>
				</div>
			</div>
			<template #footer>
				<el-button @click="noticeDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button
					type="primary"
					:loading="noticeDetailLoading"
					:disabled="noticeDetailLoading || Boolean(noticeDetailError)"
					@click="submitNotice"
				>
					{{
						editingNoticeId
							? noticeForm.is_published
								? t('message.bubu.statuspage.submitEditPublish')
								: t('message.bubu.statuspage.submitEditDraft')
							: noticeForm.is_published
							? t('message.bubu.statuspage.submitCreatePublish')
							: t('message.bubu.statuspage.submitCreateDraft')
					}}
				</el-button>
			</template>
		</el-dialog>

		<el-dialog v-model="updateDialogVisible" :title="t('message.bubu.statuspage.updateDialogTitle')" width="560px">
			<el-form label-width="115px">
				<el-form-item :label="t('message.bubu.statuspage.fieldLatestStage')">
					<el-select v-model="updateForm.status" style="width: 100%">
						<el-option v-for="o in noticeStatusOptions" :key="o.value" :label="o.label" :value="o.value" />
					</el-select>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldUpdateMessage')" required>
					<el-input
						v-model="updateForm.message"
						type="textarea"
						:rows="4"
						:placeholder="t('message.bubu.statuspage.fieldUpdateMessagePlaceholder')"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldLinkageOptions')">
					<el-checkbox v-model="updateForm.sync_component_status">
						{{ t('message.bubu.statuspage.syncRecoverCheck') }}
					</el-checkbox>
					<el-checkbox v-model="updateForm.notify_subscribers">
						{{ t('message.bubu.statuspage.notifySubShortCheck') }}
					</el-checkbox>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="updateDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitNoticeUpdate">{{ t('message.bubu.statuspage.submitUpdateBtn') }}</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.tab-bar {
	margin-bottom: 10px;
}
.public-preview-box {
	margin-top: 8px;
	padding: 12px 14px;
	border: 1px solid var(--ah-tint-info-border, #dbeafe);
	background: var(--ah-surface-subtle, #f8fafc);
	border-radius: 6px;
}
.public-preview-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	font-size: 13px;
	color: var(--ah-tint-info-fg, #1e3a8a);
	margin-bottom: 6px;
}
.public-preview-title {
	font-weight: 600;
	font-size: 14px;
	color: var(--ah-ink-strong, #111827);
}
.public-preview-meta {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin: 4px 0 8px;
}
.public-preview-entry {
	display: flex;
	align-items: flex-start;
	gap: 8px;
	font-size: 13px;
	color: var(--ah-ink-secondary, #374151);
	margin-top: 6px;
	white-space: pre-wrap;
}
</style>
