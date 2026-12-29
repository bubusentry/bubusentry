<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { RunbookItem } from '/@/api/bubusentry/aiops';
import MarkdownView from './MarkdownView.vue';

defineProps<{
	runbooks: RunbookItem[];
}>();

const emit = defineEmits<{
	(e: 'manage'): void;
}>();

const { t } = useI18n();
const expandedRunbookId = ref<number | null>(null);
</script>

<template>
	<div v-if="runbooks.length > 0" class="rb-matched-box">
		<div class="rb-head">
			<span>{{ t('message.bubu.aiPanel.matchedRunbooks', { count: runbooks.length }) }}</span>
			<el-button link type="primary" size="small" @click="emit('manage')">
				{{ t('message.bubu.aiPanel.manageRunbooks') }}
			</el-button>
		</div>
		<div v-for="rb in runbooks" :key="rb.id" class="rb-item">
			<div class="rb-item-top" @click="expandedRunbookId = expandedRunbookId === rb.id ? null : rb.id">
				<div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
					<el-tag v-if="rb.category" size="small" effect="plain">{{ rb.category }}</el-tag>
					<b>{{ rb.title }}</b>
					<span v-if="rb.description" class="muted small-txt">{{ rb.description }}</span>
				</div>
				<div style="display: flex; align-items: center; gap: 8px">
					<a v-if="rb.external_url" :href="rb.external_url" target="_blank" rel="noreferrer" class="ext-link" @click.stop>
						{{ t('message.bubu.aiPanel.extLink') }}
					</a>
					<span class="toggle-txt">
						{{ expandedRunbookId === rb.id ? t('message.bubu.aiPanel.collapse') : t('message.bubu.aiPanel.expandSop') }}
					</span>
				</div>
			</div>
			<div v-if="expandedRunbookId === rb.id" class="rb-md">
				<MarkdownView :content="rb.content_markdown" compact />
			</div>
		</div>
	</div>
</template>

<style scoped>
.rb-matched-box {
	background: var(--ah-tint-info-bg, #f0f9ff);
	border: 1px solid var(--ah-tint-info-border, #bae6fd);
	border-radius: 8px;
	padding: 10px 12px;
	display: flex;
	flex-direction: column;
	gap: 8px;
}
.rb-head {
	display: flex;
	justify-content: space-between;
	align-items: center;
	font-size: 12.5px;
	font-weight: 700;
	color: var(--ah-tint-info-fg, #0369a1);
}
.rb-item {
	background: var(--ah-surface, #ffffff);
	border: 1px solid #e0f2fe;
	border-radius: 6px;
	padding: 8px 10px;
}
.rb-item-top {
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 8px;
	cursor: pointer;
	font-size: 13px;
}
.toggle-txt {
	font-size: 12px;
	color: #2563eb;
}
.rb-md {
	margin: 8px 0 0;
	padding-top: 8px;
	border-top: 1px dashed var(--ah-border, #e2e8f0);
	font-family: inherit;
	font-size: 12.5px;
	line-height: 1.6;
	white-space: pre-wrap;
	word-break: break-word;
	color: var(--ah-ink, #1e293b);
}
.ext-link {
	font-size: 12px;
	color: #2563eb;
	text-decoration: none;
}
.muted {
	color: var(--ah-ink-muted, #64748b);
}
.small-txt {
	font-size: 12px;
}
</style>
