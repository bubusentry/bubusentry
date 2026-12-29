<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	openplatformApi,
	type ApiKeyScopeMeta,
	type ApiKeyStatsResponse,
	type WorkspaceApiKeyItem,
} from '/@/api/bubusentry/openplatform';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { apiKeyScopeDesc, apiKeyScopeGroupLabel, apiKeyScopeLabel } from '/@/utils/pluginI18n';

const props = defineProps<{
	apiKeyScopes: ApiKeyScopeMeta[];
	apiBaseUrl: string;
	canConfigure: boolean;
	copyText: (text: string, label?: string) => void;
}>();

const emit = defineEmits<{
	(e: 'update:total', total: number): void;
}>();

const { t } = useI18n();

const roleLabelMap = computed<Record<string, string>>(() => ({
	viewer: t('message.bubu.openplatform.roleViewer'),
	member: t('message.bubu.openplatform.roleMember'),
	admin: t('message.bubu.openplatform.roleAdmin'),
}));

const groupedScopes = computed(() => {
	const map: Record<string, ApiKeyScopeMeta[]> = {};
	for (const sc of props.apiKeyScopes) {
		const groupName = apiKeyScopeGroupLabel(sc.code, sc.group);
		if (!map[groupName]) map[groupName] = [];
		map[groupName].push({
			...sc,
			group: groupName,
			label: apiKeyScopeLabel(sc.code, sc.label),
			desc: apiKeyScopeDesc(sc.code, sc.desc),
		});
	}
	return Object.entries(map);
});

const scopeLabelMap = computed(() => {
	const m: Record<string, string> = {};
	for (const sc of props.apiKeyScopes) m[sc.code] = apiKeyScopeLabel(sc.code, sc.label);
	return m;
});

const akLoading = ref(false);
const apiKeys = ref<WorkspaceApiKeyItem[]>([]);
const akTotal = ref(0);
const akPage = ref(1);
const akPageSize = ref(20);
const akSearch = ref('');
const akDialogVisible = ref(false);
const editingAkId = ref<number | null>(null);
const akSaving = ref(false);
const akForm = reactive({
	name: '',
	description: '',
	workspace_role: 'member' as 'viewer' | 'member' | 'admin',
	scopes: ['alerts:read', 'incidents:read'] as string[],
	rate_limit_per_min: 0,
	burst_limit_per_sec: 0,
	expires_at: null as Date | null,
	is_active: true,
});

const akStatsVisible = ref(false);
const akStatsLoading = ref(false);
const akStatsDays = ref(7);
const akStatsData = ref<ApiKeyStatsResponse | null>(null);
const activeStatsKeyId = ref<number | null>(null);
const akStatsLogView = ref<'trace' | 'table'>('trace');
const mcpShowHandshake = ref(false);

const allMcpLogs = computed(() => {
	const logs = akStatsData.value?.recent_logs || [];
	return logs.filter((l) => l.detail_json?.protocol === 'mcp').slice().reverse();
});

const mcpTraceSteps = computed(() => {
	if (mcpShowHandshake.value) return allMcpLogs.value;
	const toolOnly = allMcpLogs.value.filter((l) => l.detail_json?.rpc_method === 'tools/call');
	return toolOnly.length ? toolOnly : allMcpLogs.value;
});

function formatJsonPretty(val: any): string {
	if (val === undefined || val === null) return '';
	try {
		return JSON.stringify(val, null, 2);
	} catch {
		return String(val);
	}
}

function mcpStatusTagType(status?: string): 'success' | 'danger' | 'warning' | 'info' {
	if (status === 'ok') return 'success';
	if (status === 'denied') return 'danger';
	if (status === 'error') return 'warning';
	return 'info';
}

function mcpStatusLabel(status?: string): string {
	if (status === 'ok') return t('message.bubu.openplatform.mcpStatusOk');
	if (status === 'denied') return t('message.bubu.openplatform.mcpStatusDenied');
	if (status === 'error') return t('message.bubu.openplatform.mcpStatusError');
	return status || '-';
}

const mcpDialogVisible = ref(false);
const mcpSelectedRowPrefix = ref<string | null>(null);
const mcpSelectedKeyPrefix = computed(() =>
	mcpSelectedRowPrefix.value
		? `${mcpSelectedRowPrefix.value}${t('message.bubu.openplatform.mcpKeyFullSuffix')}`
		: t('message.bubu.openplatform.mcpKeyPlaceholder')
);

const revealKeyVisible = ref(false);
const revealedKeyName = ref('');
const revealedRawKey = ref('');

const curlExample = computed(
	() => `curl -H "X-BubuSentry-Api-Key: bs_live_your_key" "${props.apiBaseUrl}/api/v1/incidents/"`
);
const mcpEndpointUrl = computed(() => `${props.apiBaseUrl}/api/v1/openplatform/mcp/`);
const mcpClientConfigJson = computed(() =>
	JSON.stringify(
		{
			mcpServers: {
				bubusentry: {
					url: mcpEndpointUrl.value,
					headers: {
						'X-BubuSentry-Api-Key': mcpSelectedKeyPrefix.value,
					},
				},
			},
		},
		null,
		2
	)
);
const pythonExampleCode = computed(
	() =>
		`import requests\n\nresp = requests.get(\n    "${props.apiBaseUrl}/api/v1/incidents/?status=triggered,acknowledged",\n    headers={"X-BubuSentry-Api-Key": "${mcpSelectedKeyPrefix.value}"},\n    timeout=10,\n)\nprint(resp.json())`
);

async function fetchApiKeys(resetPage = false) {
	if (!props.canConfigure) {
		apiKeys.value = [];
		akTotal.value = 0;
		emit('update:total', 0);
		return;
	}
	if (resetPage) akPage.value = 1;
	akLoading.value = true;
	try {
		const params: Record<string, any> = { page: akPage.value, page_size: akPageSize.value };
		if (akSearch.value.trim()) params.search = akSearch.value.trim();
		const res = await openplatformApi.listApiKeys(params);
		apiKeys.value = res.results || [];
		akTotal.value = res.count || 0;
		emit('update:total', akTotal.value);
	} finally {
		akLoading.value = false;
	}
}

async function openAkStats(row: WorkspaceApiKeyItem) {
	activeStatsKeyId.value = row.id;
	akStatsVisible.value = true;
	await loadAkStats();
	akStatsLogView.value = allMcpLogs.value.length > 0 ? 'trace' : 'table';
}

async function loadAkStats() {
	if (!activeStatsKeyId.value) return;
	akStatsLoading.value = true;
	try {
		akStatsData.value = await openplatformApi.apiKeyStats(activeStatsKeyId.value, akStatsDays.value);
	} finally {
		akStatsLoading.value = false;
	}
}

function openMcpGuide(row?: WorkspaceApiKeyItem) {
	mcpSelectedRowPrefix.value = row ? row.key_prefix : null;
	mcpDialogVisible.value = true;
}

function openCreateApiKey() {
	if (!props.canConfigure) return;
	editingAkId.value = null;
	akForm.name = '';
	akForm.description = '';
	akForm.workspace_role = 'member';
	akForm.scopes = ['alerts:read', 'incidents:read', 'silences:write'];
	akForm.rate_limit_per_min = 0;
	akForm.burst_limit_per_sec = 0;
	akForm.expires_at = null;
	akForm.is_active = true;
	akDialogVisible.value = true;
}

function openEditApiKey(row: WorkspaceApiKeyItem) {
	if (!props.canConfigure) return;
	editingAkId.value = row.id;
	akForm.name = row.name;
	akForm.description = row.description || '';
	akForm.workspace_role = row.workspace_role;
	akForm.scopes = [...(row.scopes || [])];
	akForm.rate_limit_per_min = row.rate_limit_per_min || 0;
	akForm.burst_limit_per_sec = row.burst_limit_per_sec || 0;
	akForm.expires_at = row.expires_at ? new Date(row.expires_at) : null;
	akForm.is_active = row.is_active;
	akDialogVisible.value = true;
}

async function submitApiKey() {
	if (!akForm.name.trim()) {
		ElMessage.warning(t('message.bubu.openplatform.akNameRequired'));
		return;
	}
	if (akForm.scopes.length === 0) {
		ElMessage.warning(t('message.bubu.openplatform.akScopesRequired'));
		return;
	}
	akSaving.value = true;
	try {
		const payload = {
			name: akForm.name.trim(),
			description: akForm.description.trim(),
			workspace_role: akForm.workspace_role,
			scopes: akForm.scopes,
			rate_limit_per_min: akForm.rate_limit_per_min || 0,
			burst_limit_per_sec: akForm.burst_limit_per_sec || 0,
			expires_at: akForm.expires_at ? akForm.expires_at.toISOString() : null,
			is_active: akForm.is_active,
		};
		if (editingAkId.value) {
			await openplatformApi.updateApiKey(editingAkId.value, payload);
			ElMessage.success(t('message.bubu.openplatform.akUpdatedMsg'));
			akDialogVisible.value = false;
		} else {
			const created = await openplatformApi.createApiKey(payload);
			akDialogVisible.value = false;
			if (created.raw_key) {
				revealedKeyName.value = created.name;
				revealedRawKey.value = created.raw_key;
				revealKeyVisible.value = true;
			}
		}
		await fetchApiKeys();
	} finally {
		akSaving.value = false;
	}
}

async function toggleApiKeyActive(row: WorkspaceApiKeyItem) {
	await openplatformApi.updateApiKey(row.id, { is_active: row.is_active });
	ElMessage.success(
		row.is_active
			? t('message.bubu.openplatform.akEnabledMsg')
			: t('message.bubu.openplatform.akDisabledMsg')
	);
}

async function handleRotateApiKey(row: WorkspaceApiKeyItem) {
	await ElMessageBox.confirm(
		t('message.bubu.openplatform.rotateAkConfirm', { prefix: row.key_prefix, name: row.name }),
		t('message.bubu.openplatform.rotateAkTitle'),
		{ type: 'warning' }
	);
	const rotated = await openplatformApi.rotateApiKey(row.id);
	if (rotated.raw_key) {
		revealedKeyName.value = rotated.name;
		revealedRawKey.value = rotated.raw_key;
		revealKeyVisible.value = true;
	}
	await fetchApiKeys();
}

async function deleteApiKey(row: WorkspaceApiKeyItem) {
	await ElMessageBox.confirm(
		t('message.bubu.openplatform.revokeAkConfirm', { name: row.name }),
		t('message.bubu.openplatform.revokeAkTitle'),
		{ type: 'warning' }
	);
	await openplatformApi.removeApiKey(row.id);
	ElMessage.success(t('message.bubu.openplatform.revokedMsg'));
	await fetchApiKeys();
}

defineExpose({ fetchApiKeys, openCreateApiKey });
</script>

<template>
	<div>
		<div class="ak-banner">
			<div>
				<div style="font-weight: 600; color: var(--ah-ink-strong, #111827); font-size: 13.5px">
					{{ t('message.bubu.openplatform.akBannerTitle') }}
				</div>
				<div class="curl-box mono">
					<span>{{ curlExample }}</span>
					<el-button
						link
						type="primary"
						size="small"
						@click="copyText(curlExample, t('message.bubu.openplatform.copiedCurlMsg'))"
					>
						{{ t('message.bubu.domain.actions.copy') }}
					</el-button>
				</div>
			</div>
			<div style="display: flex; gap: 8px; align-items: center">
				<el-button size="small" plain type="success" @click="openMcpGuide()">
					🤖 {{ t('message.bubu.openplatform.mcpGuideBtn') }}
				</el-button>
				<el-button v-if="canConfigure" type="primary" size="small" @click="openCreateApiKey">
					{{ t('message.bubu.openplatform.issueNewKeyBtn') }}
				</el-button>
			</div>
		</div>

		<el-alert
			v-if="!canConfigure"
			type="warning"
			:closable="false"
			show-icon
			:title="t('message.bubu.openplatform.akAdminOnlyAlert')"
		/>
		<template v-else>
			<div class="filter-strip">
				<TableSearchInput
					v-model="akSearch"
					size="small"
					:placeholder="t('message.bubu.openplatform.akSearchPlaceholder')"
					width="240px"
					@search="fetchApiKeys(true)"
				/>
				<el-button size="small" @click="fetchApiKeys()">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
			</div>
			<el-table
				:data="apiKeys"
				v-loading="akLoading"
				border
				row-class-name="dblclick-row"
				@row-dblclick="openEditApiKey"
			>
				<el-table-column :label="t('message.bubu.openplatform.colKeyNamePrefix')" min-width="200">
					<template #default="{ row }">
						<div style="font-weight: 600; color: var(--ah-ink-strong, #111827)">{{ row.name }}</div>
						<div class="mono" style="font-size: 12px; color: var(--ah-ink-muted, #6b7280)">{{ row.key_prefix }}••••••••</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colScopes')" min-width="240">
					<template #default="{ row }">
						<div class="chip-wrap">
							<el-tag v-for="sc in row.scopes || []" :key="sc" size="small" effect="plain">
								{{ scopeLabelMap[sc] || sc }}
							</el-tag>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colRoleCap')" width="96" align="center">
					<template #default="{ row }">
						<el-tag size="small" type="info">{{ roleLabelMap[row.workspace_role] || row.workspace_role }}</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colRateLimit')" width="145">
					<template #default="{ row }">
						<span v-if="!row.rate_limit_per_min && !row.burst_limit_per_sec" style="color: var(--ah-ink-muted, #6b7280); font-size: 12px">
							{{ t('message.bubu.openplatform.rateUnlimited') }}
						</span>
						<div v-else class="mono" style="font-size: 11.5px; color: var(--ah-ink, #334155)">
							<div v-if="row.rate_limit_per_min">{{ t('message.bubu.openplatform.ratePerMin', { count: row.rate_limit_per_min }) }}</div>
							<div v-if="row.burst_limit_per_sec">{{ t('message.bubu.openplatform.ratePerSec', { count: row.burst_limit_per_sec }) }}</div>
						</div>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colExpiresAt')" width="165">
					<template #default="{ row }">
						<span v-if="!row.expires_at" style="color: var(--ah-ink-muted, #6b7280)">{{ t('message.bubu.openplatform.neverExpires') }}</span>
						<el-tag v-else-if="row.is_expired" size="small" type="danger">{{ t('message.bubu.openplatform.expiredTag') }}</el-tag>
						<span v-else class="mono" style="font-size: 12px">{{ row.expires_at }}</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colLastUsed')" min-width="170">
					<template #default="{ row }">
						<div v-if="row.last_used_at" style="font-size: 12px">
							<div class="mono">{{ row.last_used_at }}</div>
							<div class="mono" style="color: var(--ah-ink-muted, #6b7280)">{{ row.last_used_ip }}</div>
						</div>
						<span v-else style="font-size: 12px; color: var(--ah-ink-muted, #9ca3af)">{{ t('message.bubu.openplatform.neverUsed') }}</span>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colEnabled')" width="76" align="center">
					<template #default="{ row }">
						<el-switch v-model="row.is_active" @click.stop @change="toggleApiKeyActive(row)" />
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.openplatform.colActions')" width="295" fixed="right">
					<template #default="{ row }">
						<el-button link type="success" @click.stop="openAkStats(row)">{{ t('message.bubu.openplatform.btnUsageStats') }}</el-button>
						<el-button link type="primary" @click.stop="openMcpGuide(row)">{{ t('message.bubu.openplatform.btnMcp') }}</el-button>
						<el-button link type="warning" @click.stop="handleRotateApiKey(row)">{{ t('message.bubu.openplatform.btnRotate') }}</el-button>
						<el-button link type="primary" @click.stop="openEditApiKey(row)">{{ t('message.bubu.domain.actions.edit') }}</el-button>
						<el-button link type="danger" @click.stop="deleteApiKey(row)">{{ t('message.bubu.openplatform.btnRevoke') }}</el-button>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				v-model:page="akPage"
				v-model:page-size="akPageSize"
				:total="akTotal"
				@change="fetchApiKeys()"
			/>
		</template>

		<el-dialog
			v-model="akDialogVisible"
			:title="editingAkId ? t('message.bubu.openplatform.editAkTitle') : t('message.bubu.openplatform.createAkTitle')"
			width="620px"
		>
			<el-form label-position="top">
				<div class="form-row-2">
					<el-form-item :label="t('message.bubu.openplatform.fieldAkName')" required>
						<el-input v-model="akForm.name" :placeholder="t('message.bubu.openplatform.fieldAkNamePlaceholder')" />
					</el-form-item>
					<el-form-item :label="t('message.bubu.openplatform.fieldWorkspaceRole')" required>
						<el-select v-model="akForm.workspace_role" style="width: 100%">
							<el-option :label="t('message.bubu.openplatform.roleViewer')" value="viewer" />
							<el-option :label="t('message.bubu.openplatform.roleMember')" value="member" />
							<el-option :label="t('message.bubu.openplatform.roleAdmin')" value="admin" />
						</el-select>
					</el-form-item>
				</div>

				<el-form-item :label="t('message.bubu.openplatform.fieldScopes')" required>
					<div class="event-groups">
						<div v-for="[groupName, items] in groupedScopes" :key="groupName" class="event-group-box">
							<div class="event-group-title">{{ groupName }}</div>
							<el-checkbox-group v-model="akForm.scopes">
								<el-checkbox v-for="sc in items" :key="sc.code" :value="sc.code" :title="sc.desc">
									{{ sc.label }} <span class="mono" style="font-size: 11px; color: var(--ah-ink-muted, #6b7280)">({{ sc.code }})</span>
								</el-checkbox>
							</el-checkbox-group>
						</div>
					</div>
				</el-form-item>

				<div class="form-row-2">
					<el-form-item :label="t('message.bubu.openplatform.fieldRateLimitMin')">
						<el-input-number v-model="akForm.rate_limit_per_min" :min="0" :max="100000" style="width: 100%" />
						<div class="field-help">{{ t('message.bubu.openplatform.fieldRateLimitMinHelp') }}</div>
					</el-form-item>
					<el-form-item :label="t('message.bubu.openplatform.fieldBurstLimitSec')">
						<el-input-number v-model="akForm.burst_limit_per_sec" :min="0" :max="10000" style="width: 100%" />
						<div class="field-help">{{ t('message.bubu.openplatform.fieldBurstLimitSecHelp') }}</div>
					</el-form-item>
				</div>

				<div class="form-row-2">
					<el-form-item :label="t('message.bubu.openplatform.fieldExpiresAt')">
						<el-date-picker
							v-model="akForm.expires_at"
							type="datetime"
							clearable
							:placeholder="t('message.bubu.openplatform.fieldExpiresAtPlaceholder')"
							style="width: 100%"
						/>
						<div class="field-help">{{ t('message.bubu.openplatform.fieldExpiresAtHelp') }}</div>
					</el-form-item>
					<el-form-item :label="t('message.bubu.openplatform.fieldEnabled')">
						<el-switch v-model="akForm.is_active" />
					</el-form-item>
				</div>

				<el-form-item :label="t('message.bubu.openplatform.fieldAkDesc')">
					<el-input
						v-model="akForm.description"
						type="textarea"
						:rows="2"
						:placeholder="t('message.bubu.openplatform.fieldAkDescPlaceholder')"
					/>
				</el-form-item>
			</el-form>
			<template #footer>
				<el-button @click="akDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" :loading="akSaving" @click="submitApiKey">
					{{ editingAkId ? t('message.bubu.openplatform.saveChangesBtn') : t('message.bubu.openplatform.confirmIssueKeyBtn') }}
				</el-button>
			</template>
		</el-dialog>

		<el-dialog v-model="revealKeyVisible" :title="t('message.bubu.openplatform.revealKeyTitle')" width="520px">
			<el-alert
				type="warning"
				:closable="false"
				show-icon
				style="margin-bottom: 14px"
				:title="t('message.bubu.openplatform.revealKeyWarn')"
			/>
			<div style="font-size: 13px; color: var(--ah-ink-secondary, #374151); margin-bottom: 6px">
				{{ t('message.bubu.openplatform.revealKeyNameLabel') }}<b>{{ revealedKeyName }}</b>
			</div>
			<div class="reveal-key-box mono">
				<span>{{ revealedRawKey }}</span>
				<el-button
					type="primary"
					size="small"
					@click="copyText(revealedRawKey, t('message.bubu.openplatform.copiedRawKeyMsg'))"
				>
					{{ t('message.bubu.openplatform.copyKeyBtn') }}
				</el-button>
			</div>
			<template #footer>
				<el-button type="primary" @click="revealKeyVisible = false">{{ t('message.bubu.openplatform.revealKeySavedBtn') }}</el-button>
			</template>
		</el-dialog>

		<el-drawer v-model="akStatsVisible" :title="t('message.bubu.openplatform.statsDrawerTitle')" size="820px">
			<div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px">
				<b>{{ akStatsData?.api_key_name || t('message.bubu.openplatform.loadingText') }}</b>
				<el-radio-group v-model="akStatsDays" size="small" @change="loadAkStats">
					<el-radio-button :value="1">{{ t('message.bubu.openplatform.range24h') }}</el-radio-button>
					<el-radio-button :value="7">{{ t('message.bubu.openplatform.range7d') }}</el-radio-button>
					<el-radio-button :value="30">{{ t('message.bubu.openplatform.range30d') }}</el-radio-button>
				</el-radio-group>
			</div>
			<div v-loading="akStatsLoading">
				<div v-if="akStatsData" style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 14px">
					<div style="border: 1px solid var(--ah-border, #e2e8f0); border-radius: 8px; padding: 10px">
						<div style="font-size: 12px; color: var(--ah-ink-muted, #64748b)">{{ t('message.bubu.openplatform.statTotalCalls') }}</div>
						<div style="font-size: 20px; font-weight: 700">{{ akStatsData.total_calls }}</div>
					</div>
					<div style="border: 1px solid var(--ah-border, #e2e8f0); border-radius: 8px; padding: 10px">
						<div style="font-size: 12px; color: var(--ah-ink-muted, #64748b)">{{ t('message.bubu.openplatform.statError4xx') }}</div>
						<div style="font-size: 20px; font-weight: 700; color: #d97706">{{ akStatsData.error_4xx }}</div>
					</div>
					<div style="border: 1px solid var(--ah-border, #e2e8f0); border-radius: 8px; padding: 10px">
						<div style="font-size: 12px; color: var(--ah-ink-muted, #64748b)">{{ t('message.bubu.openplatform.statThrottled429') }}</div>
						<div style="font-size: 20px; font-weight: 700; color: #dc2626">{{ akStatsData.throttled_429 }}</div>
					</div>
					<div style="border: 1px solid var(--ah-border, #e2e8f0); border-radius: 8px; padding: 10px">
						<div style="font-size: 12px; color: var(--ah-ink-muted, #64748b)">{{ t('message.bubu.openplatform.statAvgLatency') }}</div>
						<div style="font-size: 20px; font-weight: 700">{{ akStatsData.avg_latency_ms }}ms</div>
					</div>
				</div>

				<div style="font-weight: 600; margin-bottom: 6px; font-size: 13px">{{ t('message.bubu.openplatform.topEndpointsHeading') }}</div>
				<el-table :data="akStatsData?.top_endpoints || []" size="small" border style="margin-bottom: 14px">
					<el-table-column prop="method" :label="t('message.bubu.openplatform.colMethod')" width="76" />
					<el-table-column prop="path" :label="t('message.bubu.openplatform.colEndpointPath')" min-width="260" show-overflow-tooltip />
					<el-table-column prop="count" :label="t('message.bubu.openplatform.colCallCount')" width="76" align="right" />
					<el-table-column prop="error_count" :label="t('message.bubu.openplatform.colErrorCount')" width="70" align="right" />
					<el-table-column prop="avg_latency_ms" :label="t('message.bubu.openplatform.colAvgLatencyMs')" width="88" align="right" />
				</el-table>

				<div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; gap: 8px; flex-wrap: wrap">
					<div style="display: flex; align-items: center; gap: 10px">
						<span style="font-weight: 600; font-size: 13px">{{ t('message.bubu.openplatform.recentAuditHeading') }}</span>
						<el-radio-group v-if="allMcpLogs.length > 0" v-model="akStatsLogView" size="small">
							<el-radio-button value="trace">{{ t('message.bubu.openplatform.viewMcpTrace', { count: mcpTraceSteps.length }) }}</el-radio-button>
							<el-radio-button value="table">{{ t('message.bubu.openplatform.viewTableLog') }}</el-radio-button>
						</el-radio-group>
					</div>
					<el-checkbox
						v-if="allMcpLogs.length > 0 && akStatsLogView === 'trace'"
						v-model="mcpShowHandshake"
						size="small"
					>
						{{ t('message.bubu.openplatform.showHandshakeCheckbox') }}
					</el-checkbox>
				</div>

				<div v-if="allMcpLogs.length > 0 && akStatsLogView === 'trace'" class="mcp-trace-list">
					<el-timeline>
						<el-timeline-item
							v-for="(step, idx) in mcpTraceSteps"
							:key="step.id"
							:type="mcpStatusTagType(step.detail_json?.status)"
							:timestamp="`${step.created_at} · ${step.latency_ms}ms · ${step.request_id || '-'}`"
							placement="top"
						>
							<div class="mcp-step-card">
								<div class="mcp-step-head">
									<div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
										<span class="mcp-step-no">{{ t('message.bubu.openplatform.stepLabel', { n: idx + 1 }) }}</span>
										<el-tag size="small" effect="plain" type="info">{{ step.detail_json?.rpc_method || 'mcp' }}</el-tag>
										<code v-if="step.detail_json?.tool_name" class="mcp-tool-name">{{ step.detail_json.tool_name }}</code>
									</div>
									<el-tag size="small" :type="mcpStatusTagType(step.detail_json?.status)">
										{{ mcpStatusLabel(step.detail_json?.status) }}
									</el-tag>
								</div>
								<div v-if="step.detail_json?.arguments && Object.keys(step.detail_json.arguments).length > 0" class="mcp-io-block">
									<div class="mcp-io-label">{{ t('message.bubu.openplatform.ioInputLabel') }}</div>
									<pre class="mcp-io-code mono">{{ formatJsonPretty(step.detail_json.arguments) }}</pre>
								</div>
								<div v-if="step.detail_json?.error" class="mcp-io-block">
									<div class="mcp-io-label" style="color: #dc2626">{{ t('message.bubu.openplatform.ioErrorLabel') }}</div>
									<div class="mcp-err-box">{{ step.detail_json.error }}</div>
								</div>
								<div v-if="step.detail_json?.result !== undefined" class="mcp-io-block">
									<div class="mcp-io-label">{{ t('message.bubu.openplatform.ioOutputLabel') }}</div>
									<pre class="mcp-io-code mono">{{ formatJsonPretty(step.detail_json.result) }}</pre>
								</div>
							</div>
						</el-timeline-item>
					</el-timeline>
				</div>

				<el-table v-else :data="akStatsData?.recent_logs || []" size="small" border row-key="id">
					<el-table-column type="expand" width="36">
						<template #default="{ row }">
							<div class="ak-log-expand">
								<div class="ak-log-meta">
									<span><b>{{ t('message.bubu.openplatform.metaRequestId') }}</b><code>{{ row.request_id || '-' }}</code></span>
									<span><b>{{ t('message.bubu.openplatform.metaClientIp') }}</b>{{ row.client_ip || '-' }}</span>
									<span v-if="row.detail_json?.tool_name"><b>{{ t('message.bubu.openplatform.metaMcpTool') }}</b><code>{{ row.detail_json.tool_name }}</code></span>
								</div>
								<template v-if="row.detail_json && Object.keys(row.detail_json).length > 0">
									<div v-if="row.detail_json.arguments !== undefined" class="mcp-io-block">
										<div class="mcp-io-label">{{ t('message.bubu.openplatform.ioInputLabel') }}</div>
										<pre class="mcp-io-code mono">{{ formatJsonPretty(row.detail_json.arguments) }}</pre>
									</div>
									<div v-if="row.detail_json.error" class="mcp-io-block">
										<div class="mcp-io-label" style="color: #dc2626">{{ t('message.bubu.openplatform.ioErrorLabel') }}</div>
										<div class="mcp-err-box">{{ row.detail_json.error }}</div>
									</div>
									<div v-if="row.detail_json.result !== undefined" class="mcp-io-block">
										<div class="mcp-io-label">{{ t('message.bubu.openplatform.ioOutputLabel') }}</div>
										<pre class="mcp-io-code mono">{{ formatJsonPretty(row.detail_json.result) }}</pre>
									</div>
								</template>
								<div v-else style="font-size: 12px; color: var(--ah-ink-muted, #64748b)">{{ t('message.bubu.openplatform.restOnlyLogHint') }}</div>
							</div>
						</template>
					</el-table-column>
					<el-table-column prop="method" :label="t('message.bubu.openplatform.colMethod')" width="66" />
					<el-table-column prop="path" :label="t('message.bubu.openplatform.colPathOrTool')" min-width="230" show-overflow-tooltip />
					<el-table-column :label="t('message.bubu.openplatform.colStatus')" width="94">
						<template #default="{ row }">
							<el-tag
								v-if="row.detail_json?.protocol === 'mcp'"
								size="small"
								:type="mcpStatusTagType(row.detail_json?.status)"
							>
								{{ mcpStatusLabel(row.detail_json?.status) }}
							</el-tag>
							<el-tag v-else size="small" :type="row.status_code < 400 ? 'success' : row.status_code === 429 ? 'danger' : 'warning'">
								{{ row.status_code }}
							</el-tag>
						</template>
					</el-table-column>
					<el-table-column prop="latency_ms" :label="t('message.bubu.openplatform.colLatencyMs')" width="84" align="right" />
					<el-table-column prop="created_at" :label="t('message.bubu.openplatform.colTime')" width="155" />
				</el-table>
			</div>
		</el-drawer>

		<el-dialog v-model="mcpDialogVisible" :title="t('message.bubu.openplatform.mcpGuideTitle')" width="660px">
			<el-alert
				type="success"
				:closable="false"
				show-icon
				style="margin-bottom: 12px"
				:title="t('message.bubu.openplatform.mcpGuideAlert')"
			/>
			<div class="code-label">{{ t('message.bubu.openplatform.mcpStep1Label') }}</div>
			<pre class="code-block mono">{{ mcpClientConfigJson }}</pre>
			<div style="text-align: right; margin-bottom: 12px">
				<el-button
					size="small"
					type="primary"
					plain
					@click="copyText(mcpClientConfigJson, t('message.bubu.openplatform.copiedMcpJsonMsg'))"
				>
					{{ t('message.bubu.openplatform.copyMcpJsonBtn') }}
				</el-button>
			</div>

			<div class="code-label">{{ t('message.bubu.openplatform.mcpStep2Label') }}</div>
			<pre class="code-block mono">{{ pythonExampleCode }}</pre>
			<div style="text-align: right">
				<el-button
					size="small"
					plain
					@click="copyText(pythonExampleCode, t('message.bubu.openplatform.copiedPythonMsg'))"
				>
					{{ t('message.bubu.openplatform.copyPythonBtn') }}
				</el-button>
			</div>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.chip-wrap {
	display: flex;
	flex-wrap: wrap;
	gap: 4px;
}
.filter-strip {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.ak-banner {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 12px;
	flex-wrap: wrap;
	background: var(--ah-surface-subtle, #fafbfc);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
	padding: 12px 14px;
	margin-bottom: 14px;
}
.curl-box {
	margin-top: 6px;
	display: inline-flex;
	align-items: center;
	gap: 8px;
	background: #18181b;
	color: #e4e4e7;
	padding: 4px 10px;
	border-radius: 6px;
	font-size: 12px;
}
.form-row-2 {
	display: grid;
	grid-template-columns: 1fr 1fr;
	gap: 12px;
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
.code-label {
	font-size: 12px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #374151);
	margin: 10px 0 4px;
}
.code-block {
	background: #0f172a;
	color: #e2e8f0;
	padding: 10px 12px;
	border-radius: 6px;
	font-size: 12px;
	max-height: 200px;
	overflow: auto;
	margin: 0;
	white-space: pre-wrap;
	word-break: break-all;
}
.reveal-key-box {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #f4f4f5);
	border: 1px solid #d4d4d8;
	border-radius: 8px;
	font-size: 13px;
	word-break: break-all;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.mcp-trace-list {
	padding: 6px 4px 0 4px;
}
.mcp-step-card {
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 8px;
	padding: 10px 12px;
	background: var(--ah-surface-subtle, #f8fafc);
}
.mcp-step-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 8px;
	margin-bottom: 8px;
}
.mcp-step-no {
	font-weight: 700;
	font-size: 12.5px;
	color: var(--ah-ink, #1e293b);
}
.mcp-tool-name {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-tint-indigo-fg, #3730a3);
	background: var(--ah-tint-indigo-bg, #eef2ff);
	border: 1px solid var(--ah-tint-indigo-border, #c7d2fe);
	padding: 2px 7px;
	border-radius: 5px;
}
.mcp-io-block {
	margin-top: 8px;
}
.mcp-io-label {
	font-size: 11.5px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #475569);
	margin-bottom: 4px;
}
.mcp-io-code {
	margin: 0;
	padding: 8px 10px;
	background: #0f172a;
	color: #e2e8f0;
	border-radius: 6px;
	font-size: 11.5px;
	line-height: 1.45;
	max-height: 220px;
	overflow: auto;
	white-space: pre-wrap;
	word-break: break-word;
}
.mcp-err-box {
	padding: 7px 10px;
	background: var(--ah-tint-danger-bg, #fef2f2);
	border: 1px solid var(--ah-tint-danger-border, #fecaca);
	color: var(--ah-tint-danger-fg, #991b1b);
	border-radius: 6px;
	font-size: 12px;
}
.ak-log-expand {
	padding: 10px 16px;
	background: var(--ah-surface-subtle, #f8fafc);
}
.ak-log-meta {
	display: flex;
	gap: 16px;
	flex-wrap: wrap;
	font-size: 12px;
	color: var(--ah-ink-secondary, #475569);
	margin-bottom: 6px;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
</style>
