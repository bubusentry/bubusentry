<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	notificationApi,
	type ChannelPluginManifest,
	type GatewaySessionItem,
	type NotificationChannelItem,
	type NotificationTemplateItem,
} from '/@/api/bubusentry/oncall';
import CollapsibleCatalogSection from '/@/components/bubusentry/CollapsibleCatalogSection.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import PluginCatalogCard from '/@/components/bubusentry/PluginCatalogCard.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import {
	pluginDescription,
	pluginFieldHelp,
	pluginFieldLabel,
	pluginFieldOptionLabel,
	pluginFieldPlaceholder,
	pluginName,
} from '/@/utils/pluginI18n';

const props = defineProps<{
	plugins: ChannelPluginManifest[];
	pluginMap: Record<string, ChannelPluginManifest>;
	templates: NotificationTemplateItem[];
	templateEventLabel: Record<string, string>;
	canConfigure: boolean;
	getChannelAccent: (channelType: string, mode?: string) => { color: string; badge: string };
	getChannelCallbackMeta: (row: NotificationChannelItem) => { label: string; url: string } | null;
	copyText: (text: string) => void;
}>();

const emit = defineEmits<{
	(e: 'channels-updated', list: NotificationChannelItem[], total: number): void;
	(e: 'logs-refresh'): void;
	(e: 'request-plugins'): void;
}>();

const { t } = useI18n();

const loading = ref(false);
const channels = ref<NotificationChannelItem[]>([]);
const channelsTotal = ref(0);
const channelsPage = ref(1);
const channelsPageSize = ref(20);
const channelTypeFilter = ref('');
const channelSearch = ref('');
const testingId = ref<number | null>(null);

const channelDialogVisible = ref(false);
const editingChannelId = ref<number | null>(null);
const editingChannelSessions = ref<GatewaySessionItem[]>([]);
const editingMaskedHints = ref<Record<string, string>>({});
const loadingEditConfig = ref(false);

const channelForm = reactive({
	name: '',
	description: '',
	channel_type: '',
	is_active: true,
	template: null as number | null,
	template_override: '',
	config: {} as Record<string, any>,
});

const channelOverrideVarHint =
	'{{ incident.incident_no }}, {{ incident.severity }}, {{ incident.title }}, {{ assignee_name }}, {{ detail_url }}';

const activePlugin = computed<ChannelPluginManifest | null>(
	() => props.pluginMap[channelForm.channel_type] || null
);

const gatewayStatusMeta = computed<
	Record<string, { label: string; type: 'success' | 'warning' | 'danger' | 'info' }>
>(() => ({
	connected: { label: t('message.bubu.notifications.gwConnected'), type: 'success' },
	connecting: { label: t('message.bubu.notifications.gwConnecting'), type: 'warning' },
	reconnecting: { label: t('message.bubu.notifications.gwReconnecting'), type: 'warning' },
	error: { label: t('message.bubu.notifications.gwError'), type: 'danger' },
	offline: { label: t('message.bubu.notifications.gwOffline'), type: 'info' },
}));

function initConfigForType(type: string) {
	const manifest = props.pluginMap[type];
	const nextCfg: Record<string, any> = {};
	if (manifest) {
		for (const field of manifest.config_schema) {
			nextCfg[field.key] = field.default !== undefined ? field.default : '';
		}
	}
	channelForm.config = nextCfg;
}

function handleSessionPicked(chatId: string) {
	const matched = editingChannelSessions.value.find((s) => s.chat_id === chatId);
	if (matched && 'chat_type' in channelForm.config) {
		channelForm.config.chat_type = matched.chat_type;
	}
}

function toggleChannelTypeFilter(channelType: string) {
	channelTypeFilter.value = channelTypeFilter.value === channelType ? '' : channelType;
	fetchChannels(true);
}

async function fetchChannels(resetPage = false) {
	if (resetPage) channelsPage.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: channelsPage.value, page_size: channelsPageSize.value };
		if (channelTypeFilter.value) params.channel_type = channelTypeFilter.value;
		if (channelSearch.value.trim()) params.search = channelSearch.value.trim();
		const res = await notificationApi.listChannels(params);
		channels.value = res.results || [];
		channelsTotal.value = res.count || 0;
		emit('channels-updated', channels.value, channelsTotal.value);
	} finally {
		loading.value = false;
	}
}

function openCreateChannel(presetType?: string | Event) {
	editingChannelId.value = null;
	editingChannelSessions.value = [];
	editingMaskedHints.value = {};
	channelForm.name = '';
	channelForm.description = '';
	const defaultType =
		typeof presetType === 'string' && presetType
			? presetType
			: props.plugins[0]?.channel_type || '';
	channelForm.channel_type = defaultType;
	channelForm.is_active = true;
	channelForm.template = null;
	channelForm.template_override = '';
	initConfigForType(defaultType);
	channelDialogVisible.value = true;
}

async function openEditChannel(row: NotificationChannelItem) {
	if (props.plugins.length === 0) {
		emit('request-plugins');
	}
	editingChannelId.value = row.id;
	editingChannelSessions.value = row.gateway_state?.discovered_sessions || [];
	editingMaskedHints.value = {};
	channelForm.name = row.name;
	channelForm.description = row.description;
	channelForm.channel_type = row.channel_type;
	channelForm.is_active = row.is_active;
	channelForm.template = row.template ?? null;
	channelForm.template_override = row.template_override || '';
	initConfigForType(row.channel_type);
	for (const [k, v] of Object.entries(row.masked_config || {})) {
		if (typeof v === 'string' && v.includes('****')) {
			editingMaskedHints.value[k] = v;
			channelForm.config[k] = '';
		} else {
			channelForm.config[k] = v;
		}
	}
	channelDialogVisible.value = true;

	loadingEditConfig.value = true;
	try {
		const full = await notificationApi.revealConfig(row.id);
		if (editingChannelId.value !== row.id) return;
		editingChannelSessions.value = full.gateway_state?.discovered_sessions || [];
		const merged = { ...channelForm.config };
		for (const [k, v] of Object.entries(full.config || {})) {
			merged[k] = v;
		}
		channelForm.config = merged;
	} catch {
		// Non-admin fallback keeps masked hints intact
	} finally {
		loadingEditConfig.value = false;
	}
}

async function refreshEditingSessions() {
	if (!editingChannelId.value) return;
	loadingEditConfig.value = true;
	try {
		const full = await notificationApi.revealConfig(editingChannelId.value);
		editingChannelSessions.value = full.gateway_state?.discovered_sessions || [];
		if (editingChannelSessions.value.length === 0) {
			ElMessage.info(t('message.bubu.notifications.noSessionsFound'));
		} else {
			ElMessage.success(
				t('message.bubu.notifications.sessionsRefreshed', { count: editingChannelSessions.value.length })
			);
		}
	} finally {
		loadingEditConfig.value = false;
	}
}

async function submitChannel() {
	if (!channelForm.name.trim()) {
		ElMessage.warning(t('message.bubu.notifications.channelNameRequired'));
		return;
	}
	const sensitiveKeys = new Set(
		(activePlugin.value?.config_schema || []).filter((f) => f.sensitive).map((f) => f.key)
	);
	const cleanConfig: Record<string, any> = {};
	for (const [k, v] of Object.entries(channelForm.config)) {
		if (editingChannelId.value && sensitiveKeys.has(k) && v === '') continue;
		cleanConfig[k] = v;
	}
	const payload = {
		name: channelForm.name.trim(),
		description: channelForm.description.trim(),
		channel_type: channelForm.channel_type,
		is_active: channelForm.is_active,
		template: channelForm.template,
		template_override: channelForm.template_override,
		config: cleanConfig,
	};

	if (editingChannelId.value) {
		await notificationApi.updateChannel(editingChannelId.value, payload);
		ElMessage.success(t('message.bubu.notifications.channelUpdated'));
	} else {
		await notificationApi.createChannel(payload);
		ElMessage.success(t('message.bubu.notifications.channelCreated'));
	}
	channelDialogVisible.value = false;
	await fetchChannels();
}

async function handleTestChannel(row: NotificationChannelItem) {
	testingId.value = row.id;
	try {
		const res = await notificationApi.testChannel(row.id);
		if (res.status === 'success') {
			if (res.recipient) {
				ElMessage.success(
					t('message.bubu.notifications.testSuccessWithRecipient', { name: row.name, recipient: res.recipient })
				);
			} else {
				ElMessage.success(t('message.bubu.notifications.testSuccess', { name: row.name }));
			}
		} else {
			ElMessage.error(
				t('message.bubu.notifications.testFailed', {
					reason: res.response_body || t('message.bubu.notifications.checkDeliveryLogs'),
				})
			);
		}
		emit('logs-refresh');
	} finally {
		testingId.value = null;
	}
}

async function toggleChannelActive(row: NotificationChannelItem) {
	await notificationApi.updateChannel(row.id, { is_active: row.is_active });
	ElMessage.success(
		row.is_active
			? t('message.bubu.notifications.channelEnabled')
			: t('message.bubu.notifications.channelDisabled')
	);
}

async function handleDeleteChannel(row: NotificationChannelItem) {
	await ElMessageBox.confirm(
		t('message.bubu.notifications.deleteChannelConfirm', { name: row.name }),
		t('message.bubu.notifications.deleteChannelTitle'),
		{ type: 'warning' }
	);
	await notificationApi.removeChannel(row.id);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchChannels();
}

defineExpose({ fetchChannels, openCreateChannel });
</script>

<template>
	<div v-loading="loading">
		<CollapsibleCatalogSection
			v-if="plugins.length"
			:title="t('message.bubu.notifications.catalogTitle')"
			:subtitle="t('message.bubu.notifications.catalogSub')"
			:plugin-count="plugins.length"
			:configured-count="channelsTotal"
			storage-key="notifications"
		>
			<div class="bubu-plugin-grid">
				<PluginCatalogCard
					v-for="p in plugins"
					:key="p.channel_type"
					:title="pluginName('notifications', p.channel_type, p.name)"
					:description="pluginDescription('notifications', p.channel_type, p.description)"
					:plugin-key="p.channel_type"
					:accent-color="getChannelAccent(p.channel_type, p.mode).color"
					:clickable="canConfigure"
					:active="channelTypeFilter === p.channel_type"
					@select="openCreateChannel(p.channel_type)"
				>
					<template #icon>
						<svg
							v-if="p.icon === 'robot' || p.mode === 'long_connection'"
							viewBox="0 0 24 24"
							width="22"
							height="22"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<rect x="3" y="8" width="18" height="12" rx="3" />
							<path d="M12 2v6" />
							<circle cx="9" cy="14" r="1" fill="currentColor" />
							<circle cx="15" cy="14" r="1" fill="currentColor" />
						</svg>
						<svg
							v-else-if="p.icon === 'mail'"
							viewBox="0 0 24 24"
							width="22"
							height="22"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<rect x="2" y="4" width="20" height="16" rx="2" />
							<path d="m22 7-10 6L2 7" />
						</svg>
						<svg
							v-else-if="p.icon === 'webhook'"
							viewBox="0 0 24 24"
							width="22"
							height="22"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M18 16.98h-5.99c-1.1 0-1.95.94-2.48 1.9A4 4 0 0 1 2 17c.01-.7.2-1.4.57-2" />
							<path d="m6 17 3.13-5.78c.53-.97.1-2.18-.5-3.1a4 4 0 1 1 6.89-4.06" />
							<path d="m12 6 3.13 5.73C15.66 12.7 16.9 13 18 13a4 4 0 0 1 0 8" />
						</svg>
						<svg
							v-else-if="p.icon === 'voice'"
							viewBox="0 0 24 24"
							width="22"
							height="22"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72c.127.96.361 1.903.7 2.81a2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45c.907.339 1.85.573 2.81.7A2 2 0 0 1 22 16.92z" />
						</svg>
						<svg
							v-else
							viewBox="0 0 24 24"
							width="22"
							height="22"
							fill="none"
							stroke="currentColor"
							stroke-width="2"
							stroke-linecap="round"
							stroke-linejoin="round"
						>
							<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
							<path d="M8 10h8" />
							<path d="M8 14h5" />
						</svg>
					</template>
					<template #tags>
						<el-tag
							size="small"
							:type="p.mode === 'long_connection' ? 'primary' : 'info'"
							effect="plain"
						>
							{{
								getChannelAccent(p.channel_type, p.mode).badge ||
								(p.mode === 'long_connection'
									? t('message.bubu.notifications.modeLongConnectionPlugin')
									: t('message.bubu.notifications.modeStatelessPlugin'))
							}}
						</el-tag>
					</template>
					<template #footer-actions>
						<el-button
							link
							size="small"
							:type="channelTypeFilter === p.channel_type ? 'warning' : 'info'"
							@click.stop="toggleChannelTypeFilter(p.channel_type)"
						>
							{{
								channelTypeFilter === p.channel_type
									? t('message.bubu.notifications.clearFilterBtn')
									: t('message.bubu.notifications.filterByTypeBtn')
							}}
						</el-button>
						<el-button v-if="canConfigure" link type="primary" size="small" @click.stop="openCreateChannel(p.channel_type)">
							{{ t('message.bubu.notifications.configureChannelBtn') }}
						</el-button>
					</template>
				</PluginCatalogCard>
			</div>
		</CollapsibleCatalogSection>

		<el-card shadow="never" class="table-card">
			<div class="section-head" style="margin-bottom: 12px">
				<span class="section-title">{{ t('message.bubu.notifications.configuredChannelsTitle') }}</span>
				<div class="channel-toolbar">
					<TableSearchInput
						v-model="channelSearch"
						:placeholder="t('message.bubu.notifications.channelSearchPlaceholder')"
						size="small"
						width="210px"
						@search="fetchChannels(true)"
					/>
					<el-select
						v-model="channelTypeFilter"
						:placeholder="t('message.bubu.notifications.allPluginTypesPlaceholder')"
						clearable
						size="small"
						style="width: 170px"
						@change="fetchChannels(true)"
					>
						<el-option v-for="p in plugins" :key="p.channel_type" :label="pluginName('notifications', p.channel_type, p.name)" :value="p.channel_type" />
					</el-select>
					<el-button size="small" @click="fetchChannels()">
						{{ t('message.bubu.domain.actions.refresh') }}
					</el-button>
				</div>
			</div>
			<el-table
				:data="channels"
				stripe
				:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
				@row-dblclick="(row: NotificationChannelItem) => canConfigure && openEditChannel(row)"
			>
				<el-table-column prop="name" :label="t('message.bubu.notifications.colChannelName')" min-width="150" />
				<el-table-column :label="t('message.bubu.notifications.colChannelType')" width="245">
					<template #default="{ row }">
						<div class="type-cell">
							<span
								class="plugin-dot"
								:style="{ backgroundColor: getChannelAccent(row.channel_type, row.plugin_mode).color }"
							/>
							<el-tag size="small" effect="plain">
								{{ pluginName('notifications', row.channel_type, pluginMap[row.channel_type]?.name || row.channel_type) }}
							</el-tag>
							<el-tag
								v-if="row.plugin_mode === 'long_connection'"
								size="small"
								:type="gatewayStatusMeta[row.gateway_state?.status || 'offline']?.type || 'info'"
								effect="light"
							>
								{{
									gatewayStatusMeta[row.gateway_state?.status || 'offline']?.label ||
									t('message.bubu.notifications.gwDisconnected')
								}}
							</el-tag>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.notifications.colChannelConfig')" min-width="300">
					<template #default="{ row }">
						<div class="cfg-preview mono">
							{{ JSON.stringify(row.masked_config) }}
						</div>
						<div v-if="row.template_name" class="cb-row">
							<el-tag size="small" type="info" effect="plain">
								{{ t('message.bubu.notifications.linkedTemplateTag', { name: row.template_name }) }}
							</el-tag>
						</div>
						<div v-if="getChannelCallbackMeta(row)" class="cb-row">
							<span class="cb-label">
								{{ getChannelCallbackMeta(row)!.label || t('message.bubu.notifications.callbackUrlFallback') }}:
							</span>
							<code class="mono cb-url">{{ getChannelCallbackMeta(row)!.url }}</code>
							<el-button link type="primary" size="small" @click.stop="copyText(getChannelCallbackMeta(row)!.url)">
								{{ t('message.bubu.domain.actions.copy') }}
							</el-button>
						</div>
						<div v-if="row.plugin_mode === 'long_connection'" class="cb-row">
							<span class="gw-hint">
								{{
									t('message.bubu.notifications.discoveredSessions', {
										count: row.gateway_state?.discovered_sessions?.length || 0,
									})
								}}
							</span>
							<span v-if="row.gateway_state?.last_error" class="gw-err">
								· {{ row.gateway_state.last_error }}
							</span>
							<el-button
								v-else-if="!row.gateway_state?.online"
								link
								type="primary"
								size="small"
								@click.stop="copyText('python manage.py run_im_gateway')"
							>
								{{ t('message.bubu.notifications.copyGatewayCmdBtn') }}
							</el-button>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.notifications.colStatus')" width="84" align="center">
					<template #default="{ row }">
						<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleChannelActive(row)" />
					</template>
				</el-table-column>
				<el-table-column v-if="canConfigure" :label="t('message.bubu.notifications.colActions')" width="200" fixed="right">
					<template #default="{ row }">
						<el-button link type="success" :loading="testingId === row.id" @click.stop="handleTestChannel(row)">
							{{ t('message.bubu.notifications.testChannelBtn') }}
						</el-button>
						<el-button link type="primary" @click.stop="openEditChannel(row)">
							{{ t('message.bubu.domain.actions.edit') }}
						</el-button>
						<el-button link type="danger" @click.stop="handleDeleteChannel(row)">
							{{ t('message.bubu.domain.actions.delete') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				v-model:page="channelsPage"
				v-model:page-size="channelsPageSize"
				:total="channelsTotal"
				@change="fetchChannels()"
			/>
		</el-card>

		<el-dialog
			v-model="channelDialogVisible"
			:title="
				editingChannelId
					? t('message.bubu.notifications.editChannelTitle')
					: t('message.bubu.notifications.createChannelTitle')
			"
			width="660px"
		>
			<el-form label-position="top">
				<el-row :gutter="12">
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.notifications.fieldChannelName')" required>
							<el-input
								v-model="channelForm.name"
								:placeholder="t('message.bubu.notifications.fieldChannelNamePlaceholder')"
							/>
						</el-form-item>
					</el-col>
					<el-col :span="12">
						<el-form-item :label="t('message.bubu.notifications.fieldChannelType')" required>
							<el-select
								v-model="channelForm.channel_type"
								:disabled="Boolean(editingChannelId)"
								style="width: 100%"
								@change="initConfigForType"
							>
								<el-option v-for="p in plugins" :key="p.channel_type" :label="pluginName('notifications', p.channel_type, p.name)" :value="p.channel_type">
									<div class="plugin-opt">
										<span>{{ pluginName('notifications', p.channel_type, p.name) }}</span>
										<el-tag size="small" :type="p.mode === 'long_connection' ? 'success' : 'info'" effect="plain">
											{{
												p.mode === 'long_connection'
													? t('message.bubu.notifications.modeLongConnectionShort')
													: t('message.bubu.notifications.modeWebhookShort')
											}}
										</el-tag>
									</div>
								</el-option>
							</el-select>
						</el-form-item>
					</el-col>
				</el-row>

				<div v-if="activePlugin" class="plugin-banner">
					<div class="plugin-banner-desc">{{ pluginDescription('notifications', activePlugin.channel_type, activePlugin.description) }}</div>
					<div v-if="activePlugin.mode === 'long_connection'" class="plugin-gw-tip">
						{{ t('message.bubu.notifications.gatewayDaemonPrefix') }}
						<code class="mono">cd backend && python manage.py run_im_gateway</code>
						<el-button link type="primary" size="small" @click="copyText('cd backend && python manage.py run_im_gateway')">
							{{ t('message.bubu.notifications.copyCmdBtn') }}
						</el-button>
					</div>
				</div>

				<el-row v-if="activePlugin" :gutter="12">
					<el-col v-for="field in activePlugin.config_schema" :key="field.key" :span="field.col_span || 24">
						<el-form-item :label="pluginFieldLabel('notifications', activePlugin.channel_type, field.key, field.label)" :required="field.required">
							<el-select
								v-if="field.field_type === 'select'"
								v-model="channelForm.config[field.key]"
								style="width: 100%"
							>
								<el-option
									v-for="opt in field.options"
									:key="String(opt.value)"
									:label="pluginFieldOptionLabel('notifications', activePlugin.channel_type, field.key, opt.value, opt.label)"
									:value="opt.value"
								/>
							</el-select>

							<el-input-number
								v-else-if="field.field_type === 'number'"
								v-model="channelForm.config[field.key]"
								style="width: 100%"
							/>

							<el-switch
								v-else-if="field.field_type === 'switch'"
								v-model="channelForm.config[field.key]"
							/>

							<el-input
								v-else-if="field.field_type === 'textarea'"
								v-model="channelForm.config[field.key]"
								type="textarea"
								:rows="2"
								:placeholder="pluginFieldPlaceholder('notifications', activePlugin.channel_type, field.key, field.placeholder)"
							/>

							<div v-else-if="field.field_type === 'session_picker'" class="session-picker-row">
								<el-select
									v-model="channelForm.config[field.key]"
									filterable
									allow-create
									default-first-option
									clearable
									style="flex: 1"
									:placeholder="pluginFieldPlaceholder('notifications', activePlugin.channel_type, field.key, field.placeholder)"
									@change="handleSessionPicked"
								>
									<el-option
										v-for="sess in editingChannelSessions"
										:key="sess.chat_id"
										:label="`${sess.label} · ${sess.chat_id}`"
										:value="sess.chat_id"
									/>
								</el-select>
								<el-button
									v-if="editingChannelId"
									size="default"
									:loading="loadingEditConfig"
									@click="refreshEditingSessions"
								>
									{{ t('message.bubu.notifications.refreshSessionsBtn') }}
								</el-button>
							</div>

							<el-input
								v-else
								v-model="channelForm.config[field.key]"
								:show-password="field.field_type === 'password'"
								:placeholder="
									editingChannelId && editingMaskedHints[field.key]
										? t('message.bubu.notifications.savedSecretPlaceholder', { hint: editingMaskedHints[field.key] })
										: pluginFieldPlaceholder('notifications', activePlugin.channel_type, field.key, field.placeholder)
								"
							/>

							<div v-if="field.help_text" class="field-help">{{ pluginFieldHelp('notifications', activePlugin.channel_type, field.key, field.help_text) }}</div>
						</el-form-item>
					</el-col>
				</el-row>

				<el-form-item :label="t('message.bubu.notifications.fieldLinkedTemplate')">
					<el-select
						v-model="channelForm.template"
						clearable
						filterable
						style="width: 100%"
						:placeholder="t('message.bubu.notifications.fieldLinkedTemplatePlaceholder')"
					>
						<el-option
							v-for="tpl in templates"
							:key="tpl.id"
							:label="`${tpl.name} (${templateEventLabel[tpl.event_type] || tpl.event_type})`"
							:value="tpl.id"
						/>
					</el-select>
					<div class="field-help">{{ t('message.bubu.notifications.fieldLinkedTemplateHelp') }}</div>
				</el-form-item>

				<el-form-item :label="t('message.bubu.notifications.fieldTemplateOverride')">
					<el-input
						v-model="channelForm.template_override"
						type="textarea"
						:rows="3"
						:placeholder="t('message.bubu.notifications.fieldTemplateOverridePlaceholder')"
					/>
					<div class="field-help">
						{{ t('message.bubu.notifications.supportedVarsPrefix') }}
						<code class="mono">{{ channelOverrideVarHint }}</code>
					</div>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="channelDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitChannel">{{ t('message.bubu.notifications.saveChannelBtn') }}</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.table-card {
	border-radius: 12px;
}
.section-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.section-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.channel-toolbar {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.type-cell {
	display: flex;
	flex-wrap: wrap;
	align-items: center;
	gap: 6px;
}
.plugin-dot {
	width: 8px;
	height: 8px;
	border-radius: 50%;
	display: inline-block;
	flex-shrink: 0;
}
.cfg-preview {
	font-size: 11px;
	color: #52525b;
	word-break: break-all;
}
.cb-row {
	display: flex;
	align-items: center;
	gap: 6px;
	margin-top: 5px;
	flex-wrap: wrap;
	font-size: 11.5px;
}
.cb-label {
	color: #4f46e5;
	font-weight: 600;
}
.cb-url {
	font-size: 11px;
	background: var(--ah-tint-indigo-bg, #eef2ff);
	padding: 2px 6px;
	border-radius: 5px;
	color: var(--ah-tint-indigo-fg, #3730a3);
}
.gw-hint {
	color: #52525b;
}
.gw-err {
	color: #dc2626;
}
.plugin-opt {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	width: 100%;
}
.plugin-banner {
	background: var(--ah-surface-subtle, #fafafa);
	border: 1px solid #e6e8ec;
	border-radius: 10px;
	padding: 10px 12px;
	margin-bottom: 14px;
	font-size: 12px;
	color: #52525b;
}
.plugin-gw-tip {
	margin-top: 6px;
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
	code {
		background: var(--ah-surface-subtle, #f1f3f6);
		padding: 2px 6px;
		border-radius: 5px;
		color: var(--ah-ink-strong, #18181b);
	}
}
.field-help {
	font-size: 11.5px;
	color: #71717a;
	line-height: 1.45;
	margin-top: 4px;
}
.session-picker-row {
	display: flex;
	align-items: center;
	gap: 8px;
	width: 100%;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
