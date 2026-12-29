<script setup lang="ts">
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { aiopsApi, type AiDiagnosisRunItem } from '/@/api/bubusentry/aiops';
import MarkdownEditor from './MarkdownEditor.vue';

const props = defineProps<{
	run: AiDiagnosisRunItem;
}>();

const emit = defineEmits<{
	(e: 'cancel'): void;
	(e: 'saved', run: AiDiagnosisRunItem): void;
}>();

const { t } = useI18n();

const savingEdit = ref(false);
const editSuggestedTitle = ref(props.run.suggested_title || '');
const editOutputMarkdown = ref(props.run.output_markdown || '');

watch(
	() => props.run,
	(next) => {
		editSuggestedTitle.value = next.suggested_title || '';
		editOutputMarkdown.value = next.output_markdown || '';
	},
	{ immediate: true }
);

async function saveEditRun() {
	if (!editOutputMarkdown.value.trim()) {
		ElMessage.warning(t('message.bubu.aiPanel.editEmptyWarning'));
		return;
	}
	savingEdit.value = true;
	try {
		const updated = await aiopsApi.updateRun(props.run.id, {
			suggested_title: editSuggestedTitle.value.trim(),
			output_markdown: editOutputMarkdown.value.trim(),
		});
		ElMessage.success(t('message.bubu.aiPanel.editSaveSuccess'));
		emit('saved', updated);
	} finally {
		savingEdit.value = false;
	}
}
</script>

<template>
	<div class="run-editor-box">
		<div class="editor-head">
			<span class="editor-title">{{ t('message.bubu.aiPanel.editorTitle') }}</span>
		</div>
		<el-input
			v-model="editSuggestedTitle"
			size="small"
			maxlength="255"
			:placeholder="t('message.bubu.aiPanel.editSuggestedTitlePlaceholder')"
			style="margin-bottom: 8px"
		>
			<template #prepend>{{ t('message.bubu.aiPanel.suggestedTitlePrepend') }}</template>
		</el-input>
		<MarkdownEditor
			v-model="editOutputMarkdown"
			mode="full"
			:rows="10"
			:placeholder="t('message.bubu.aiPanel.editMarkdownPlaceholder')"
		/>
		<div class="editor-foot">
			<el-button size="small" @click="emit('cancel')">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			<el-button size="small" type="primary" :loading="savingEdit" @click="saveEditRun">
				{{ t('message.bubu.aiPanel.saveRevision') }}
			</el-button>
		</div>
	</div>
</template>

<style scoped>
.run-editor-box {
	margin-top: 10px;
	padding: 10px 12px;
	border: 1px solid var(--ah-border-strong, #cbd5e1);
	border-radius: 8px;
	background: var(--ah-surface-subtle, #f8fafc);
}
.editor-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	margin-bottom: 8px;
}
.editor-title {
	font-size: 12.5px;
	font-weight: 600;
	color: var(--ah-ink, #334155);
}
.editor-foot {
	margin-top: 8px;
	display: flex;
	justify-content: flex-end;
	gap: 8px;
}
</style>
