<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { integrationApi, type IntegrationItem } from '/@/api/bubusentry/integration';

export interface SecretBannerState {
	id: number;
	name: string;
	webhookUrl: string;
	secret: string;
}

const props = defineProps<{
	banner: SecretBannerState | null;
	generateRandomToken: () => string;
	copyText: (text: string, label: string) => Promise<void>;
}>();

const emit = defineEmits<{
	(e: 'update:banner', val: SecretBannerState | null): void;
	(e: 'saved'): void;
}>();

const { t } = useI18n();

const bannerEditingField = ref<'webhookUrl' | 'secret' | null>(null);
const bannerDraftValue = ref('');
const bannerSaving = ref(false);

function startBannerEdit(field: 'webhookUrl' | 'secret') {
	if (!props.banner) return;
	bannerEditingField.value = field;
	bannerDraftValue.value = field === 'webhookUrl' ? props.banner.webhookUrl : props.banner.secret;
}

function cancelBannerEdit() {
	bannerEditingField.value = null;
	bannerDraftValue.value = '';
}

async function saveBannerEdit() {
	if (!props.banner || !bannerEditingField.value) return;
	const value = bannerDraftValue.value.trim();
	if (bannerEditingField.value === 'secret' && !value) {
		ElMessage.warning(t('message.bubu.integrations.msgSecretEmpty'));
		return;
	}
	bannerSaving.value = true;
	try {
		const payload: Partial<IntegrationItem> =
			bannerEditingField.value === 'webhookUrl' ? { webhook_url: value } : { secret: value };
		const updated = await integrationApi.update(props.banner.id, payload);
		emit('update:banner', {
			...props.banner,
			webhookUrl: updated.webhook_url,
			secret: updated.plain_secret || props.banner.secret,
		});
		bannerEditingField.value = null;
		ElMessage.success(t('message.bubu.integrations.msgBannerSaved'));
		emit('saved');
	} finally {
		bannerSaving.value = false;
	}
}

function resetEditing() {
	bannerEditingField.value = null;
	bannerDraftValue.value = '';
}

defineExpose({ resetEditing });
</script>

<template>
	<div v-if="banner" class="secret-banner">
		<div class="secret-banner-head">
			<strong>{{ t('message.bubu.integrations.secretBannerTitle', { name: banner.name }) }}</strong>
			<el-button link size="small" @click="emit('update:banner', null)">{{ t('message.bubu.domain.actions.close') }}</el-button>
		</div>
		<div class="secret-row">
			<span class="secret-label">{{ t('message.bubu.integrations.webhookUrlLabel') }}:</span>
			<template v-if="bannerEditingField === 'webhookUrl'">
				<el-input
					v-model="bannerDraftValue"
					size="small"
					style="max-width: 520px"
					:placeholder="t('message.bubu.integrations.webhookUrlResetPlaceholder')"
					@keyup.enter="saveBannerEdit"
					@keyup.esc="cancelBannerEdit"
				/>
				<el-button type="primary" size="small" :loading="bannerSaving" @click="saveBannerEdit">
					{{ t('message.bubu.domain.actions.save') }}
				</el-button>
				<el-button size="small" @click="cancelBannerEdit">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			</template>
			<template v-else>
				<code
					class="editable-code"
					:title="t('message.bubu.integrations.dblclickEditWebhookTitle')"
					@dblclick="startBannerEdit('webhookUrl')"
				>
					{{ banner.webhookUrl }}
				</code>
				<el-button
					link
					type="primary"
					size="small"
					@click="copyText(banner.webhookUrl, t('message.bubu.integrations.webhookUrlLabel'))"
				>
					{{ t('message.bubu.domain.actions.copy') }}
				</el-button>
				<el-button link type="warning" size="small" @click="startBannerEdit('webhookUrl')">
					{{ t('message.bubu.integrations.modifyBtn') }}
				</el-button>
			</template>
		</div>
		<div class="secret-row">
			<span class="secret-label">{{ t('message.bubu.integrations.secretTokenLabel') }}:</span>
			<template v-if="bannerEditingField === 'secret'">
				<el-input
					v-model="bannerDraftValue"
					size="small"
					style="max-width: 420px"
					:placeholder="t('message.bubu.integrations.secretCustomPlaceholder')"
					@keyup.enter="saveBannerEdit"
					@keyup.esc="cancelBannerEdit"
				/>
				<el-button size="small" @click="bannerDraftValue = generateRandomToken()">
					{{ t('message.bubu.integrations.generateRandomBtn') }}
				</el-button>
				<el-button type="primary" size="small" :loading="bannerSaving" @click="saveBannerEdit">
					{{ t('message.bubu.domain.actions.save') }}
				</el-button>
				<el-button size="small" @click="cancelBannerEdit">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			</template>
			<template v-else>
				<code
					class="editable-code"
					:title="t('message.bubu.integrations.dblclickEditSecretTitle')"
					@dblclick="startBannerEdit('secret')"
				>
					{{ banner.secret }}
				</code>
				<el-button
					link
					type="primary"
					size="small"
					@click="copyText(banner.secret, t('message.bubu.integrations.secretLabelShort'))"
				>
					{{ t('message.bubu.domain.actions.copy') }}
				</el-button>
				<el-button link type="warning" size="small" @click="startBannerEdit('secret')">
					{{ t('message.bubu.integrations.modifyBtn') }}
				</el-button>
			</template>
		</div>
	</div>
</template>

<style scoped lang="scss">
.secret-banner {
	background: var(--ah-tint-info-bg, #eff6ff);
	border: 1px solid var(--ah-tint-info-border, #bfdbfe);
	border-radius: 6px;
	padding: 12px 16px;
	margin-bottom: 16px;
	font-size: 13px;
}
.secret-banner-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	margin-bottom: 8px;
	color: var(--ah-tint-info-fg, #1e3a8a);
}
.secret-row {
	display: flex;
	align-items: center;
	gap: 8px;
	margin-top: 6px;
	flex-wrap: wrap;
}
.secret-label {
	min-width: 100px;
	color: var(--ah-tint-info-fg, #1e3a8a);
	font-weight: 500;
}
.editable-code {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	background: var(--ah-surface, #ffffff);
	padding: 3px 8px;
	border-radius: 4px;
	border: 1px dashed var(--ah-tint-info-border, #93c5fd);
	font-size: 12px;
	cursor: pointer;
	transition: border-color 0.15s, background-color 0.15s;
	&:hover {
		border-color: #2563eb;
		background: var(--ah-tint-info-bg, #f0f7ff);
	}
}
</style>
