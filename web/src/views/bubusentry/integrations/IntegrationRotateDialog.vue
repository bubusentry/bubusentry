<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { integrationApi, type IntegrationItem } from '/@/api/bubusentry/integration';
import type { SecretBannerState } from './IntegrationSecretBanner.vue';

const props = defineProps<{
	generateRandomToken: () => string;
	copyText: (text: string, label: string) => Promise<void>;
}>();

const emit = defineEmits<{
	(e: 'rotated', banner: SecretBannerState): void;
}>();

const { t } = useI18n();

const rotateDialogVisible = ref(false);
const rotateTarget = ref<IntegrationItem | null>(null);
const rotateSubmitting = ref(false);
const rotateForm = reactive({
	webhook_url: '',
	secret: '',
});

async function open(item: IntegrationItem) {
	rotateTarget.value = item;
	rotateForm.webhook_url = item.webhook_url;
	rotateForm.secret = '';
	rotateDialogVisible.value = true;
	try {
		const cred = await integrationApi.revealSecret(item.id);
		if (rotateTarget.value?.id === item.id) {
			rotateForm.webhook_url = cred.webhook_url;
			rotateForm.secret = cred.plain_secret || '';
		}
	} catch {
		rotateForm.secret = props.generateRandomToken();
	}
}

async function submitRotateCredentials() {
	if (!rotateTarget.value) return;
	rotateSubmitting.value = true;
	try {
		const res = await integrationApi.rotateSecret(rotateTarget.value.id, {
			webhook_url: rotateForm.webhook_url.trim(),
			secret: rotateForm.secret.trim() || undefined,
		});
		rotateDialogVisible.value = false;
		ElMessage.success(t('message.bubu.integrations.msgCredentialsUpdated'));
		emit('rotated', {
			id: rotateTarget.value.id,
			name: rotateTarget.value.name,
			webhookUrl: res.webhook_url,
			secret: res.plain_secret,
		});
	} finally {
		rotateSubmitting.value = false;
	}
}

defineExpose({ open });
</script>

<template>
	<el-dialog
		v-model="rotateDialogVisible"
		:title="t('message.bubu.integrations.rotateDialogTitle', { name: rotateTarget?.name || '' })"
		width="580px"
	>
		<el-form label-position="top">
			<el-form-item :label="t('message.bubu.integrations.webhookUrlLabel')">
				<div class="inline-field">
					<el-input
						v-model="rotateForm.webhook_url"
						:placeholder="t('message.bubu.integrations.webhookUrlResetPlaceholder')"
						clearable
					/>
					<el-button @click="copyText(rotateForm.webhook_url, t('message.bubu.integrations.webhookUrlLabel'))">
						{{ t('message.bubu.domain.actions.copy') }}
					</el-button>
				</div>
				<div class="field-help">{{ t('message.bubu.integrations.rotateWebhookHelp') }}</div>
			</el-form-item>
			<el-form-item :label="t('message.bubu.integrations.secretTokenLabel')">
				<div class="inline-field">
					<el-input
						v-model="rotateForm.secret"
						:placeholder="t('message.bubu.integrations.rotateSecretPlaceholder')"
					/>
					<el-button type="warning" plain @click="rotateForm.secret = generateRandomToken()">
						{{ t('message.bubu.integrations.rotateRandomBtn') }}
					</el-button>
					<el-button
						v-if="rotateForm.secret"
						@click="copyText(rotateForm.secret, t('message.bubu.integrations.secretLabelShort'))"
					>
						{{ t('message.bubu.domain.actions.copy') }}
					</el-button>
				</div>
				<div class="field-help">{{ t('message.bubu.integrations.rotateSecretHelp') }}</div>
			</el-form-item>
		</el-form>
		<template #footer>
			<el-button @click="rotateDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="rotateSubmitting" @click="submitRotateCredentials">
				{{ t('message.bubu.integrations.saveAndApplyBtn') }}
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
.field-help {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
	margin-top: 4px;
	line-height: 1.4;
}
</style>
