<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { AiDiagnosisRunItem, AiFeedback } from '/@/api/bubusentry/aiops';
import { formatDateTime } from '/@/utils/bubusentryFormat';

defineProps<{
	run: AiDiagnosisRunItem;
}>();

const emit = defineEmits<{
	(e: 'feedback', fb: AiFeedback): void;
	(e: 'view-adopted'): void;
}>();

const { t } = useI18n();
const formatTime = (val?: string | null) => formatDateTime(val);
</script>

<template>
	<div v-if="run.status === 'succeeded'" class="fb-bar">
		<span class="muted small-txt">{{ t('message.bubu.aiPanel.feedbackLabel') }}</span>
		<el-button
			size="small"
			:type="run.feedback === 'up' ? 'success' : 'default'"
			:plain="run.feedback !== 'up'"
			@click="emit('feedback', 'up')"
		>
			{{ t('message.bubu.aiPanel.feedbackUpBtn') }}
		</el-button>
		<el-button
			size="small"
			:type="run.feedback === 'down' ? 'danger' : 'default'"
			:plain="run.feedback !== 'down'"
			@click="emit('feedback', 'down')"
		>
			{{ t('message.bubu.aiPanel.feedbackDownBtn') }}
		</el-button>
		<div v-if="run.adopted_at" style="margin-left: auto; display: flex; align-items: center; gap: 6px">
			<el-tag size="small" type="success" effect="light">
				{{ t('message.bubu.aiPanel.adoptedAtBadge', { time: formatTime(run.adopted_at) }) }}
			</el-tag>
			<el-button link type="primary" size="small" @click="emit('view-adopted')">
				{{ t('message.bubu.aiPanel.viewAdoptedLibrary') }}
			</el-button>
		</div>
	</div>
</template>

<style scoped>
.fb-bar {
	margin-top: 10px;
	padding-top: 8px;
	border-top: 1px dashed var(--ah-border, #e2e8f0);
	display: flex;
	align-items: center;
	gap: 8px;
}
.muted {
	color: var(--ah-ink-muted, #64748b);
}
.small-txt {
	font-size: 12px;
}
</style>
