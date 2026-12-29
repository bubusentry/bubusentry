<script setup lang="ts">
import { computed, onActivated, onMounted, reactive, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { notificationApi, type NotificationChannelItem } from '/@/api/bubusentry/oncall';
import {
	statusPageApi,
	type ComponentStatus,
	type StatusComponentItem,
	type StatusNoticeItem,
	type StatusPageAccessMode,
	type StatusPageItem,
	type StatusSubscriberItem,
} from '/@/api/bubusentry/statuspage';
import { useWorkspaceStore } from '/@/stores/workspace';
import { useRouteTab } from '/@/composables/useRouteTab';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import StatusPageComponentsTab from './StatusPageComponentsTab.vue';
import StatusPageNoticesTab from './StatusPageNoticesTab.vue';
import StatusPageSubscribersTab from './StatusPageSubscribersTab.vue';
import StatusPageDeliveryDrawer from './StatusPageDeliveryDrawer.vue';

const { t } = useI18n();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);
const emailChannels = ref<NotificationChannelItem[]>([]);

const loading = ref(false);
const pages = ref<StatusPageItem[]>([]);
const pagePagination = reactive({ page: 1, pageSize: 20, total: 0 });
const selectedPageId = ref<number | null>(null);
const selectedPage = computed(() => pages.value.find((p) => p.id === selectedPageId.value) || null);
const activeTab = useRouteTab<'components' | 'notices' | 'subscribers'>('components', [
	'components',
	'notices',
	'subscribers',
]);

const components = ref<StatusComponentItem[]>([]);
const allPageComponents = ref<StatusComponentItem[]>([]);
const compSelectorLoading = ref(false);
const compSelectorError = ref('');
const notices = ref<StatusNoticeItem[]>([]);
const subscribers = ref<StatusSubscriberItem[]>([]);
const compPagination = reactive({ page: 1, pageSize: 20, total: 0 });
const noticePagination = reactive({ page: 1, pageSize: 20, total: 0 });
const subPagination = reactive({ page: 1, pageSize: 20, total: 0 });
const compSearch = ref('');
const noticeSearch = ref('');
const subSearch = ref('');
const detailLoading = ref(false);

let pageScopeGen = 0;
let compSearchGen = 0;

const noticesTabRef = ref<InstanceType<typeof StatusPageNoticesTab> | null>(null);
const deliveryDrawerRef = ref<InstanceType<typeof StatusPageDeliveryDrawer> | null>(null);

const pageDialogVisible = ref(false);
const editingPageId = ref<number | null>(null);
const pageForm = reactive({
	name: '',
	slug: '',
	title: '',
	subtitle: '',
	logo_url: '',
	footer_text: '',
	access_mode: 'public' as StatusPageAccessMode,
	access_password: '',
	email_channel: null as number | null,
	auto_show_maintenance: true,
	rss_enabled: true,
	is_active: true,
});

const accessModeLabel = computed<Record<StatusPageAccessMode, { label: string; type: 'success' | 'warning' | 'info' }>>(
	() => ({
		public: { label: t('message.bubu.statuspage.accessPublic'), type: 'success' },
		password: { label: t('message.bubu.statuspage.accessPassword'), type: 'warning' },
		authenticated: { label: t('message.bubu.statuspage.accessAuthenticated'), type: 'info' },
	})
);

const compStatusOptions = computed<Array<{ value: ComponentStatus; label: string; type: any }>>(() => [
	{ value: 'operational', label: t('message.bubu.statuspage.compOperational'), type: 'success' },
	{ value: 'degraded', label: t('message.bubu.statuspage.compDegraded'), type: 'warning' },
	{ value: 'partial_outage', label: t('message.bubu.statuspage.compPartialOutage'), type: 'warning' },
	{ value: 'major_outage', label: t('message.bubu.statuspage.compMajorOutage'), type: 'danger' },
	{ value: 'maintenance', label: t('message.bubu.statuspage.compMaintenance'), type: 'primary' },
]);

function openPublicPreview(p: StatusPageItem) {
	const href = `${window.location.origin}/#/status/${p.slug}`;
	window.open(href, '_blank', 'noopener,noreferrer');
}

async function copyPublicUrl(p: StatusPageItem) {
	const href = `${window.location.origin}/#/status/${p.slug}`;
	try {
		await navigator.clipboard.writeText(href);
		ElMessage.success(t('message.bubu.statuspage.urlCopied'));
	} catch {
		ElMessage.info(href);
	}
}

function resetSelectedPageCaches() {
	pageScopeGen += 1;
	compSearchGen += 1;
	noticesTabRef.value?.resetEditorState();
	deliveryDrawerRef.value?.reset();
	components.value = [];
	allPageComponents.value = [];
	notices.value = [];
	subscribers.value = [];
	compSelectorLoading.value = false;
	compSelectorError.value = '';
	compPagination.total = 0;
	noticePagination.total = 0;
	subPagination.total = 0;
}

async function fetchPages() {
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqWsId) {
		selectedPageId.value = null;
		pages.value = [];
		pagePagination.total = 0;
		resetSelectedPageCaches();
		return;
	}
	const prevPageId = selectedPageId.value;
	loading.value = true;
	try {
		const res = await statusPageApi.listPages({
			page: pagePagination.page,
			page_size: pagePagination.pageSize,
		});
		if (reqWsId !== workspaceStore.activeWorkspaceId) return;
		pages.value = res.results || [];
		pagePagination.total = res.count || 0;
		if (pages.value.length > 0 && !pages.value.some((p) => p.id === selectedPageId.value)) {
			selectedPageId.value = pages.value[0].id;
			compPagination.page = 1;
			noticePagination.page = 1;
			subPagination.page = 1;
			resetSelectedPageCaches();
		} else if (pages.value.length === 0) {
			selectedPageId.value = null;
			resetSelectedPageCaches();
		} else if (selectedPageId.value !== prevPageId) {
			resetSelectedPageCaches();
		}
		if (selectedPageId.value) await fetchDetails(selectedPageId.value);
	} finally {
		if (reqWsId === workspaceStore.activeWorkspaceId) {
			loading.value = false;
		}
	}
}

function mergeComponentOptions(
	items: Array<Partial<StatusComponentItem> & { id: number; name: string }>,
	explicitSourcePageId?: number | null
) {
	const activePageId = selectedPageId.value;
	if (!activePageId) {
		allPageComponents.value = [];
		return;
	}
	const map = new Map<number, StatusComponentItem>();
	for (const c of allPageComponents.value) {
		if (c.status_page === activePageId) {
			map.set(c.id, c);
		}
	}
	for (const c of items) {
		const itemPageId = c.status_page ?? explicitSourcePageId ?? 0;
		if (!itemPageId || itemPageId !== activePageId) continue;
		const prev = map.get(c.id);
		map.set(c.id, {
			id: c.id,
			workspace: c.workspace ?? prev?.workspace ?? 0,
			status_page: itemPageId,
			group_name: c.group_name ?? prev?.group_name ?? '',
			name: c.name,
			description: c.description ?? prev?.description ?? '',
			status: (c.status as ComponentStatus) ?? prev?.status ?? 'operational',
			status_label: c.status_label ?? prev?.status_label ?? '',
			sort_order: c.sort_order ?? prev?.sort_order ?? 100,
			is_active: c.is_active ?? prev?.is_active ?? true,
		});
	}
	allPageComponents.value = Array.from(map.values());
}

async function searchNoticeComponents(query = '') {
	const reqPageId = selectedPageId.value;
	const reqWsId = workspaceStore.activeWorkspaceId;
	if (!reqPageId || !reqWsId) return;
	compSearchGen += 1;
	const myGen = compSearchGen;
	compSelectorLoading.value = true;
	compSelectorError.value = '';
	try {
		const res = await statusPageApi.listComponents({
			status_page: reqPageId,
			search: query.trim() || undefined,
			page: 1,
			page_size: 50,
		});
		if (
			myGen !== compSearchGen ||
			reqPageId !== selectedPageId.value ||
			reqWsId !== workspaceStore.activeWorkspaceId
		) {
			return;
		}
		mergeComponentOptions(res.results || []);
	} catch (err: any) {
		if (myGen === compSearchGen && reqPageId === selectedPageId.value) {
			compSelectorError.value = err?.message || t('message.bubu.statuspage.compLoadFailed');
		}
	} finally {
		if (myGen === compSearchGen) {
			compSelectorLoading.value = false;
		}
	}
}

async function fetchComponents(pageId: number, resetPage = false) {
	if (resetPage) compPagination.page = 1;
	const reqWsId = workspaceStore.activeWorkspaceId;
	const myScopeGen = pageScopeGen;
	compSelectorError.value = '';
	const cRes = await statusPageApi.listComponents({
		status_page: pageId,
		page: compPagination.page,
		page_size: compPagination.pageSize,
		search: compSearch.value.trim() || undefined,
	});
	if (
		myScopeGen !== pageScopeGen ||
		pageId !== selectedPageId.value ||
		reqWsId !== workspaceStore.activeWorkspaceId
	) {
		return;
	}
	components.value = cRes.results || [];
	compPagination.total = cRes.count || 0;
	mergeComponentOptions(cRes.results || []);
}

async function fetchNotices(pageId: number, resetPage = false) {
	if (resetPage) noticePagination.page = 1;
	const reqWsId = workspaceStore.activeWorkspaceId;
	const myScopeGen = pageScopeGen;
	const nRes = await statusPageApi.listNotices({
		status_page: pageId,
		page: noticePagination.page,
		page_size: noticePagination.pageSize,
		search: noticeSearch.value.trim() || undefined,
	});
	if (
		myScopeGen !== pageScopeGen ||
		pageId !== selectedPageId.value ||
		reqWsId !== workspaceStore.activeWorkspaceId
	) {
		return;
	}
	notices.value = nRes.results || [];
	noticePagination.total = nRes.count || 0;
}

async function fetchSubscribers(pageId: number, resetPage = false) {
	if (resetPage) subPagination.page = 1;
	const reqWsId = workspaceStore.activeWorkspaceId;
	const myScopeGen = pageScopeGen;
	const sRes = await statusPageApi.listSubscribers({
		status_page: pageId,
		page: subPagination.page,
		page_size: subPagination.pageSize,
		search: subSearch.value.trim() || undefined,
	});
	if (
		myScopeGen !== pageScopeGen ||
		pageId !== selectedPageId.value ||
		reqWsId !== workspaceStore.activeWorkspaceId
	) {
		return;
	}
	subscribers.value = sRes.results || [];
	subPagination.total = sRes.count || 0;
}

async function fetchDetails(pageId: number) {
	const myScopeGen = pageScopeGen;
	detailLoading.value = true;
	try {
		await Promise.all([fetchComponents(pageId), fetchNotices(pageId), fetchSubscribers(pageId)]);
	} finally {
		if (myScopeGen === pageScopeGen) {
			detailLoading.value = false;
		}
	}
}

function selectPage(id: number) {
	if (selectedPageId.value === id) return;
	selectedPageId.value = id;
	compPagination.page = 1;
	noticePagination.page = 1;
	subPagination.page = 1;
	resetSelectedPageCaches();
	fetchDetails(id);
}

async function fetchEmailChannels() {
	if (!workspaceStore.activeWorkspaceId) {
		emailChannels.value = [];
		return;
	}
	try {
		const res = await notificationApi.listChannels({ capability: 'push_email', page_size: 100 });
		emailChannels.value = res.results || [];
	} catch {
		emailChannels.value = [];
	}
}

function openCreatePage() {
	if (!canConfigure.value) return;
	fetchEmailChannels();
	editingPageId.value = null;
	pageForm.name = '';
	pageForm.slug = '';
	pageForm.title = '';
	pageForm.subtitle = '';
	pageForm.logo_url = '';
	pageForm.footer_text = '';
	pageForm.access_mode = 'public';
	pageForm.access_password = '';
	pageForm.email_channel = null;
	pageForm.auto_show_maintenance = true;
	pageForm.rss_enabled = true;
	pageForm.is_active = true;
	pageDialogVisible.value = true;
}

function openEditPage(p: StatusPageItem) {
	if (!canConfigure.value) return;
	fetchEmailChannels();
	editingPageId.value = p.id;
	pageForm.name = p.name;
	pageForm.slug = p.slug;
	pageForm.title = p.title;
	pageForm.subtitle = p.subtitle || '';
	pageForm.logo_url = p.logo_url || '';
	pageForm.footer_text = p.footer_text || '';
	pageForm.access_mode = p.access_mode;
	pageForm.access_password = '';
	pageForm.email_channel = p.email_channel ?? null;
	pageForm.auto_show_maintenance = p.auto_show_maintenance;
	pageForm.rss_enabled = p.rss_enabled;
	pageForm.is_active = p.is_active;
	pageDialogVisible.value = true;
}

async function submitPage() {
	if (!pageForm.name.trim() || !pageForm.slug.trim() || !pageForm.title.trim()) {
		ElMessage.warning(t('message.bubu.statuspage.pageRequiredFields'));
		return;
	}
	const payload: Record<string, any> = {
		name: pageForm.name.trim(),
		slug: pageForm.slug.trim(),
		title: pageForm.title.trim(),
		subtitle: pageForm.subtitle.trim(),
		logo_url: pageForm.logo_url.trim(),
		footer_text: pageForm.footer_text.trim(),
		access_mode: pageForm.access_mode,
		email_channel: pageForm.email_channel ?? null,
		auto_show_maintenance: pageForm.auto_show_maintenance,
		rss_enabled: pageForm.rss_enabled,
		is_active: pageForm.is_active,
	};
	if (pageForm.access_password.trim()) {
		payload.access_password = pageForm.access_password.trim();
	}
	if (editingPageId.value) {
		await statusPageApi.updatePage(editingPageId.value, payload);
		ElMessage.success(t('message.bubu.statuspage.pageUpdated'));
	} else {
		const created = await statusPageApi.createPage(payload);
		selectedPageId.value = created.id;
		ElMessage.success(t('message.bubu.statuspage.pageCreated'));
	}
	pageDialogVisible.value = false;
	await fetchPages();
}

async function deletePage(p: StatusPageItem) {
	await ElMessageBox.confirm(
		t('message.bubu.statuspage.deletePageConfirm', { name: p.name }),
		t('message.bubu.statuspage.deletePageTitle'),
		{ type: 'warning' }
	);
	await statusPageApi.removePage(p.id);
	ElMessage.success(t('message.bubu.statuspage.deletedSuccess'));
	await fetchPages();
}

watch(
	() => workspaceStore.activeWorkspaceId,
	() => {
		selectedPageId.value = null;
		pages.value = [];
		pagePagination.page = 1;
		pagePagination.total = 0;
		resetSelectedPageCaches();
		fetchPages();
		fetchEmailChannels();
	}
);

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await Promise.all([fetchPages(), fetchEmailChannels()]);
});

onActivated(() => {
	if (workspaceStore.activeWorkspaceId) {
		fetchEmailChannels();
	}
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.statuspage.pageTitle') }}</h2>
				<p class="page-desc">{{ t('message.bubu.statuspage.pageDesc') }}</p>
			</div>
			<el-button v-if="canConfigure" type="primary" @click="openCreatePage">
				{{ t('message.bubu.statuspage.newPageBtn') }}
			</el-button>
		</header>

		<div class="sp-admin-shell" v-loading="loading">
			<aside class="sp-sidebar">
				<div class="sidebar-title">{{ t('message.bubu.statuspage.sidebarTitle', { count: pagePagination.total }) }}</div>
				<div
					v-for="p in pages"
					:key="p.id"
					class="sp-list-item"
					:class="{ active: selectedPageId === p.id }"
					@click="selectPage(p.id)"
					@dblclick="canConfigure && openEditPage(p)"
				>
					<div class="sp-item-top">
						<b>{{ p.name }}</b>
						<el-tag size="small" :type="accessModeLabel[p.access_mode]?.type || 'info'" effect="plain">
							{{ accessModeLabel[p.access_mode]?.label || p.access_mode }}
						</el-tag>
					</div>
					<div class="sp-item-slug mono">/status/{{ p.slug }}</div>
					<div class="sp-item-foot">
						<span>
							{{ t('message.bubu.statuspage.itemStats', { components: p.component_count, subscribers: p.subscriber_count }) }}
						</span>
						<div @click.stop>
							<el-button link size="small" type="primary" @click="openPublicPreview(p)">
								{{ t('message.bubu.statuspage.previewShort') }}
							</el-button>
							<el-button v-if="canConfigure" link size="small" type="primary" @click="openEditPage(p)">
								{{ t('message.bubu.domain.actions.edit') }}
							</el-button>
							<el-button v-if="canConfigure" link size="small" type="danger" @click="deletePage(p)">
								{{ t('message.bubu.domain.actions.delete') }}
							</el-button>
						</div>
					</div>
				</div>
				<el-empty v-if="pages.length === 0" :description="t('message.bubu.statuspage.emptyPages')" :image-size="56" />
				<PaginationBar
					v-model:page="pagePagination.page"
					v-model:page-size="pagePagination.pageSize"
					:total="pagePagination.total"
					small
					hide-on-single-page
					@change="fetchPages"
				/>
			</aside>

			<main class="sp-main" v-loading="detailLoading">
				<template v-if="selectedPage">
					<div class="selected-banner">
						<div>
							<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
								<b style="font-size: 16px">{{ selectedPage.title }}</b>
								<el-tag size="small" :type="accessModeLabel[selectedPage.access_mode]?.type">
									{{ accessModeLabel[selectedPage.access_mode]?.label }}
								</el-tag>
								<el-tag v-if="selectedPage.auto_show_maintenance" size="small" type="info" effect="plain">
									{{ t('message.bubu.statuspage.linkedMaintenanceTag') }}
								</el-tag>
							</div>
							<div class="mono" style="margin-top: 4px; color: var(--ah-ink-muted, #64748b)">
								/#/status/{{ selectedPage.slug }}
							</div>
						</div>
						<div style="display: flex; gap: 8px">
							<el-button size="small" @click="copyPublicUrl(selectedPage)">
								{{ t('message.bubu.statuspage.copyUrlBtn') }}
							</el-button>
							<el-button size="small" type="primary" plain @click="openPublicPreview(selectedPage)">
								{{ t('message.bubu.statuspage.openPreviewBtn') }}
							</el-button>
						</div>
					</div>

					<el-tabs v-model="activeTab" class="sp-tabs">
						<el-tab-pane :label="t('message.bubu.statuspage.tabComponents', { count: compPagination.total })" name="components">
							<StatusPageComponentsTab
								v-model:page="compPagination.page"
								v-model:page-size="compPagination.pageSize"
								v-model:search="compSearch"
								:selected-page-id="selectedPageId"
								:components="components"
								:total="compPagination.total"
								:can-handle="canHandle"
								:comp-status-options="compStatusOptions"
								@fetch="(reset) => selectedPageId && fetchComponents(selectedPageId, reset)"
								@refresh-details="() => selectedPageId && fetchDetails(selectedPageId)"
							/>
						</el-tab-pane>

						<el-tab-pane :label="t('message.bubu.statuspage.tabNotices', { count: noticePagination.total })" name="notices">
							<StatusPageNoticesTab
								ref="noticesTabRef"
								v-model:page="noticePagination.page"
								v-model:page-size="noticePagination.pageSize"
								v-model:search="noticeSearch"
								:selected-page-id="selectedPageId"
								:notices="notices"
								:all-page-components="allPageComponents"
								:comp-selector-loading="compSelectorLoading"
								:comp-selector-error="compSelectorError"
								:total="noticePagination.total"
								:can-handle="canHandle"
								:search-notice-components="searchNoticeComponents"
								:merge-component-options="mergeComponentOptions"
								@fetch="(reset) => selectedPageId && fetchNotices(selectedPageId, reset)"
								@refresh-details="() => selectedPageId && fetchDetails(selectedPageId)"
								@open-deliveries="(n) => deliveryDrawerRef?.open(n)"
							/>
						</el-tab-pane>

						<el-tab-pane :label="t('message.bubu.statuspage.tabSubscribers', { count: subPagination.total })" name="subscribers">
							<StatusPageSubscribersTab
								v-model:page="subPagination.page"
								v-model:page-size="subPagination.pageSize"
								v-model:search="subSearch"
								:selected-page-id="selectedPageId"
								:selected-page="selectedPage"
								:subscribers="subscribers"
								:total="subPagination.total"
								:can-configure="canConfigure"
								@fetch="(reset) => selectedPageId && fetchSubscribers(selectedPageId, reset)"
								@refresh-details="() => selectedPageId && fetchDetails(selectedPageId)"
								@edit-page="openEditPage"
							/>
						</el-tab-pane>
					</el-tabs>
				</template>
				<el-empty v-else :description="t('message.bubu.statuspage.emptySelection')" :image-size="72" />
			</main>
		</div>

		<el-dialog
			v-model="pageDialogVisible"
			:title="editingPageId ? t('message.bubu.statuspage.pageDialogEditTitle') : t('message.bubu.statuspage.pageDialogCreateTitle')"
			width="640px"
		>
			<el-form label-width="135px">
				<el-form-item :label="t('message.bubu.statuspage.fieldPageName')" required>
					<el-input v-model="pageForm.name" :placeholder="t('message.bubu.statuspage.fieldPageNamePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldSlug')" required>
					<el-input v-model="pageForm.slug" :placeholder="t('message.bubu.statuspage.fieldSlugPlaceholder')" />
					<div class="field-help">{{ t('message.bubu.statuspage.fieldSlugHelp') }}</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldPageTitle')" required>
					<el-input v-model="pageForm.title" :placeholder="t('message.bubu.statuspage.fieldPageTitlePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldSubtitle')">
					<el-input v-model="pageForm.subtitle" :placeholder="t('message.bubu.statuspage.fieldSubtitlePlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldAccessMode')">
					<el-radio-group v-model="pageForm.access_mode">
						<el-radio value="public">{{ t('message.bubu.statuspage.accessPublic') }}</el-radio>
						<el-radio value="password">{{ t('message.bubu.statuspage.accessPassword') }}</el-radio>
						<el-radio value="authenticated">{{ t('message.bubu.statuspage.accessAuthenticatedRadio') }}</el-radio>
					</el-radio-group>
				</el-form-item>
				<el-form-item v-if="pageForm.access_mode === 'password'" :label="t('message.bubu.statuspage.fieldAccessPassword')">
					<el-input
						v-model="pageForm.access_password"
						type="password"
						show-password
						:placeholder="
							editingPageId
								? t('message.bubu.statuspage.fieldPasswordKeepPlaceholder')
								: t('message.bubu.statuspage.fieldPasswordSetPlaceholder')
						"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldLogoUrl')">
					<el-input v-model="pageForm.logo_url" :placeholder="t('message.bubu.statuspage.fieldLogoUrlPlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldFooterText')">
					<el-input v-model="pageForm.footer_text" :placeholder="t('message.bubu.statuspage.fieldFooterTextPlaceholder')" />
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldEmailChannel')">
					<div style="width: 100%">
						<el-select
							v-model="pageForm.email_channel"
							clearable
							filterable
							:placeholder="t('message.bubu.statuspage.fieldEmailChannelPlaceholder')"
							style="width: 100%"
						>
							<el-option
								v-for="ch in emailChannels"
								:key="ch.id"
								:label="`${ch.name}${ch.is_active ? '' : t('message.bubu.statuspage.channelDisabledSuffix')}`"
								:value="ch.id"
							/>
						</el-select>
						<div class="field-help field-help-row">
							<span>{{ t('message.bubu.statuspage.fieldEmailChannelHelp') }}</span>
							<el-button
								link
								type="primary"
								size="small"
								@click="router.push({ path: '/bubusentry/notifications', query: { tab: 'channels' } })"
							>
								{{ t('message.bubu.statuspage.goConfigEmailChannelBtn') }}
							</el-button>
						</div>
					</div>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldAutoMaintenance')">
					<el-switch
						v-model="pageForm.auto_show_maintenance"
						:active-text="t('message.bubu.statuspage.fieldAutoMaintenanceText')"
					/>
				</el-form-item>
				<el-form-item :label="t('message.bubu.statuspage.fieldRssEnabled')">
					<el-switch v-model="pageForm.rss_enabled" />
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="pageDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitPage">
					{{ editingPageId ? t('message.bubu.statuspage.saveChangesBtn') : t('message.bubu.statuspage.createPageSubmitBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<StatusPageDeliveryDrawer
			ref="deliveryDrawerRef"
			:can-handle="canHandle"
			:get-page-scope-gen="() => pageScopeGen"
			@refresh-notices="() => selectedPageId && fetchNotices(selectedPageId)"
		/>
	</div>
</template>

<style scoped lang="scss">
.bubusentry-page {
	padding: 20px;
	background: var(--ah-bg, #f6f7f9);
	min-height: calc(100vh - 84px);
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	margin-bottom: 14px;
	gap: 16px;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #6b7280);
}
.sp-admin-shell {
	display: grid;
	grid-template-columns: 300px 1fr;
	gap: 14px;
	align-items: start;
}
@container bubu-main (max-width: 1360px) { .sp-admin-shell { grid-template-columns: 240px minmax(0, 1fr); gap: 12px; } }
@container bubu-main (max-width: 960px) { .sp-admin-shell { grid-template-columns: 1fr; } }
.sp-sidebar {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 12px;
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.sidebar-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #374151);
}
.sp-list-item {
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 10px;
	cursor: pointer;
	&:hover {
		border-color: var(--ah-tint-info-border, #93c5fd);
		background: var(--ah-surface-subtle, #f8fafc);
	}
	&.active {
		border-color: #3b82f6;
		background: var(--ah-tint-info-bg, #eff6ff);
	}
}
.sp-item-top {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 6px;
	font-size: 13px;
}
.sp-item-slug {
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
	margin-top: 4px;
}
.sp-item-foot {
	display: flex;
	justify-content: space-between;
	align-items: center;
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 6px;
}
.sp-main {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 16px;
	min-width: 0;
}
.selected-banner {
	display: flex;
	justify-content: space-between;
	align-items: center;
	padding-bottom: 12px;
	border-bottom: 1px solid var(--ah-border-subtle, #f1f5f9);
	margin-bottom: 12px;
	gap: 12px;
	flex-wrap: wrap;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.5;
	color: var(--ah-ink-muted, #64748b);
}
.field-help-row {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.mono {
	font-family: 'JetBrains Mono', Menlo, monospace;
	font-size: 12px;
}
</style>
