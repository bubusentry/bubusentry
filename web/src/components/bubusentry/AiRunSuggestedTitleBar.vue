<script setup lang="ts">
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage } from 'element-plus';
import { aiopsApi, type AiDiagnosisRunItem, type AiTargetType } from '/@/api/bubusentry/aiops';

const props = defineProps<{
	run: AiDiagnosisRunItem;
	targetType: AiTargetType;
	canHandle: boolean;
}>();

const emit = defineEmits<{
	(e: 'updated', run: AiDiagnosisRunItem): void;
	(e: 'title-applied', payload: { incident_id: number; incident_title: string }): void;
}>();

const { t } = useI18n();

const applyingTitle = ref(false);
const tweakingTitle = ref(false);
const customTitleInput = ref('');

watch(
	() => props.run.id,
	() => {
		tweakingTitle.value = false;
	}
);

function openTweakTitle() {
	customTitleInput.value = props.run.suggested_title || '';
	tweakingTitle.value = true;
}

async function handleApplyTitle(overrideTitle?: string) {
	const targetTitle = (overrideTitle !== undefined ? overrideTitle : props.run.suggested_title || '').trim();
	if (!targetTitle) {
		ElMessage.warning(t('message.bubu.aiPanel.applyTitleEmptyWarning'));
		return;
	}
	applyingTitle.value = true;
	try {
		const res = await aiopsApi.applyRunTitle(props.run.id, targetTitle);
		tweakingTitle.value = false;
		ElMessage.success(
			t('message.bubu.aiPanel.applyTitleSuccess', { no: res.incident_no, title: res.incident_title })
		);
		emit('updated', res.run);
		emit('title-applied', { incident_id: res.incident_id, incident_title: res.incident_title });
	} catch (err: any) {
		ElMessage.warning(err?.response?.data?.detail || t('message.bubu.aiPanel.applyTitleFailed'));
	} finally {
		applyingTitle.value = false;
	}
}
</script>

<template>
	<div v-if="run.status === 'succeeded' && run.suggested_title" class="suggested-title-bar">
		<template v-if="!tweakingTitle">
			<div class="st-main">
				<span class="st-label">{{ t('message.bubu.aiPanel.suggestedTitleLabel') }}</span>
				<span class="st-text">{{ run.suggested_title }}</span>
			</div>
			<div v-if="canHandle && (run.incident || targetType === 'incident')" class="st-ops">
				<el-button
					size="small"
					type="primary"
					plain
					:loading="applyingTitle"
					@click="handleApplyTitle()"
				>
					{{ t('message.bubu.aiPanel.applyTitleBtn') }}
				</el-button>
				<el-button size="small" link type="primary" @click="openTweakTitle">
					{{ t('message.bubu.aiPanel.tweakTitleBtn') }}
				</el-button>
			</div>
		</template>
		<template v-else>
			<div class="st-tweak-row">
				<el-input
					v-model="customTitleInput"
					size="small"
					maxlength="255"
					:placeholder="t('message.bubu.aiPanel.tweakTitlePlaceholder')"
					style="flex: 1"
					@keyup.enter="handleApplyTitle(customTitleInput)"
				/>
				<el-button
					size="small"
					type="primary"
					:loading="applyingTitle"
					@click="handleApplyTitle(customTitleInput)"
				>
					{{ t('message.bubu.aiPanel.confirmApplyBtn') }}
				</el-button>
				<el-button size="small" @click="tweakingTitle = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
			</div>
		</template>
	</div>
</template>

<style scoped>
.suggested-title-bar {
	margin-top: 10px;
	padding: 8px 11px;
	border-radius: 8px;
	background: var(--ah-tint-purple-bg, #f5f3ff);
	border: 1px solid var(--ah-tint-purple-border, #ddd6fe);
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	flex-wrap: wrap;
}
.st-main {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
	min-width: 0;
	flex: 1;
}
.st-label {
	font-size: 11.5px;
	font-weight: 700;
	color: var(--ah-tint-purple-fg, #6d28d9);
	background: var(--ah-tint-purple-pill, #ede9fe);
	padding: 2px 7px;
	border-radius: 5px;
	flex-shrink: 0;
}
.st-text {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #1e1b4b);
	word-break: break-word;
}
.st-ops,
.st-tweak-row {
	display: flex;
	align-items: center;
	gap: 6px;
	flex-wrap: wrap;
}
.st-tweak-row {
	width: 100%;
}
</style>
