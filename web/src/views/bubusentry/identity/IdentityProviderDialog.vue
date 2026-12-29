<script setup lang="ts">
import { computed, reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	identityApi,
	type IdentityPluginSpec,
	type IdentityProviderItem,
} from '/@/api/bubusentry/identity';
import { pluginFieldLabel, pluginFieldOptionLabel, pluginFieldPlaceholder, pluginName } from '/@/utils/pluginI18n';

const props = defineProps<{
	plugins: IdentityPluginSpec[];
	roleOptions: Array<{ id: number; name: string; key: string }>;
}>();

const emit = defineEmits<{
	(e: 'saved'): void;
}>();

const { t } = useI18n();

const dialogVisible = ref(false);
const editingId = ref<number | null>(null);
const saving = ref(false);

const form = reactive({
	name: '',
	plugin_type: 'wecom_directory',
	description: '',
	is_active: true,
	config_json: {} as Record<string, any>,
	sync_enabled: false,
	sync_interval_minutes: 60,
	root_dept_name: '',
	match_priority: ['external_uid', 'mobile', 'email'] as string[],
	auto_create_users: true,
	auto_update_users: true,
	default_role_ids: [] as number[],
	departed_user_policy: 'keep' as 'keep' | 'disable',
	sso_enabled: false,
	sso_auto_create_user: false,
	login_code_enabled: false,
});

const selectedPluginSpec = computed(
	() => props.plugins.find((p) => p.plugin_type === form.plugin_type) || null
);

const matchPriorityOptions = computed(() => [
	{ label: t('message.bubu.identity.matchOptExternalUid'), value: 'external_uid' },
	{ label: t('message.bubu.identity.matchOptMobile'), value: 'mobile' },
	{ label: t('message.bubu.identity.matchOptEmail'), value: 'email' },
]);

const currentOrigin = typeof window !== 'undefined' ? window.location.origin : '';
const currentHost = typeof window !== 'undefined' ? window.location.host : '';
const computedSsoCallbackUrl = computed(() => {
	const custom = String(form.config_json?.sso_redirect_uri || '').trim();
	const base = custom || `${currentOrigin}/`;
	if (!editingId.value) return base;
	if (base.includes('sso_provider=')) return base;
	return `${base}${base.includes('?') ? '&' : '?'}sso_provider=${editingId.value}`;
});

const ssoGuideText = computed(() => {
	if (form.plugin_type === 'wecom_directory') {
		return t('message.bubu.identity.ssoGuideWecom', { host: currentHost });
	}
	if (form.plugin_type === 'feishu_directory') {
		return t('message.bubu.identity.ssoGuideFeishu');
	}
	if (form.plugin_type === 'dingtalk_directory') {
		return t('message.bubu.identity.ssoGuideDingtalk');
	}
	return t('message.bubu.identity.ssoGuideDefault');
});

async function copySsoText(val: string, label: string) {
	try {
		await navigator.clipboard.writeText(val);
		ElMessage.success(t('message.bubu.identity.copiedItem', { label }));
	} catch {
		ElMessage.info(val);
	}
}

function initConfigFromSpec(spec: IdentityPluginSpec | null, existing?: Record<string, any>) {
	const cfg: Record<string, any> = {};
	for (const f of spec?.config_schema || []) {
		if (existing && existing[f.key] !== undefined) {
			cfg[f.key] = existing[f.key];
		} else {
			cfg[f.key] = f.default ?? '';
		}
	}
	return cfg;
}

function openCreate(pluginType?: string) {
	editingId.value = null;
	const targetType = pluginType || props.plugins[0]?.plugin_type || 'wecom_directory';
	const spec = props.plugins.find((p) => p.plugin_type === targetType) || null;
	form.name = '';
	form.plugin_type = targetType;
	form.description = '';
	form.is_active = true;
	form.config_json = initConfigFromSpec(spec);
	form.sync_enabled = false;
	form.sync_interval_minutes = 60;
	form.root_dept_name = '';
	form.match_priority = ['external_uid', 'mobile', 'email'];
	form.auto_create_users = true;
	form.auto_update_users = true;
	form.default_role_ids = [];
	form.departed_user_policy = 'keep';
	form.sso_enabled = false;
	form.sso_auto_create_user = false;
	form.login_code_enabled = false;
	dialogVisible.value = true;
}

function openEdit(row: IdentityProviderItem) {
	editingId.value = row.id;
	const spec = props.plugins.find((p) => p.plugin_type === row.plugin_type) || null;
	form.name = row.name;
	form.plugin_type = row.plugin_type;
	form.description = row.description || '';
	form.is_active = row.is_active;
	form.config_json = initConfigFromSpec(spec, row.config_json || {});
	form.sync_enabled = row.sync_enabled;
	form.sync_interval_minutes = row.sync_interval_minutes || 60;
	form.root_dept_name = row.root_dept_name || '';
	form.match_priority = row.match_priority?.length ? [...row.match_priority] : ['external_uid', 'mobile', 'email'];
	form.auto_create_users = row.auto_create_users;
	form.auto_update_users = row.auto_update_users;
	form.default_role_ids = [...(row.default_role_ids || [])];
	form.departed_user_policy = row.departed_user_policy || 'keep';
	form.sso_enabled = row.sso_enabled;
	form.sso_auto_create_user = row.sso_auto_create_user;
	form.login_code_enabled = row.login_code_enabled;
	dialogVisible.value = true;
}

function handlePluginTypeChange(val: string) {
	const spec = props.plugins.find((p) => p.plugin_type === val) || null;
	form.config_json = initConfigFromSpec(spec);
}

async function submitForm() {
	if (!form.name.trim()) {
		ElMessage.warning(t('message.bubu.identity.nameRequired'));
		return;
	}
	saving.value = true;
	try {
		const payload: Partial<IdentityProviderItem> = {
			name: form.name.trim(),
			plugin_type: form.plugin_type,
			description: form.description.trim(),
			is_active: form.is_active,
			config_json: { ...form.config_json },
			sync_enabled: form.sync_enabled,
			sync_interval_minutes: form.sync_interval_minutes,
			root_dept_name: form.root_dept_name.trim(),
			match_priority: form.match_priority,
			auto_create_users: form.auto_create_users,
			auto_update_users: form.auto_update_users,
			default_role_ids: form.default_role_ids,
			departed_user_policy: form.departed_user_policy,
			sso_enabled: form.sso_enabled,
			sso_auto_create_user: form.sso_auto_create_user,
			login_code_enabled: form.login_code_enabled,
		};
		if (editingId.value) {
			await identityApi.updateProvider(editingId.value, payload);
			ElMessage.success(t('message.bubu.identity.providerUpdatedMsg'));
		} else {
			await identityApi.createProvider(payload);
			ElMessage.success(t('message.bubu.identity.providerCreatedMsg'));
		}
		dialogVisible.value = false;
		emit('saved');
	} finally {
		saving.value = false;
	}
}

defineExpose({ openCreate, openEdit });
</script>

<template>
	<el-dialog
		v-model="dialogVisible"
		:title="editingId ? t('message.bubu.identity.editProviderTitle') : t('message.bubu.identity.createProviderTitle')"
		width="700px"
		destroy-on-close
	>
		<el-form class="provider-config-form" label-width="175px" size="default">
			<el-form-item :label="t('message.bubu.identity.fieldPluginType')" required>
				<el-select
					v-model="form.plugin_type"
					:disabled="Boolean(editingId)"
					style="width: 100%"
					@change="handlePluginTypeChange"
				>
					<el-option
						v-for="spec in plugins"
						:key="spec.plugin_type"
						:label="pluginName('identity', spec.plugin_type, spec.display_name)"
						:value="spec.plugin_type"
					/>
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldProviderName')" required>
				<el-input v-model="form.name" :placeholder="t('message.bubu.identity.fieldProviderNamePlaceholder')" />
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldDescription')">
				<el-input v-model="form.description" :placeholder="t('message.bubu.identity.fieldDescriptionPlaceholder')" />
			</el-form-item>

			<el-divider content-position="left">{{ t('message.bubu.identity.dividerCredentials') }}</el-divider>
			<template v-for="field in selectedPluginSpec?.config_schema || []" :key="field.key">
				<el-form-item :label="pluginFieldLabel('identity', selectedPluginSpec?.plugin_type, field.key, field.label)" :required="Boolean(field.required)">
					<el-select v-if="field.type === 'select'" v-model="form.config_json[field.key]" style="width: 100%">
						<el-option
							v-for="opt in field.options || []"
							:key="opt.value"
							:label="pluginFieldOptionLabel('identity', selectedPluginSpec?.plugin_type, field.key, opt.value, opt.label)"
							:value="opt.value"
						/>
					</el-select>
					<el-input
						v-else
						v-model="form.config_json[field.key]"
						:type="field.type === 'password' ? 'password' : 'text'"
						:show-password="field.type === 'password'"
						:placeholder="
							editingId && field.type === 'password'
								? t('message.bubu.identity.secretKeepPlaceholder')
								: pluginFieldPlaceholder('identity', selectedPluginSpec?.plugin_type, field.key, field.placeholder || '')
						"
					/>
				</el-form-item>
			</template>

			<el-divider content-position="left">{{ t('message.bubu.identity.dividerSyncPolicy') }}</el-divider>
			<el-form-item :label="t('message.bubu.identity.fieldScheduledSync')">
				<el-switch v-model="form.sync_enabled" />
				<el-input-number
					v-if="form.sync_enabled"
					v-model="form.sync_interval_minutes"
					:min="5"
					:max="10080"
					size="small"
					style="margin-left: 12px; width: 130px"
				/>
				<span v-if="form.sync_enabled" class="field-hint">{{ t('message.bubu.identity.intervalUnit') }}</span>
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldRootDept')">
				<div class="field-block">
					<el-input v-model="form.root_dept_name" :placeholder="t('message.bubu.identity.fieldRootDeptPlaceholder')" />
					<div class="field-help">{{ t('message.bubu.identity.fieldRootDeptHelp') }}</div>
				</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldMatchPriority')">
				<el-select v-model="form.match_priority" multiple style="width: 100%">
					<el-option v-for="opt in matchPriorityOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
				</el-select>
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldAutoProvision')">
				<el-checkbox v-model="form.auto_create_users">{{ t('message.bubu.identity.chkAutoCreateUsers') }}</el-checkbox>
				<el-checkbox v-model="form.auto_update_users">{{ t('message.bubu.identity.chkAutoUpdateUsers') }}</el-checkbox>
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldDefaultRoles')">
				<div class="field-block">
					<el-select
						v-model="form.default_role_ids"
						multiple
						clearable
						style="width: 100%"
						:placeholder="t('message.bubu.identity.fieldDefaultRolesPlaceholder')"
					>
						<el-option v-for="r in roleOptions" :key="r.id" :label="`${r.name} (${r.key})`" :value="r.id" />
					</el-select>
					<div class="field-help">{{ t('message.bubu.identity.fieldDefaultRolesHelp') }}</div>
				</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.identity.fieldDepartedPolicy')">
				<el-radio-group v-model="form.departed_user_policy">
					<el-radio value="keep">{{ t('message.bubu.identity.departedKeep') }}</el-radio>
					<el-radio value="disable">{{ t('message.bubu.identity.departedDisable') }}</el-radio>
				</el-radio-group>
			</el-form-item>

			<el-divider content-position="left">{{ t('message.bubu.identity.dividerAuth') }}</el-divider>
			<el-form-item v-if="selectedPluginSpec?.supports_sso" :label="t('message.bubu.identity.fieldSsoEnabled')">
				<el-switch v-model="form.sso_enabled" />
				<el-checkbox v-if="form.sso_enabled" v-model="form.sso_auto_create_user" style="margin-left: 14px">
					{{ t('message.bubu.identity.chkSsoAutoCreate') }}
				</el-checkbox>
			</el-form-item>
			<el-form-item
				v-if="selectedPluginSpec?.supports_sso && form.sso_enabled"
				:label="t('message.bubu.identity.fieldSsoCallbackGuide')"
			>
				<div class="sso-guide-box">
					<div class="sso-guide-row">
						<span>{{ t('message.bubu.identity.ssoDomainLabel') }}</span>
						<code class="mono">{{ currentHost }}</code>
						<el-button
							link
							type="primary"
							size="small"
							@click="copySsoText(currentHost, t('message.bubu.identity.ssoDomainCopyLabel'))"
						>
							{{ t('message.bubu.domain.actions.copy') }}
						</el-button>
					</div>
					<div class="sso-guide-row">
						<span>{{ t('message.bubu.identity.ssoCallbackUrlLabel') }}</span>
						<code class="mono">{{ computedSsoCallbackUrl }}</code>
						<el-button
							link
							type="primary"
							size="small"
							@click="copySsoText(computedSsoCallbackUrl, t('message.bubu.identity.ssoUrlCopyLabel'))"
						>
							{{ t('message.bubu.domain.actions.copy') }}
						</el-button>
					</div>
					<div class="sso-guide-tip">{{ ssoGuideText }}</div>
				</div>
			</el-form-item>
			<el-form-item v-if="selectedPluginSpec?.supports_login_code" :label="t('message.bubu.identity.fieldLoginCodeEnabled')">
				<div class="field-block">
					<el-switch v-model="form.login_code_enabled" />
					<div class="field-help">{{ t('message.bubu.identity.fieldLoginCodeEnabledHelp') }}</div>
				</div>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="dialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="saving" @click="submitForm">
				{{ t('message.bubu.identity.saveConfigBtn') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.field-hint {
	margin-left: 10px;
	font-size: 12px;
	color: var(--ah-ink-muted, #64748b);
}
.field-block {
	width: 100%;
}
.field-help {
	margin-top: 4px;
	font-size: 12px;
	line-height: 1.45;
	color: var(--ah-ink-muted, #64748b);
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
}
.sso-guide-box {
	width: 100%;
	background: var(--ah-surface-subtle, #f8fafc);
	border: 1px solid var(--ah-border, #e2e8f0);
	border-radius: 6px;
	padding: 8px 12px;
	font-size: 12px;
	line-height: 1.6;
}
.sso-guide-row {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
	code {
		background: var(--ah-tint-indigo-bg, #eef2ff);
		color: var(--ah-tint-info-fg, #1e40af);
		padding: 1px 6px;
		border-radius: 4px;
		word-break: break-all;
	}
}
.sso-guide-tip {
	color: var(--ah-ink-muted, #64748b);
	margin-top: 4px;
}
.provider-config-form {
	:deep(.el-form-item) {
		margin-bottom: 16px;
		align-items: flex-start;
	}
	:deep(.el-form-item__label) {
		height: auto !important;
		min-height: 32px;
		line-height: 1.45 !important;
		padding-top: 6px;
		padding-bottom: 6px;
		display: inline-flex;
		align-items: center;
		justify-content: flex-end;
		text-align: right;
		word-break: break-word;
	}
	:deep(.el-divider--horizontal) {
		margin: 20px 0 18px;
	}
}
</style>
