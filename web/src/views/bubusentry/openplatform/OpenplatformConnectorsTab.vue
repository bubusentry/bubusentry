<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	openplatformApi,
	type OutboundConnectorItem,
	type OutboundDeliveryItem,
	type OutboundEventTypeMeta,
	type OutboundPluginMeta,
} from '/@/api/bubusentry/openplatform';
import type { MatcherItem } from '/@/api/bubusentry/alert';
import CollapsibleCatalogSection from '/@/components/bubusentry/CollapsibleCatalogSection.vue';
import KeyValueEditor from '/@/components/bubusentry/KeyValueEditor.vue';
import MatcherEditor from '/@/components/bubusentry/MatcherEditor.vue';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import PluginCatalogCard from '/@/components/bubusentry/PluginCatalogCard.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { pluginDescription, pluginFieldLabel, pluginFieldOptionLabel, pluginFieldPlaceholder, pluginName } from '/@/utils/pluginI18n';

const props = defineProps<{
	plugins: OutboundPluginMeta[];
	groupedEventTypes: [string, OutboundEventTypeMeta[]][];
	eventLabelMap: Record<string, string>;
	canConfigure: boolean;
}>();

const emit = defineEmits<{
	(e: 'update:total', total: number): void;
	(e: 'jump-deliveries', connectorName: string): void;
	(e: 'show-delivery', del: OutboundDeliveryItem): void;
	(e: 'refresh-deliveries'): void;
}>();

const { t } = useI18n();

const categoryLabel = computed<Record<string, string>>(() => ({
	webhook: t('message.bubu.openplatform.catWebhook'),
	itsm: t('message.bubu.openplatform.catItsm'),
	cicd: t('message.bubu.openplatform.catCicd'),
	custom: t('message.bubu.openplatform.catCustom'),
}));

const connLoading = ref(false);
const connectors = ref<OutboundConnectorItem[]>([]);
const connTotal = ref(0);
const connPage = ref(1);
const connPageSize = ref(20);
const connSearch = ref('');
const connDialogVisible = ref(false);
const editingConnId = ref<number | null>(null);
const connSaving = ref(false);
const testingConnId = ref<number | null>(null);

const connForm = reactive({
	name: '',
	description: '',
	plugin_type: 'generic_webhook',
	config: {} as Record<string, any>,
	subscribed_events: [] as string[],
	matchers: [] as MatcherItem[],
	timeout_seconds: 5,
	max_retries: 3,
	is_active: true,
});
const clearSecretKeys = ref<string[]>([]);

const activePluginMeta = computed(
	() => props.plugins.find((p) => p.plugin_type === connForm.plugin_type) ?? props.plugins[0] ?? null
);

async function fetchConnectors(resetPage = false) {
	if (resetPage) connPage.value = 1;
	connLoading.value = true;
	try {
		const params: Record<string, any> = { page: connPage.value, page_size: connPageSize.value };
		if (connSearch.value.trim()) params.search = connSearch.value.trim();
		const res = await openplatformApi.listConnectors(params);
		connectors.value = res.results || [];
		connTotal.value = res.count || 0;
		emit('update:total', connTotal.value);
	} finally {
		connLoading.value = false;
	}
}

function initPluginConfigDefaults(pluginType: string): Record<string, any> {
	const meta = props.plugins.find((p) => p.plugin_type === pluginType);
	const cfg: Record<string, any> = {};
	for (const f of meta?.config_schema || []) {
		if (f.type === 'kv') cfg[f.key] = {};
		else if (f.default !== undefined) cfg[f.key] = f.default;
		else cfg[f.key] = '';
	}
	return cfg;
}

function openCreateConnector(pluginType?: string) {
	if (!props.canConfigure) return;
	const targetType = pluginType || props.plugins[0]?.plugin_type || 'generic_webhook';
	const meta = props.plugins.find((p) => p.plugin_type === targetType);
	editingConnId.value = null;
	clearSecretKeys.value = [];
	connForm.name = '';
	connForm.description = '';
	connForm.plugin_type = targetType;
	connForm.config = initPluginConfigDefaults(targetType);
	connForm.subscribed_events = [...(meta?.default_events || ['incident.created', 'incident.resolved'])];
	connForm.matchers = [];
	connForm.timeout_seconds = 5;
	connForm.max_retries = 3;
	connForm.is_active = true;
	connDialogVisible.value = true;
}

function onPluginTypeChange(val: string) {
	const meta = props.plugins.find((p) => p.plugin_type === val);
	clearSecretKeys.value = [];
	connForm.config = initPluginConfigDefaults(val);
	if (meta?.default_events?.length) {
		connForm.subscribed_events = [...meta.default_events];
	}
}

function openEditConnector(row: OutboundConnectorItem) {
	if (!props.canConfigure) return;
	editingConnId.value = row.id;
	clearSecretKeys.value = [];
	connForm.name = row.name;
	connForm.description = row.description || '';
	connForm.plugin_type = row.plugin_type;
	const base = initPluginConfigDefaults(row.plugin_type);
	connForm.config = { ...base, ...(row.config || {}) };
	connForm.subscribed_events = [...(row.subscribed_events || [])];
	connForm.matchers = (row.matchers || []).map((m) => ({
		key: m.key,
		op: m.op,
		value: Array.isArray(m.value) ? m.value.join(',') : m.value,
	}));
	connForm.timeout_seconds = row.timeout_seconds || 5;
	connForm.max_retries = row.max_retries ?? 3;
	connForm.is_active = row.is_active;
	connDialogVisible.value = true;
}

async function submitConnector() {
	if (!connForm.name.trim()) {
		ElMessage.warning(t('message.bubu.openplatform.connNameRequired'));
		return;
	}
	if (connForm.subscribed_events.length === 0) {
		ElMessage.warning(t('message.bubu.openplatform.connEventsRequired'));
		return;
	}
	connSaving.value = true;
	try {
		const payload: Record<string, any> = {
			name: connForm.name.trim(),
			description: connForm.description.trim(),
			plugin_type: connForm.plugin_type,
			config: connForm.config,
			subscribed_events: connForm.subscribed_events,
			matchers: connForm.matchers.filter((m) => m.key && String(m.value ?? '').trim() !== ''),
			timeout_seconds: connForm.timeout_seconds,
			max_retries: connForm.max_retries,
			is_active: connForm.is_active,
		};
		if (editingConnId.value && clearSecretKeys.value.length > 0) {
			payload.clear_secret_keys = [...clearSecretKeys.value];
		}
		if (editingConnId.value) {
			await openplatformApi.updateConnector(editingConnId.value, payload);
			ElMessage.success(t('message.bubu.openplatform.connUpdatedMsg'));
		} else {
			await openplatformApi.createConnector(payload);
			ElMessage.success(t('message.bubu.openplatform.connCreatedMsg'));
		}
		connDialogVisible.value = false;
		await fetchConnectors();
	} finally {
		connSaving.value = false;
	}
}

async function toggleConnectorActive(row: OutboundConnectorItem) {
	await openplatformApi.updateConnector(row.id, { is_active: row.is_active });
	ElMessage.success(
		row.is_active
			? t('message.bubu.openplatform.connEnabledMsg')
			: t('message.bubu.openplatform.connDisabledMsg')
	);
}

async function deleteConnector(row: OutboundConnectorItem) {
	await ElMessageBox.confirm(
		t('message.bubu.openplatform.deleteConnConfirm', { name: row.name }),
		t('message.bubu.openplatform.deleteConnTitle'),
		{ type: 'warning' }
	);
	await openplatformApi.removeConnector(row.id);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchConnectors();
	emit('refresh-deliveries');
}

async function handleTestConnector(row: OutboundConnectorItem) {
	testingConnId.value = row.id;
	try {
		const del = await openplatformApi.testConnector(row.id);
		emit('show-delivery', del);
		if (del.status === 'success') {
			ElMessage.success(
				t('message.bubu.openplatform.testPushSuccess', {
					status: del.http_status,
					ms: del.latency_ms,
				})
			);
		} else {
			ElMessage.error(
				t('message.bubu.openplatform.testPushFailed', {
					reason: del.error_msg || `HTTP ${del.http_status}`,
				})
			);
		}
		await fetchConnectors();
		emit('refresh-deliveries');
	} finally {
		testingConnId.value = null;
	}
}

defineExpose({ fetchConnectors, openCreateConnector });
</script>

<template>
	<div>
		<CollapsibleCatalogSection
			:title="t('message.bubu.openplatform.catalogTitle')"
			:subtitle="t('message.bubu.openplatform.catalogSub')"
			:plugin-count="plugins.length"
			:configured-count="connTotal"
			storage-key="openplatform-connectors"
			:framed="false"
		>
			<div class="bubu-plugin-grid">
				<PluginCatalogCard
					v-for="p in plugins"
					:key="p.plugin_type"
					:title="pluginName('openplatform', p.plugin_type, p.display_name)"
					:description="pluginDescription('openplatform', p.plugin_type, p.description)"
					:plugin-key="p.plugin_type"
					:accent-color="p.accent_color"
					:clickable="canConfigure"
					@select="openCreateConnector(p.plugin_type)"
				>
					<template #icon>
						<svg v-if="p.icon_key === 'jira'" viewBox="0 0 24 24" width="22" height="22" fill="currentColor">
							<path d="M11.53 2c0 2.4 1.97 4.35 4.35 4.35h1.78v1.7c0 2.4 1.94 4.34 4.34 4.35V2.84a.84.84 0 0 0-.84-.84h-9.63zM6.77 6.8a4.362 4.362 0 0 0 4.34 4.34h1.8v1.72a4.362 4.362 0 0 0 4.34 4.34V7.63a.84.84 0 0 0-.83-.83H6.77zM2 11.6c0 2.4 1.95 4.34 4.35 4.35h1.78v1.71c.01 2.39 1.95 4.34 4.35 4.34v-9.57a.84.84 0 0 0-.84-.83H2z" />
						</svg>
						<svg v-else-if="p.icon_key === 'gitlab'" viewBox="0 0 24 24" width="22" height="22" fill="currentColor">
							<path d="M22.65 14.39L12 22.13 1.35 14.39a.84.84 0 0 1-.3-.94l1.22-3.78 2.44-7.51A.42.42 0 0 1 4.82 2a.43.43 0 0 1 .58 0 .42.42 0 0 1 .11.18l2.44 7.49h8.1l2.44-7.51A.42.42 0 0 1 18.6 2a.43.43 0 0 1 .58 0 .42.42 0 0 1 .11.18l2.44 7.51L23 13.45a.84.84 0 0 1-.35.94z" />
						</svg>
						<svg v-else-if="p.icon_key === 'jenkins'" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
							<circle cx="12" cy="12" r="3" />
							<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.604.852.997 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
						</svg>
						<svg v-else viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
							<path d="M18 16.98h-5.99c-1.1 0-1.95.94-2.48 1.9A4 4 0 0 1 2 17c.01-.7.2-1.4.57-2" />
							<path d="m6 17 3.13-5.78c.53-.97.1-2.18-.5-3.1a4 4 0 1 1 6.89-4.06" />
							<path d="m12 6 3.13 5.73C15.66 12.7 16.9 13 18 13a4 4 0 0 1 0 8" />
						</svg>
					</template>
					<template #tags>
						<el-tag size="small" effect="plain">{{ categoryLabel[p.category] || p.category }}</el-tag>
					</template>
				</PluginCatalogCard>
			</div>
		</CollapsibleCatalogSection>

		<section style="margin-top: 14px">
			<div class="section-head">
				<span class="section-title">{{ t('message.bubu.openplatform.configuredConnectorsTitle') }}</span>
				<TableSearchInput
					v-model="connSearch"
					size="small"
					:placeholder="t('message.bubu.openplatform.connSearchPlaceholder')"
					width="230px"
					@search="fetchConnectors(true)"
				/>
			</div>
			<el-table
				:data="connectors"
				v-loading="connLoading"
				border
				:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
				@row-dblclick="(row: OutboundConnectorItem) => canConfigure && openEditConnector(row)"
			>
				<el-table-column :label="t('message.bubu.openplatform.colConnName')" min-width="200">
					<template #default="{ row }">
						<div style="font-weight: 600; color: var(--ah-ink-strong, #111827)">{{ row.name }}</div>
						<div style="display: flex; align-items: center; gap: 6px; margin-top: 2px">
							<span class="plugin-dot" :style="{ backgroundColor: row.plugin_accent_color }" />
							<span style="font-size: 12px; color: var(--ah-ink-muted, #6b7280)">{{ pluginName('openplatform', row.plugin_type, row.plugin_display_name) }}</span>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colSubscribedEvents')" min-width="220">
					<template #default="{ row }">
						<div class="chip-wrap">
							<el-tag v-for="ev in row.subscribed_events || []" :key="ev" size="small" effect="plain">
								{{ eventLabelMap[ev] || ev }}
							</el-tag>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colMatchers')" min-width="170">
					<template #default="{ row }">
						<div v-if="row.matchers?.length" class="chip-wrap">
							<el-tag v-for="(m, i) in row.matchers" :key="i" size="small" type="info" effect="plain">
								{{ m.key }} {{ m.op }} {{ Array.isArray(m.value) ? m.value.join(',') : m.value }}
							</el-tag>
						</div>
						<span v-else style="font-size: 12px; color: var(--ah-ink-muted, #9ca3af)">{{ t('message.bubu.openplatform.matchAllHint') }}</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colDeliveryStats')" width="130" align="center">
					<template #default="{ row }">
						<el-button link type="primary" size="small" @click.stop="emit('jump-deliveries', row.name)">
							{{ t('message.bubu.openplatform.deliveryCountUnit', { count: row.delivery_total || 0 }) }}
						</el-button>
						<span v-if="row.delivery_failed > 0" style="font-size: 12px; color: #dc2626; margin-left: 4px">
							{{ t('message.bubu.openplatform.deliveryFailedUnit', { count: row.delivery_failed }) }}
						</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colEnabled')" width="76" align="center">
					<template #default="{ row }">
						<el-switch
							v-model="row.is_active"
							:disabled="!canConfigure"
							@click.stop
							@change="toggleConnectorActive(row)"
						/>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colActions')" width="250" fixed="right">
					<template #default="{ row }">
						<el-button
							v-if="canConfigure"
							link
							type="success"
							:loading="testingConnId === row.id"
							@click.stop="handleTestConnector(row)"
						>
							{{ t('message.bubu.openplatform.btnTestPush') }}
						</el-button>
						<el-button link type="primary" @click.stop="emit('jump-deliveries', row.name)">{{ t('message.bubu.openplatform.btnLogs') }}</el-button>
						<el-button v-if="canConfigure" link type="primary" @click.stop="openEditConnector(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
						<el-button v-if="canConfigure" link type="danger" @click.stop="deleteConnector(row)">{{ t('message.bubu.domain.actions.delete') }}</el-button>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				v-model:page="connPage"
				v-model:page-size="connPageSize"
				:total="connTotal"
				@change="fetchConnectors()"
			/>
		</section>

		<el-dialog
			v-model="connDialogVisible"
			:title="editingConnId ? t('message.bubu.openplatform.editConnTitle') : t('message.bubu.openplatform.createConnTitle')"
			width="700px"
		>
			<el-form label-position="top">
				<div class="form-row-2">
					<el-form-item :label="t('message.bubu.openplatform.fieldConnName')" required>
						<el-input v-model="connForm.name" :placeholder="t('message.bubu.openplatform.fieldConnNamePlaceholder')" />
					</el-form-item>
					<el-form-item :label="t('message.bubu.openplatform.fieldPluginType')" required>
						<el-select
							v-model="connForm.plugin_type"
							:disabled="Boolean(editingConnId)"
							style="width: 100%"
							@change="onPluginTypeChange"
						>
							<el-option
								v-for="p in plugins"
								:key="p.plugin_type"
								:label="`${pluginName('openplatform', p.plugin_type, p.display_name)} (${p.plugin_type})`"
								:value="p.plugin_type"
							/>
						</el-select>
					</el-form-item>
				</div>

				<div v-if="activePluginMeta" class="dynamic-schema-box">
					<div class="schema-box-title">
						<span class="plugin-dot" :style="{ backgroundColor: activePluginMeta.accent_color }" />
						<span>{{ t('message.bubu.openplatform.pluginParamsHeading', { name: pluginName('openplatform', activePluginMeta.plugin_type, activePluginMeta.display_name) }) }}</span>
					</div>
					<el-form-item
						v-for="field in activePluginMeta.config_schema"
						:key="field.key"
						:label="pluginFieldLabel('openplatform', activePluginMeta.plugin_type, field.key, field.label)"
						:required="Boolean(field.required)"
					>
						<el-select
							v-if="field.type === 'select'"
							v-model="connForm.config[field.key]"
							style="width: 100%"
						>
							<el-option
								v-for="opt in field.options || []"
								:key="opt.value"
								:label="pluginFieldOptionLabel('openplatform', activePluginMeta.plugin_type, field.key, opt.value, opt.label)"
								:value="opt.value"
							/>
						</el-select>
						<div v-else-if="field.type === 'kv'" style="width: 100%">
							<KeyValueEditor
								v-if="!clearSecretKeys.includes(field.key)"
								v-model="connForm.config[field.key]"
							/>
							<div v-else style="font-size: 12px; color: #b45309; padding: 6px 0">
								{{ t('message.bubu.openplatform.clearKvPendingNotice', { label: pluginFieldLabel('openplatform', activePluginMeta.plugin_type, field.key, field.label) }) }}
							</div>
							<el-checkbox
								v-if="editingConnId"
								v-model="clearSecretKeys"
								:value="field.key"
								style="margin-top: 4px"
							>
								{{ t('message.bubu.openplatform.clearKvCheckbox', { label: pluginFieldLabel('openplatform', activePluginMeta.plugin_type, field.key, field.label) }) }}
							</el-checkbox>
						</div>
						<el-input
							v-else-if="field.type === 'textarea'"
							v-model="connForm.config[field.key]"
							type="textarea"
							:rows="3"
							:placeholder="pluginFieldPlaceholder('openplatform', activePluginMeta.plugin_type, field.key, field.placeholder)"
						/>
						<div v-else-if="field.type === 'password'" style="width: 100%">
							<el-input
								v-model="connForm.config[field.key]"
								type="password"
								show-password
								:disabled="clearSecretKeys.includes(field.key)"
								:placeholder="editingConnId ? t('message.bubu.openplatform.secretKeepPlaceholder') : pluginFieldPlaceholder('openplatform', activePluginMeta.plugin_type, field.key, field.placeholder)"
							/>
							<el-checkbox
								v-if="editingConnId"
								v-model="clearSecretKeys"
								:value="field.key"
								style="margin-top: 4px"
							>
								{{ t('message.bubu.openplatform.clearSecretCheckbox', { label: pluginFieldLabel('openplatform', activePluginMeta.plugin_type, field.key, field.label) }) }}
							</el-checkbox>
						</div>
						<el-input
							v-else
							v-model="connForm.config[field.key]"
							:placeholder="pluginFieldPlaceholder('openplatform', activePluginMeta.plugin_type, field.key, field.placeholder)"
						/>
					</el-form-item>
				</div>

				<el-form-item :label="t('message.bubu.openplatform.fieldSubscribedEvents')" required>
					<div class="event-groups">
						<div v-for="[groupName, items] in groupedEventTypes" :key="groupName" class="event-group-box">
							<div class="event-group-title">{{ groupName }}</div>
							<el-checkbox-group v-model="connForm.subscribed_events">
								<el-checkbox v-for="ev in items" :key="ev.code" :value="ev.code">
									{{ ev.label }}
								</el-checkbox>
							</el-checkbox-group>
						</div>
					</div>
				</el-form-item>

				<el-form-item :label="t('message.bubu.openplatform.fieldMatchers')">
					<MatcherEditor v-model="connForm.matchers" :min-rows="0" :add-label="t('message.bubu.openplatform.addMatcherBtn')" />
					<div class="field-help">{{ t('message.bubu.openplatform.fieldMatchersHelp') }}</div>
				</el-form-item>

				<div class="form-row-3">
					<el-form-item :label="t('message.bubu.openplatform.fieldTimeoutSec')">
						<el-input-number v-model="connForm.timeout_seconds" :min="1" :max="30" style="width: 100%" />
					</el-form-item>
					<el-form-item :label="t('message.bubu.openplatform.fieldMaxRetries')">
						<el-input-number v-model="connForm.max_retries" :min="0" :max="5" style="width: 100%" />
					</el-form-item>
					<el-form-item :label="t('message.bubu.openplatform.fieldEnabled')">
						<el-switch v-model="connForm.is_active" />
					</el-form-item>
				</div>
			</el-form>
			<template #footer>
				<el-button @click="connDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="connSaving" @click="submitConnector">
					{{ editingConnId ? t('message.bubu.openplatform.saveChangesBtn') : t('message.bubu.openplatform.createConnBtn') }}
				</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.section-head {
	display: flex;
	align-items: baseline;
	justify-content: space-between;
	gap: 10px;
	flex-wrap: wrap;
	margin-bottom: 10px;
}
.section-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.plugin-dot {
	width: 8px;
	height: 8px;
	border-radius: 50%;
	display: inline-block;
}
.chip-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.form-row-2 {
	display: grid;
	grid-template-columns: 1fr 1fr;
	gap: 12px;
}
.form-row-3 {
	display: grid;
	grid-template-columns: 1fr 1fr 1fr;
	gap: 12px;
}
.dynamic-schema-box {
	background: var(--ah-surface-subtle, #fafbfc);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
	padding: 12px 14px 4px;
	margin-bottom: 14px;
}
.schema-box-title {
	display: flex;
	align-items: center;
	gap: 6px;
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
	margin-bottom: 10px;
}
.event-groups {
	display: flex;
	flex-direction: column;
	gap: 10px;
	width: 100%;
}
.event-group-box {
	background: var(--ah-surface-subtle, #fafbfc);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 8px 12px;
}
.event-group-title {
	font-size: 12px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #4b5563);
	margin-bottom: 4px;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
