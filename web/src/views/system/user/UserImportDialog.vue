<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, type UploadInstance } from 'element-plus';
import * as userApi from './api';
import { getBaseURL } from '/@/utils/baseUrl';
import { Session } from '/@/utils/storage';

const emit = defineEmits<{
	(e: 'imported'): void;
}>();

const { t } = useI18n();

const visible = ref(false);
const uploading = ref(false);
const uploadRef = ref<UploadInstance>();
const uploadActionUrl = computed(() => `${getBaseURL()}api/system/user/import_data/`);
const uploadHeaders = computed(() => ({ Authorization: `JWT ${Session.get('token')}` }));

let sessionSeq = 0;
const uploadSessionsByUid = new Map<number, number>();
const fallbackUploadSessions: number[] = [];

function invalidateSession() {
	sessionSeq += 1;
	uploading.value = false;
	uploadRef.value?.clearFiles();
}

function consumeUploadSession(uploadFile?: { uid?: number }): number | null {
	if (typeof uploadFile?.uid === 'number' && uploadSessionsByUid.has(uploadFile.uid)) {
		const captured = uploadSessionsByUid.get(uploadFile.uid)!;
		uploadSessionsByUid.delete(uploadFile.uid);
		return captured;
	}
	if (fallbackUploadSessions.length > 0) {
		return fallbackUploadSessions.shift()!;
	}
	return null;
}

watch(
	visible,
	(val) => {
		if (!val) {
			invalidateSession();
		}
	},
	{ flush: 'sync' }
);

function open() {
	invalidateSession();
	visible.value = true;
}

function close() {
	visible.value = false;
}

function submitImportUpload() {
	uploadRef.value?.submit();
}

function handleBeforeUpload(rawFile?: { uid?: number }) {
	const capturedSession = sessionSeq;
	if (typeof rawFile?.uid === 'number') {
		uploadSessionsByUid.set(rawFile.uid, capturedSession);
	} else {
		fallbackUploadSessions.push(capturedSession);
	}
	uploading.value = true;
	return true;
}

function handleUploadSuccess(response: any, uploadFile?: { uid?: number }) {
	const capturedSession = consumeUploadSession(uploadFile);
	const isCurrentSession = capturedSession !== null && capturedSession === sessionSeq;
	const isSuccess = response?.code === undefined || response.code === 2000;
	if (isSuccess) {
		emit('imported');
	}
	if (!isCurrentSession) {
		return;
	}
	uploading.value = false;
	uploadRef.value?.clearFiles();
	if (!isSuccess) {
		ElMessage.error(response?.msg || t('message.bubu.sysConfigDict.config.uploadFailed'));
		return;
	}
	ElMessage.success(t('message.bubu.systemAdmin.user.importSuccess'));
	visible.value = false;
}

function handleUploadError(_error?: any, uploadFile?: { uid?: number }) {
	const capturedSession = consumeUploadSession(uploadFile);
	if (capturedSession === null || capturedSession !== sessionSeq) {
		return;
	}
	uploading.value = false;
	ElMessage.error(t('message.bubu.sysConfigDict.config.uploadFailed'));
}

defineExpose({ open, close });
</script>

<template>
	<el-dialog
		v-model="visible"
		:title="t('message.bubu.systemAdmin.user.importTitle')"
		width="460px"
		append-to-body
	>
		<div v-loading="uploading">
			<el-upload
				ref="uploadRef"
				:limit="1"
				accept=".xlsx,.xls"
				:headers="uploadHeaders"
				:action="uploadActionUrl"
				:auto-upload="false"
				:before-upload="handleBeforeUpload"
				:on-success="handleUploadSuccess"
				:on-error="handleUploadError"
				drag
			>
				<el-icon :size="36" style="color: var(--el-text-color-secondary); margin-bottom: 8px"><ele-UploadFilled /></el-icon>
				<div class="el-upload__text">{{ t('message.bubu.systemAdmin.user.importDragHint') }}</div>
				<template #tip>
					<div class="el-upload__tip">{{ t('message.bubu.systemAdmin.user.importFormatTip') }}</div>
				</template>
			</el-upload>
			<div class="sys-import-templates">
				<el-button plain size="small" @click="userApi.downloadImportTemplate()">
					{{ t('message.bubu.systemAdmin.user.downloadImportTemplate') }}
				</el-button>
				<el-button plain size="small" @click="userApi.downloadUpdateTemplate()">
					{{ t('message.bubu.systemAdmin.user.downloadUpdateTemplate') }}
				</el-button>
			</div>
		</div>
		<template #footer>
			<el-button @click="close">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button type="primary" :loading="uploading" @click="submitImportUpload">
				{{ t('message.bubu.domain.actions.confirm') }}
			</el-button>
		</template>
	</el-dialog>
</template>

<style scoped lang="scss">
.sys-import-templates {
	display: flex;
	gap: var(--ah-space-2, 8px);
	margin-top: var(--ah-space-3, 12px);
}
</style>
