<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { heartbeatApi, type HeartbeatMonitorItem } from '/@/api/bubusentry/alert';

const props = defineProps<{
	getWorkspaceId: () => number | null;
	getWorkspaceScopeGen: () => number;
	canConfigure: boolean;
}>();

const emit = defineEmits<{
	(e: 'rotated'): void;
}>();

const { t } = useI18n();

const visible = ref(false);
const snippetTarget = ref<HeartbeatMonitorItem | null>(null);
const revealedToken = ref('');
const revealing = ref(false);
const rotating = ref(false);

let sessionSeq = 0;
let tokenOpSeq = 0;

function isSessionValid(reqWsId: number | null, reqScopeGen: number, mySession: number): boolean {
	return (
		reqWsId !== null &&
		reqWsId === props.getWorkspaceId() &&
		reqScopeGen === props.getWorkspaceScopeGen() &&
		mySession === sessionSeq
	);
}

function invalidateSession() {
	sessionSeq += 1;
	tokenOpSeq += 1;
	revealing.value = false;
	rotating.value = false;
}

watch(
	visible,
	(val) => {
		if (!val) {
			invalidateSession();
			revealedToken.value = '';
		}
	},
	{ flush: 'sync' }
);

function resetWorkspaceState() {
	visible.value = false;
	invalidateSession();
	snippetTarget.value = null;
	revealedToken.value = '';
}

function open(row: HeartbeatMonitorItem, initialToken = '') {
	const curWsId = props.getWorkspaceId();
	if (!curWsId) return;
	const rowWsId = (row as any)?.workspace;
	if (typeof rowWsId === 'number' && rowWsId !== curWsId) return;
	invalidateSession();
	snippetTarget.value = { ...row };
	revealedToken.value = initialToken;
	visible.value = true;
}

function close() {
	visible.value = false;
}

function resolveFullPingUrl(item: HeartbeatMonitorItem): string {
	if (!item.ping_url) return '';
	if (item.ping_url.startsWith('http://') || item.ping_url.startsWith('https://')) {
		return item.ping_url;
	}
	const origin = typeof window !== 'undefined' ? window.location.origin : '';
	return `${origin}${item.ping_url}`;
}

const curlCommand = computed(() => {
	if (!snippetTarget.value) return '';
	const url = resolveFullPingUrl(snippetTarget.value);
	if (!snippetTarget.value.require_token) {
		return `curl -fsS -m 5 "${url}"`;
	}
	const tok = revealedToken.value || t('message.bubu.heartbeats.tokenPlaceholderInCmd');
	return `curl -fsS -m 5 -H "X-BubuSentry-Token: ${tok}" "${url}"`;
});

async function handleRevealToken() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !snippetTarget.value || !props.canConfigure || rotating.value) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = sessionSeq;
	const myTokenOp = ++tokenOpSeq;
	const targetId = snippetTarget.value.id;
	revealing.value = true;
	try {
		const res = await heartbeatApi.revealToken(targetId);
		if (
			!isSessionValid(reqWsId, reqScopeGen, mySession) ||
			myTokenOp !== tokenOpSeq ||
			snippetTarget.value?.id !== targetId
		) {
			return;
		}
		revealedToken.value = res.token;
	} finally {
		if (isSessionValid(reqWsId, reqScopeGen, mySession) && myTokenOp === tokenOpSeq) {
			revealing.value = false;
		}
	}
}

async function handleRotateToken() {
	const reqWsId = props.getWorkspaceId();
	if (!reqWsId || !snippetTarget.value || !props.canConfigure || rotating.value) return;
	const reqScopeGen = props.getWorkspaceScopeGen();
	const mySession = sessionSeq;
	const targetId = snippetTarget.value.id;
	const targetName = snippetTarget.value.name;
	await ElMessageBox.confirm(
		t('message.bubu.heartbeats.confirmRotateMsg', { name: targetName }),
		t('message.bubu.heartbeats.confirmRotateTitle'),
		{ type: 'warning' }
	);
	if (!isSessionValid(reqWsId, reqScopeGen, mySession) || snippetTarget.value?.id !== targetId) return;
	const myTokenOp = ++tokenOpSeq;
	revealing.value = false;
	rotating.value = true;
	try {
		const res = await heartbeatApi.rotateToken(targetId);
		if (
			isSessionValid(reqWsId, reqScopeGen, mySession) &&
			myTokenOp === tokenOpSeq &&
			snippetTarget.value?.id === targetId
		) {
			revealedToken.value = res.token;
			snippetTarget.value.token_preview = res.token_preview;
			ElMessage.success(t('message.bubu.heartbeats.msgTokenRotated'));
		}
		if (reqWsId === props.getWorkspaceId() && reqScopeGen === props.getWorkspaceScopeGen()) {
			emit('rotated');
		}
	} finally {
		if (myTokenOp === tokenOpSeq) {
			rotating.value = false;
		}
	}
}

async function copyText(text: string, label: string) {
	try {
		await navigator.clipboard.writeText(text);
		ElMessage.success(t('message.bubu.heartbeats.msgCopied', { label }));
	} catch {
		ElMessage.warning(t('message.bubu.heartbeats.msgCopyManual'));
	}
}

defineExpose({ open, close, resetWorkspaceState });
</script>

<template>
	<el-dialog v-model="visible" :title="t('message.bubu.heartbeats.snippetTitle')" width="660px">
		<div v-if="snippetTarget" class="snippet-wrap">
			<el-descriptions :column="1" border size="small">
				<el-descriptions-item :label="t('message.bubu.heartbeats.pingUrlLabel')">
					<div class="copy-row">
						<code class="mono">{{ resolveFullPingUrl(snippetTarget) }}</code>
						<el-button
							link
							type="primary"
							@click="copyText(resolveFullPingUrl(snippetTarget), t('message.bubu.heartbeats.pingUrlCopyLabel'))"
						>
							{{ t('message.bubu.domain.actions.copy') }}
						</el-button>
					</div>
				</el-descriptions-item>
				<el-descriptions-item v-if="snippetTarget.require_token" :label="t('message.bubu.heartbeats.authTokenLabel')">
					<div class="copy-row">
						<code class="mono">{{ revealedToken || snippetTarget.token_preview || '****' }}</code>
						<div style="display: flex; gap: 8px">
							<el-button
								v-if="canConfigure && !revealedToken"
								link
								type="primary"
								:loading="revealing"
								:disabled="rotating"
								@click="handleRevealToken"
							>
								{{ t('message.bubu.heartbeats.revealTokenBtn') }}
							</el-button>
							<el-button v-if="revealedToken" link type="primary" @click="copyText(revealedToken, 'Token')">
								{{ t('message.bubu.domain.actions.copy') }}
							</el-button>
							<el-button v-if="canConfigure" link type="warning" :loading="rotating" @click="handleRotateToken">
								{{ t('message.bubu.heartbeats.rotateTokenBtn') }}
							</el-button>
						</div>
					</div>
				</el-descriptions-item>
			</el-descriptions>

			<div style="margin-top: 14px">
				<div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px">
					<span style="font-weight: 600; font-size: 13px">{{ t('message.bubu.heartbeats.shellExampleTitle') }}</span>
					<el-button size="small" @click="copyText(curlCommand, t('message.bubu.heartbeats.curlCopyLabel'))">
						{{ t('message.bubu.heartbeats.copyCmdBtn') }}
					</el-button>
				</div>
				<pre class="code-box">{{ curlCommand }}</pre>
			</div>
		</div>
		<template #footer>
			<el-button type="primary" @click="close">{{ t('message.bubu.domain.actions.close') }}</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
}
.copy-row {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 10px;
	word-break: break-all;
}
.code-box {
	background: #0f172a;
	color: #e2e8f0;
	padding: 12px 14px;
	border-radius: 6px;
	font-size: 12px;
	overflow-x: auto;
	margin: 0;
}
</style>
