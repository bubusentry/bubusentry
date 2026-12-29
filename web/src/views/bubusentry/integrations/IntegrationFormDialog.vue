<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	integrationApi,
	type AdapterAuthModeSpec,
	type AdapterConfigFieldSpec,
	type AdapterMetadata,
	type AdapterType,
	type AuthMode,
	type IntegrationItem,
} from '/@/api/bubusentry/integration';
import {
	integrationAuthModeDesc,
	integrationAuthModeLabel,
	pluginDescription,
	pluginFieldHelp,
	pluginFieldLabel,
	pluginFieldOptionLabel,
	pluginFieldPlaceholder,
	pluginName,
} from '/@/utils/pluginI18n';

const props = defineProps<{
	adapters: AdapterMetadata[];
	adapterMap: Record<string, AdapterMetadata>;
	canConfigure: boolean;
	generateRandomToken: () => string;
	copyText: (text: string, label: string) => Promise<void>;
}>();

const emit = defineEmits<{
	(e: 'created', created: IntegrationItem): void;
	(e: 'updated', updated: IntegrationItem): void;
}>();

const { t } = useI18n();

const formDialogVisible = ref(false);
const editingId = ref<number | null>(null);
const editingOriginAdapter = ref<string>('');
const editingOriginAuthMode = ref<string>('');
const lastSelectedAuthMode = ref<string>('');
const submitting = ref(false);
const revealingSecret = ref(false);

const form = reactive({
	name: '',
	description: '',
	adapter_type: '' as AdapterType,
	auth_mode: '' as AuthMode,
	auth_config: {} as Record<string, any>,
	masked_auth_config: {} as Record<string, string>,
	clear_auth_config_keys: [] as string[],
	rate_limit_rpm: 600,
	auto_resolve_minutes: 0,
	webhook_url: '',
	secret: '',
	is_active: true,
});

function resolveCreateAdapterSelection(presetAdapter?: AdapterType | Event) {
	return typeof presetAdapter === 'string' && presetAdapter.trim() ? presetAdapter.trim() : '';
}

function getAdapterAuthModes(adapter?: AdapterMetadata | null) {
	return Array.isArray(adapter?.auth_modes) ? adapter!.auth_modes : [];
}

function getSelectedAuthModeSpec(adapter?: AdapterMetadata | null, authMode?: string) {
	if (!adapter || !authMode) return null;
	return getAdapterAuthModes(adapter).find((m) => m.key === authMode) || null;
}

function getActiveConfigFields(adapter?: AdapterMetadata | null, authMode?: string) {
	if (!adapter) return [];
	const modeSpec = getSelectedAuthModeSpec(adapter, authMode);
	const merged: AdapterConfigFieldSpec[] = [];
	const indexByKey: Record<string, number> = {};
	const sources = [...(adapter.config_schema || []), ...(modeSpec?.config_fields || [])];
	for (const field of sources) {
		if (!field || !field.key) continue;
		if (field.key in indexByKey) {
			merged[indexByKey[field.key]] = field;
		} else {
			indexByKey[field.key] = merged.length;
			merged.push(field);
		}
	}
	return merged;
}

function isSensitiveField(field: AdapterConfigFieldSpec) {
	return Boolean(field.sensitive || field.field_type === 'password');
}

function normalizeSelectOption(opt: { label: string; value: string } | string) {
	if (typeof opt === 'string') return { label: opt, value: opt };
	return { label: opt.label || opt.value, value: opt.value };
}

function initAuthConfigState(
	fields: AdapterConfigFieldSpec[],
	existing?: Record<string, any> | null,
	isEdit = false
) {
	const values: Record<string, any> = {};
	const masked: Record<string, string> = {};
	const src = existing || {};
	for (const f of fields) {
		const sensitive = isSensitiveField(f);
		const hasExisting =
			Object.prototype.hasOwnProperty.call(src, f.key) && src[f.key] !== undefined && src[f.key] !== null;
		if (sensitive && isEdit) {
			if (hasExisting && String(src[f.key]).trim()) {
				masked[f.key] = String(src[f.key]);
			}
			values[f.key] = '';
		} else if (hasExisting) {
			values[f.key] = src[f.key];
		} else if (f.default !== undefined && f.default !== null) {
			values[f.key] = f.default;
		} else if (f.field_type === 'switch' || f.field_type === 'boolean') {
			values[f.key] = false;
		} else if (f.field_type === 'number') {
			values[f.key] = undefined;
		} else {
			values[f.key] = '';
		}
	}
	return { values, masked };
}

function resetConfigForAdapterSwitch(nextAdapter: AdapterMetadata | null | undefined) {
	if (!nextAdapter) {
		return { auth_mode: '', values: {}, masked: {}, clearKeys: [] as string[] };
	}
	const modes = getAdapterAuthModes(nextAdapter);
	const nextAuthMode = nextAdapter.default_auth_mode || (modes[0]?.key ?? '');
	const fields = getActiveConfigFields(nextAdapter, nextAuthMode);
	// IN-02a: Never inherit any config/credential values across different adapters
	const { values, masked } = initAuthConfigState(fields, {}, false);
	return { auth_mode: nextAuthMode, values, masked, clearKeys: [] as string[] };
}

function resetConfigForAuthModeSwitch(
	adapter: AdapterMetadata | null | undefined,
	prevMode: string,
	nextMode: string,
	prevValues: Record<string, any>,
	prevMasked: Record<string, string>,
	sameOriginAdapter: boolean,
	prevClearKeys: string[] = []
) {
	if (!adapter) {
		return { values: {}, masked: {}, clearKeys: [] as string[] };
	}
	const oldModeSpec = getSelectedAuthModeSpec(adapter, prevMode);
	const newModeSpec = getSelectedAuthModeSpec(adapter, nextMode);
	const oldModeKeys = new Set((oldModeSpec?.config_fields || []).map((f) => f.key).filter(Boolean));
	const newModeKeys = new Set((newModeSpec?.config_fields || []).map((f) => f.key).filter(Boolean));
	const oldActiveMap: Record<string, AdapterConfigFieldSpec> = {};
	for (const f of getActiveConfigFields(adapter, prevMode)) {
		if (f && f.key) oldActiveMap[f.key] = f;
	}
	const activeFields = getActiveConfigFields(adapter, nextMode);
	// IN-02a & IN-03c: Only adapter-level `config_schema` keys NOT overridden by either old or new mode
	// and with identical effective sensitivity may carry across auth_mode switch.
	// Keep server-saved masks, unsaved draft inputs, and explicit clear flags strictly separate.
	const adapterLevelMap: Record<string, AdapterConfigFieldSpec> = {};
	for (const f of adapter.config_schema || []) {
		if (f && f.key) adapterLevelMap[f.key] = f;
	}
	const prevClearSet = new Set(prevClearKeys || []);
	const { values, masked } = initAuthConfigState(activeFields, {}, false);
	const nextClearKeys: string[] = [];

	for (const f of activeFields) {
		const baseDef = adapterLevelMap[f.key];
		const oldDef = oldActiveMap[f.key];
		if (!baseDef || !oldDef) continue;
		if (oldModeKeys.has(f.key) || newModeKeys.has(f.key)) continue;
		if (isSensitiveField(oldDef) !== isSensitiveField(f) || isSensitiveField(baseDef) !== isSensitiveField(f)) {
			continue;
		}
		if (isSensitiveField(f)) {
			if (sameOriginAdapter && prevMasked[f.key]) {
				masked[f.key] = String(prevMasked[f.key]);
			}
			if (sameOriginAdapter && prevClearSet.has(f.key)) {
				nextClearKeys.push(f.key);
				values[f.key] = '';
			} else if (Object.prototype.hasOwnProperty.call(prevValues, f.key) && String(prevValues[f.key] ?? '').trim()) {
				values[f.key] = String(prevValues[f.key]);
			} else {
				values[f.key] = '';
			}
		} else if (Object.prototype.hasOwnProperty.call(prevValues, f.key)) {
			values[f.key] = prevValues[f.key];
		}
	}
	return { values, masked, clearKeys: nextClearKeys };
}

function buildIntegrationSubmitPayload(
	formState: {
		name: string;
		description: string;
		adapter_type: string;
		auth_mode: string;
		auth_config: Record<string, any>;
		clear_auth_config_keys: string[];
		rate_limit_rpm: number;
		auto_resolve_minutes: number;
		webhook_url: string;
		secret: string;
		is_active: boolean;
	},
	activeFields: AdapterConfigFieldSpec[],
	isEdit: boolean,
	requiresSecret: boolean
) {
	const clearSet = new Set(formState.clear_auth_config_keys || []);
	const authCfg: Record<string, any> = {};
	for (const f of activeFields) {
		const rawVal = formState.auth_config[f.key];
		if (isSensitiveField(f)) {
			if (isEdit && clearSet.has(f.key)) {
				continue;
			}
			const txt = String(rawVal ?? '').trim();
			if (isEdit && (!txt || txt.includes('****'))) {
				continue;
			}
			if (txt) {
				authCfg[f.key] = txt;
			}
		} else if (rawVal !== undefined) {
			authCfg[f.key] = rawVal;
		}
	}

	const payload: Partial<IntegrationItem> = {
		name: formState.name.trim(),
		description: formState.description,
		adapter_type: formState.adapter_type,
		auth_mode: formState.auth_mode,
		auth_config: authCfg,
		rate_limit_rpm: formState.rate_limit_rpm,
		auto_resolve_minutes: formState.auto_resolve_minutes,
		is_active: formState.is_active,
	};
	if (isEdit && clearSet.size > 0) {
		payload.clear_auth_config_keys = Array.from(clearSet);
	}
	if (formState.webhook_url.trim()) {
		payload.webhook_url = formState.webhook_url.trim();
	} else if (isEdit) {
		payload.webhook_url = '';
	}
	const trimmedSec = (formState.secret || '').trim();
	if (requiresSecret && trimmedSec && !trimmedSec.includes('****')) {
		payload.secret = trimmedSec;
	}
	return payload;
}

const selectedAdapter = computed<AdapterMetadata | null>(
	() => (form.adapter_type ? props.adapterMap[form.adapter_type] || null : null)
);
const selectedAuthModes = computed<AdapterAuthModeSpec[]>(() => getAdapterAuthModes(selectedAdapter.value));
const selectedAuthModeSpec = computed<AdapterAuthModeSpec | null>(() =>
	getSelectedAuthModeSpec(selectedAdapter.value, form.auth_mode)
);
const activeConfigFields = computed<AdapterConfigFieldSpec[]>(() =>
	getActiveConfigFields(selectedAdapter.value, form.auth_mode)
);
const requiresSharedSecret = computed<boolean>(() =>
	selectedAuthModeSpec.value ? selectedAuthModeSpec.value.requires_secret !== false : false
);
const isSameEditScope = computed<boolean>(
	() => Boolean(editingId.value && form.adapter_type === editingOriginAdapter.value)
);

function toggleClearSensitiveKey(key: string, checked: boolean) {
	const next = new Set(form.clear_auth_config_keys);
	if (checked) {
		next.add(key);
		form.auth_config[key] = '';
	} else {
		next.delete(key);
	}
	form.clear_auth_config_keys = Array.from(next);
}

function handleAdapterChange(nextAdapterType: string) {
	const meta = props.adapterMap[nextAdapterType] || null;
	const nextState = resetConfigForAdapterSwitch(meta);
	form.auth_mode = nextState.auth_mode;
	lastSelectedAuthMode.value = nextState.auth_mode;
	form.auth_config = nextState.values;
	form.masked_auth_config = nextState.masked;
	form.clear_auth_config_keys = nextState.clearKeys;
}

function handleAuthModeChange(nextMode: string) {
	const sameOriginAdapter = Boolean(editingId.value && form.adapter_type === editingOriginAdapter.value);
	const prevMode = lastSelectedAuthMode.value || editingOriginAuthMode.value;
	const nextState = resetConfigForAuthModeSwitch(
		selectedAdapter.value,
		prevMode,
		nextMode,
		form.auth_config,
		form.masked_auth_config,
		sameOriginAdapter,
		form.clear_auth_config_keys
	);
	lastSelectedAuthMode.value = nextMode;
	form.auth_config = nextState.values;
	form.masked_auth_config = nextState.masked;
	form.clear_auth_config_keys = nextState.clearKeys;
}

function openCreate(presetAdapter?: AdapterType | Event) {
	if (!props.canConfigure) return;
	editingId.value = null;
	editingOriginAdapter.value = '';
	editingOriginAuthMode.value = '';
	form.name = '';
	form.description = '';
	form.adapter_type = resolveCreateAdapterSelection(presetAdapter);
	const presetMeta = form.adapter_type ? props.adapterMap[form.adapter_type] || null : null;
	form.auth_mode = presetMeta ? presetMeta.default_auth_mode || (presetMeta.auth_modes?.[0]?.key ?? '') : '';
	lastSelectedAuthMode.value = form.auth_mode;
	const fields = getActiveConfigFields(presetMeta, form.auth_mode);
	const { values, masked } = initAuthConfigState(fields, {}, false);
	form.auth_config = values;
	form.masked_auth_config = masked;
	form.clear_auth_config_keys = [];
	form.rate_limit_rpm = 600;
	form.auto_resolve_minutes = 0;
	form.webhook_url = '';
	form.secret = '';
	form.is_active = true;
	formDialogVisible.value = true;
}

async function openEdit(item: IntegrationItem) {
	if (!props.canConfigure) return;
	editingId.value = item.id;
	editingOriginAdapter.value = item.adapter_type;
	editingOriginAuthMode.value = item.auth_mode;
	lastSelectedAuthMode.value = item.auth_mode;
	form.name = item.name;
	form.description = item.description || '';
	form.adapter_type = item.adapter_type;
	form.auth_mode = item.auth_mode;
	const meta = props.adapterMap[item.adapter_type] || null;
	const fields = getActiveConfigFields(meta, item.auth_mode);
	const { values, masked } = initAuthConfigState(fields, item.auth_config || {}, true);
	form.auth_config = values;
	form.masked_auth_config = masked;
	form.clear_auth_config_keys = [];
	form.rate_limit_rpm = item.rate_limit_rpm;
	form.auto_resolve_minutes = item.auto_resolve_minutes || 0;
	form.webhook_url = item.webhook_url;
	form.secret = '';
	form.is_active = item.is_active;
	formDialogVisible.value = true;

	revealingSecret.value = true;
	try {
		const cred = await integrationApi.revealSecret(item.id);
		if (editingId.value === item.id) {
			form.webhook_url = cred.webhook_url;
			form.secret = cred.plain_secret || '';
		}
	} catch {
		// Non-admin viewer or failed reveal; keep secret empty (unchanged on save)
	} finally {
		revealingSecret.value = false;
	}
}

async function submitForm() {
	if (!form.name.trim()) {
		ElMessage.warning(t('message.bubu.integrations.msgNameRequired'));
		return;
	}
	if (!form.adapter_type) {
		ElMessage.warning(t('message.bubu.integrations.msgAdapterRequired'));
		return;
	}
	if (!form.auth_mode) {
		ElMessage.warning(t('message.bubu.integrations.msgAuthModeRequired'));
		return;
	}
	for (const f of activeConfigFields.value) {
		if (!f.required) continue;
		const val = form.auth_config[f.key];
		const isSens = isSensitiveField(f);
		const hasSavedMasked = Boolean(editingId.value && form.masked_auth_config[f.key]);
		const cleared = form.clear_auth_config_keys.includes(f.key);
		if (f.field_type === 'number') {
			if (val === undefined || val === null || val === '') {
				ElMessage.warning(t('message.bubu.integrations.msgFieldRequired', { label: f.label }));
				return;
			}
		} else if (isSens) {
			const txt = String(val ?? '').trim();
			if (cleared || (!txt && !hasSavedMasked)) {
				ElMessage.warning(t('message.bubu.integrations.msgSecretFieldRequired', { label: f.label }));
				return;
			}
		} else if (!String(val ?? '').trim()) {
			ElMessage.warning(t('message.bubu.integrations.msgFieldRequired', { label: f.label }));
			return;
		}
	}

	submitting.value = true;
	try {
		const payload = buildIntegrationSubmitPayload(
			form,
			activeConfigFields.value,
			Boolean(editingId.value && form.adapter_type === editingOriginAdapter.value),
			requiresSharedSecret.value
		);

		if (editingId.value) {
			const updated = await integrationApi.update(editingId.value, payload);
			formDialogVisible.value = false;
			ElMessage.success(t('message.bubu.integrations.msgUpdated'));
			emit('updated', updated);
		} else {
			const created = await integrationApi.create(payload);
			formDialogVisible.value = false;
			ElMessage.success(t('message.bubu.integrations.msgCreated'));
			emit('created', created);
		}
	} finally {
		submitting.value = false;
	}
}

defineExpose({ openCreate, openEdit });
</script>

<template>
	<el-dialog
		v-model="formDialogVisible"
		:title="editingId ? t('message.bubu.integrations.editDialogTitle') : t('message.bubu.integrations.createDialogTitle')"
		width="620px"
	>
		<el-form label-width="130px" v-loading="revealingSecret">
			<el-form-item :label="t('message.bubu.integrations.fieldName')" required>
				<el-input v-model="form.name" :placeholder="t('message.bubu.integrations.fieldNamePlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.integrations.fieldAdapter')" required>
				<el-select
					v-model="form.adapter_type"
					:placeholder="t('message.bubu.integrations.fieldAdapterPlaceholder')"
					filterable
					style="width: 100%"
					@change="handleAdapterChange"
				>
					<el-option v-for="a in adapters" :key="a.adapter_type" :label="pluginName('integrations', a.adapter_type, a.display_name)" :value="a.adapter_type" />
				</el-select>
				<div v-if="selectedAdapter?.description" class="field-help">
					{{ pluginDescription('integrations', selectedAdapter.adapter_type, selectedAdapter.description) }}
				</div>
			</el-form-item>

			<el-alert
				v-if="!form.adapter_type"
				type="info"
				:closable="false"
				show-icon
				style="margin-bottom: 14px"
				:title="t('message.bubu.integrations.selectAdapterHint')"
			/>

			<template v-else>
				<el-form-item :label="t('message.bubu.integrations.fieldAuthMode')" required>
					<el-select
						v-model="form.auth_mode"
						:placeholder="t('message.bubu.integrations.fieldAuthModePlaceholder')"
						style="width: 100%"
						@change="handleAuthModeChange"
					>
						<el-option v-for="m in selectedAuthModes" :key="m.key" :label="integrationAuthModeLabel(m.key, m.label)" :value="m.key" />
					</el-select>
					<div v-if="selectedAuthModeSpec?.description" class="field-help">
						{{ integrationAuthModeDesc(selectedAuthModeSpec.key, selectedAuthModeSpec.description) }}
					</div>
				</el-form-item>

				<!-- Metadata-driven adapter & custom auth config fields -->
				<template v-for="field in activeConfigFields" :key="field.key">
					<el-form-item :label="pluginFieldLabel('integrations', form.adapter_type, field.key, field.label)" :required="Boolean(field.required)">
						<template v-if="field.field_type === 'select'">
							<el-select
								v-model="form.auth_config[field.key]"
								:placeholder="pluginFieldPlaceholder('integrations', form.adapter_type, field.key, field.placeholder) || t('message.bubu.integrations.selectFieldPlaceholder', { label: pluginFieldLabel('integrations', form.adapter_type, field.key, field.label) })"
								style="width: 100%"
							>
								<el-option
									v-for="opt in (field.options || []).map(normalizeSelectOption)"
									:key="opt.value"
									:label="pluginFieldOptionLabel('integrations', form.adapter_type, field.key, opt.value, opt.label)"
									:value="opt.value"
								/>
							</el-select>
						</template>
						<template v-else-if="field.field_type === 'number'">
							<el-input-number
								v-model="form.auth_config[field.key]"
								:min="field.min"
								:max="field.max"
								style="width: 100%"
							/>
						</template>
						<template v-else-if="field.field_type === 'switch' || field.field_type === 'boolean'">
							<el-switch v-model="form.auth_config[field.key]" />
						</template>
						<template v-else-if="field.field_type === 'textarea'">
							<el-input
								v-model="form.auth_config[field.key]"
								type="textarea"
								:rows="2"
								:placeholder="pluginFieldPlaceholder('integrations', form.adapter_type, field.key, field.placeholder || '')"
							/>
						</template>
						<template v-else-if="isSensitiveField(field)">
							<div class="sensitive-field-wrap">
								<el-input
									v-model="form.auth_config[field.key]"
									show-password
									:disabled="form.clear_auth_config_keys.includes(field.key)"
									:placeholder="
										isSameEditScope && form.masked_auth_config[field.key]
											? t('message.bubu.integrations.secretSavedPlaceholder', { mask: form.masked_auth_config[field.key] })
											: pluginFieldPlaceholder('integrations', form.adapter_type, field.key, field.placeholder) || t('message.bubu.integrations.inputFieldPlaceholder', { label: pluginFieldLabel('integrations', form.adapter_type, field.key, field.label) })
									"
								/>
								<el-checkbox
									v-if="isSameEditScope && form.masked_auth_config[field.key] && !field.required"
									:model-value="form.clear_auth_config_keys.includes(field.key)"
									@change="(val: any) => toggleClearSensitiveKey(field.key, Boolean(val))"
								>
									{{ t('message.bubu.integrations.clearSavedSecretCheck') }}
								</el-checkbox>
							</div>
						</template>
						<template v-else>
							<el-input
								v-model="form.auth_config[field.key]"
								:placeholder="pluginFieldPlaceholder('integrations', form.adapter_type, field.key, field.placeholder) || t('message.bubu.integrations.inputFieldPlaceholder', { label: pluginFieldLabel('integrations', form.adapter_type, field.key, field.label) })"
							/>
						</template>
						<div v-if="field.help_text" class="field-help">{{ pluginFieldHelp('integrations', form.adapter_type, field.key, field.help_text) }}</div>
					</el-form-item>
				</template>

				<el-form-item :label="t('message.bubu.integrations.webhookUrlLabel')">
					<el-input
						v-model="form.webhook_url"
						:placeholder="t('message.bubu.integrations.fieldWebhookUrlPlaceholder')"
						clearable
					/>
					<div class="field-help">
						{{ t('message.bubu.integrations.fieldWebhookUrlHelp') }}
					</div>
				</el-form-item>

				<el-form-item v-if="requiresSharedSecret" :label="t('message.bubu.integrations.secretTokenLabel')">
					<div class="inline-field">
						<el-input
							v-model="form.secret"
							show-password
							:placeholder="t('message.bubu.integrations.fieldSecretPlaceholder')"
						/>
						<el-button @click="form.secret = generateRandomToken()">
							{{ t('message.bubu.integrations.generateRandomBtn') }}
						</el-button>
						<el-button
							v-if="form.secret"
							@click="copyText(form.secret, t('message.bubu.integrations.secretLabelShort'))"
						>
							{{ t('message.bubu.domain.actions.copy') }}
						</el-button>
					</div>
					<div class="field-help">
						{{ t('message.bubu.integrations.fieldSecretHelp') }}
					</div>
				</el-form-item>
			</template>

			<el-row :gutter="12">
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.integrations.fieldRateLimit')">
						<el-input-number v-model="form.rate_limit_rpm" :min="0" :max="100000" :step="100" style="width: 100%" />
					</el-form-item>
				</el-col>
				<el-col :span="12">
					<el-form-item :label="t('message.bubu.integrations.fieldAutoResolve')">
						<el-input-number v-model="form.auto_resolve_minutes" :min="0" :max="43200" style="width: 100%" />
					</el-form-item>
				</el-col>
			</el-row>
			<el-form-item :label="t('message.bubu.integrations.fieldActive')">
				<el-switch v-model="form.is_active" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.integrations.fieldDesc')">
				<el-input
					v-model="form.description"
					type="textarea"
					:rows="2"
					:placeholder="t('message.bubu.integrations.fieldDescPlaceholder')"
				/>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="formDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="submitting" @click="submitForm">
				{{ editingId ? t('message.bubu.integrations.saveChangesBtn') : t('message.bubu.integrations.createSubmitBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.inline-field {
	display: flex;
	gap: 8px;
	width: 100%;
	align-items: center;
}
.sensitive-field-wrap {
	width: 100%;
	display: flex;
	flex-direction: column;
	gap: 4px;
}
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 4px;
	line-height: 1.4;
}
</style>
