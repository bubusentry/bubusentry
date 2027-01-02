<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import {
	notificationApi,
	type ChannelPluginManifest,
	type IdentityProviderMeta,
} from '/@/api/bubusentry/oncall';
import { severityLabel } from '/@/utils/bubuDomainI18n';
import { imIdentityProviderLabel, imIdentityProviderPlaceholder, pluginName } from '/@/utils/pluginI18n';

const props = defineProps<{
	plugins: ChannelPluginManifest[];
	identityProviders: IdentityProviderMeta[];
	buildIdentityFormMap: (providers: IdentityProviderMeta[], source: Record<string, any> | null | undefined) => Record<string, string>;
	buildIdentitySubmitMap: (providers: IdentityProviderMeta[], formMap: Record<string, string>) => Record<string, string>;
}>();

const emit = defineEmits<{
	(e: 'profile-updated'): void;
}>();

const { t } = useI18n();

const prefsLoading = ref(false);
const prefsSaving = ref(false);
const profileIdentities = ref<Record<string, string>>({});
const profileIdentitySaving = ref(false);

const prefsForm = reactive({
	quiet_hours_enabled: false,
	quiet_start_time: '23:00',
	quiet_end_time: '08:00',
	timezone_name: 'Asia/Shanghai',
	quiet_bypass_severities: ['P0'] as string[],
	quiet_skip_when_oncall: true,
	severity_channels: {
		P0: [] as string[],
		P1: [] as string[],
		P2: [] as string[],
		P3: [] as string[],
		P4: [] as string[],
	} as Record<string, string[]>,
});

async function fetchMyPrefs() {
	prefsLoading.value = true;
	try {
		const res = await notificationApi.getMyProfile();
		profileIdentities.value = props.buildIdentityFormMap(props.identityProviders, res);
		const p = res.preferences_json;
		if (p) {
			prefsForm.quiet_hours_enabled = Boolean(p.quiet_hours_enabled);
			prefsForm.quiet_start_time = p.quiet_start_time || '23:00';
			prefsForm.quiet_end_time = p.quiet_end_time || '08:00';
			prefsForm.timezone_name = p.timezone_name || 'Asia/Shanghai';
			prefsForm.quiet_bypass_severities = [...(p.quiet_bypass_severities || ['P0'])];
			prefsForm.quiet_skip_when_oncall = p.quiet_skip_when_oncall ?? true;
			for (const sev of ['P0', 'P1', 'P2', 'P3', 'P4']) {
				prefsForm.severity_channels[sev] = [...(p.severity_channels?.[sev] || [])];
			}
		}
	} finally {
		prefsLoading.value = false;
	}
}

async function saveMyPrefs() {
	prefsSaving.value = true;
	try {
		await notificationApi.updateMyProfile({
			preferences_json: {
				quiet_hours_enabled: prefsForm.quiet_hours_enabled,
				quiet_start_time: prefsForm.quiet_start_time,
				quiet_end_time: prefsForm.quiet_end_time,
				timezone_name: prefsForm.timezone_name,
				quiet_bypass_severities: [...prefsForm.quiet_bypass_severities],
				quiet_skip_when_oncall: prefsForm.quiet_skip_when_oncall,
				severity_channels: { ...prefsForm.severity_channels },
			},
		});
		ElMessage.success(t('message.bubu.notifications.prefsSaved'));
	} finally {
		prefsSaving.value = false;
	}
}

async function saveMyProfile() {
	profileIdentitySaving.value = true;
	try {
		const externalIdentities = props.buildIdentitySubmitMap(props.identityProviders, profileIdentities.value);
		await notificationApi.updateMyProfile({
			external_identities: externalIdentities,
		});
		ElMessage.success(t('message.bubu.notifications.identitySaved'));
		await fetchMyPrefs();
		emit('profile-updated');
	} finally {
		profileIdentitySaving.value = false;
	}
}

defineExpose({ fetchMyPrefs });
</script>

<template>
	<el-card shadow="never" v-loading="prefsLoading" style="max-width: 820px">
		<el-form label-width="180px">
			<el-form-item :label="t('message.bubu.notifications.prefsQuietEnableLabel')">
				<el-switch
					v-model="prefsForm.quiet_hours_enabled"
					:active-text="t('message.bubu.notifications.prefsQuietEnableText')"
				/>
			</el-form-item>
			<el-form-item :label="t('message.bubu.notifications.prefsQuietWindowLabel')">
				<div>
					<div style="display: flex; align-items: center; gap: 10px">
						<el-time-select
							v-model="prefsForm.quiet_start_time"
							start="00:00"
							step="00:30"
							end="23:30"
							:disabled="!prefsForm.quiet_hours_enabled"
							style="width: 140px"
						/>
						<span>{{ t('message.bubu.notifications.prefsRangeTo') }}</span>
						<el-time-select
							v-model="prefsForm.quiet_end_time"
							start="00:00"
							step="00:30"
							end="23:30"
							:disabled="!prefsForm.quiet_hours_enabled"
							style="width: 140px"
						/>
					</div>
					<div class="field-help">{{ t('message.bubu.notifications.prefsQuietWindowHelp') }}</div>
				</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.notifications.prefsBypassLabel')">
				<div>
					<el-checkbox-group v-model="prefsForm.quiet_bypass_severities" :disabled="!prefsForm.quiet_hours_enabled">
						<el-checkbox v-for="s in ['P0', 'P1', 'P2', 'P3', 'P4']" :key="s" :value="s">
							{{ severityLabel(s) }}
						</el-checkbox>
					</el-checkbox-group>
					<div class="field-help">{{ t('message.bubu.notifications.prefsBypassHelp') }}</div>
				</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.notifications.prefsSkipOnCallLabel')">
				<el-checkbox v-model="prefsForm.quiet_skip_when_oncall" :disabled="!prefsForm.quiet_hours_enabled">
					{{ t('message.bubu.notifications.prefsSkipOnCallText') }}
				</el-checkbox>
			</el-form-item>
			<el-divider content-position="left">
				{{ t('message.bubu.notifications.prefsSeverityChannelsDivider') }}
			</el-divider>
			<div class="field-help" style="margin: -8px 0 12px 180px">
				{{ t('message.bubu.notifications.prefsSeverityChannelsHelp') }}
			</div>
			<el-form-item
				v-for="sev in ['P0', 'P1', 'P2', 'P3', 'P4']"
				:key="sev"
				:label="t('message.bubu.notifications.prefsSeverityChannelLabel', { severity: sev })"
			>
				<el-select
					v-model="prefsForm.severity_channels[sev]"
					multiple
					clearable
					style="width: 100%"
					:placeholder="t('message.bubu.notifications.prefsSeverityChannelPlaceholder')"
				>
					<el-option v-for="p in plugins" :key="p.channel_type" :label="pluginName('notifications', p.channel_type, p.name)" :value="p.channel_type" />
				</el-select>
			</el-form-item>
			<el-form-item>
				<el-button type="primary" :loading="prefsSaving" @click="saveMyPrefs">
					{{ t('message.bubu.notifications.savePrefsBtn') }}
				</el-button>
				<el-button @click="fetchMyPrefs">{{ t('message.bubu.domain.actions.refresh') }}</el-button>
			</el-form-item>
			<template v-if="identityProviders.length > 0">
				<el-divider content-position="left">
					{{ t('message.bubu.notifications.prefsIdentityDivider') }}
				</el-divider>
				<el-form-item
					v-for="prov in identityProviders"
					:key="prov.provider"
					:label="imIdentityProviderLabel(prov.provider, prov.label)"
				>
					<el-input
						v-model="profileIdentities[prov.provider]"
						clearable
						:placeholder="imIdentityProviderPlaceholder(prov.provider, prov.placeholder || t('message.bubu.notifications.prefsIdentityPlaceholderFallback'))"
					/>
				</el-form-item>
				<el-form-item>
					<el-button type="primary" plain :loading="profileIdentitySaving" @click="saveMyProfile">
						{{ t('message.bubu.notifications.saveIdentityBtn') }}
					</el-button>
				</el-form-item>
			</template>
		</el-form>
	</el-card>
</template>

<style scoped lang="scss">
.field-help {
	font-size: 11.5px;
	color: #71717a;
	line-height: 1.45;
	margin-top: 4px;
}
</style>
