<script setup lang="ts">
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import { getBaseURL } from '/@/utils/baseUrl';

const { t } = useI18n();
const router = useRouter();

const visible = ref(false);

const ciCurlSnippet = computed(() => {
	const fallbackOrigin = typeof window !== 'undefined' ? window.location.origin : '';
	const base = (getBaseURL() || fallbackOrigin).replace(/\/$/, '');
	return `curl -X POST "${base}/api/v1/changes/" \\
  -H "Content-Type: application/json" \\
  -H "X-BubuSentry-Api-Key: ${t('message.bubu.changes.curlApiKeyPlaceholder')}" \\
  -d '{
    "external_id": "deploy-order-service-20261203-01",
    "upsert": true,
    "title": "${t('message.bubu.changes.curlSampleTitle')}",
    "change_type": "deploy",
    "status": "succeeded",
    "source": "gitlab-ci",
    "service": "order-service",
    "env": "prod",
    "version": "v2.14.0",
    "commit_sha": "a9f31c2",
    "operator": "ops-bot",
    "external_url": "https://gitlab.example.com/trade/order-service/-/pipelines/9821",
    "labels_json": {"cluster": "cn-hangzhou-prod", "namespace": "trade"}
  }'`;
});

async function copyText(text: string) {
	try {
		await navigator.clipboard.writeText(text);
		ElMessage.success(t('message.bubu.domain.actions.copied'));
	} catch {
		ElMessage.warning(t('message.bubu.domain.actions.copyFailed'));
	}
}

function open() {
	visible.value = true;
}

function close() {
	visible.value = false;
}

defineExpose({ open, close });
</script>

<template>
	<el-dialog v-model="visible" :title="t('message.bubu.changes.curlDialogTitle')" width="660px">
		<p class="curl-desc">
			{{ t('message.bubu.changes.curlDescPrefix') }}<code>changes:write</code>{{ t('message.bubu.changes.curlDescMid') }}<code>upsert: true</code>{{ t('message.bubu.changes.curlDescSuffix') }}
		</p>
		<pre class="code-block"><code>{{ ciCurlSnippet }}</code></pre>
		<template #footer>
			<el-button @click="router.push({ path: '/bubusentry/openplatform', query: { tab: 'apikeys' } })">
				{{ t('message.bubu.changes.manageApiKeysBtn') }}
			</el-button>
			<el-button type="primary" @click="copyText(ciCurlSnippet)">{{ t('message.bubu.changes.copyCommandBtn') }}</el-button>
		</template>
	</el-dialog>
</template>

<style scoped>
.curl-desc {
	margin: 0 0 10px;
	font-size: 13px;
	color: var(--ah-ink, #334155);
	line-height: 1.6;
}
.curl-desc code {
	background: var(--ah-surface-subtle, #f1f5f9);
	color: var(--ah-tint-danger-fg, #be123c);
	padding: 1px 5px;
	border-radius: 4px;
	font-size: 12px;
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.code-block {
	background: #0f172a;
	color: #e2e8f0;
	padding: 14px;
	border-radius: 8px;
	font-size: 12px;
	line-height: 1.55;
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	overflow-x: auto;
	margin: 0;
}
.code-block code {
	background: transparent !important;
	color: #e2e8f0 !important;
	border: none !important;
	padding: 0 !important;
	font-family: inherit;
	font-size: inherit;
}
</style>
