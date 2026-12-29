<script setup lang="ts">
import { reactive, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { ElMessage, ElMessageBox } from 'element-plus';
import { notificationApi, type NotificationTemplateItem } from '/@/api/bubusentry/oncall';
import type { IncidentItem } from '/@/api/bubusentry/incident';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import MarkdownView from '/@/components/bubusentry/MarkdownView.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';

const props = defineProps<{
	recentIncidents: IncidentItem[];
	canConfigure: boolean;
	templateEventOptions: { value: string; label: string }[];
	templateEventLabel: Record<string, string>;
}>();

const emit = defineEmits<{
	(e: 'templates-updated', list: NotificationTemplateItem[], total: number): void;
}>();

const { t } = useI18n();

const templates = ref<NotificationTemplateItem[]>([]);
const templatesTotal = ref(0);
const templatesPage = ref(1);
const templatesPageSize = ref(20);
const templatesSearch = ref('');

const tplDialogVisible = ref(false);
const editingTplId = ref<number | null>(null);
const tplPreviewLoading = ref(false);
const tplPreviewIncidentId = ref<number | null>(null);
const tplPreviewRendered = ref('');
const tplPreviewError = ref('');
const tplPreviewMode = ref<'rendered' | 'raw'>('rendered');
let tplPreviewTimer: ReturnType<typeof setTimeout> | null = null;

const tplForm = reactive({
	name: '',
	description: '',
	event_type: 'all' as NotificationTemplateItem['event_type'],
	channel_type: 'all',
	content: '',
	is_active: true,
});

const templateVarSnippets = [
	'{{ incident.incident_no }}',
	'{{ incident.severity }}',
	'{{ incident.title }}',
	'{{ incident.host }}',
	'{{ assignee_name }}',
	'{{ actor_name }}',
	'{{ incident.mtta_seconds }}',
	'{{ incident.mttr_seconds }}',
	'{{ detail_url }}',
];

function scheduleTemplatePreview() {
	if (tplPreviewTimer) clearTimeout(tplPreviewTimer);
	tplPreviewTimer = setTimeout(() => {
		runTemplatePreview();
	}, 350);
}

function buildStarterTemplate(): string {
	return [
		'**[BubuSentry {{ incident.severity }}] {{ incident.title }}**',
		`- **${t('message.bubu.notifications.tplStarterIncidentNo')}**: {{ incident.incident_no }}`,
		`- **${t('message.bubu.notifications.tplStarterStatus')}**: {{ incident.status }} (L{{ incident.current_escalation_level }})`,
		`- **${t('message.bubu.notifications.tplStarterAssignee')}**: {{ assignee_name }}`,
		`- **${t('message.bubu.notifications.tplStarterAlertCount')}**: {{ incident.alert_count }}`,
		`{% if incident.host %}- **${t('message.bubu.notifications.tplStarterHost')}**: \`{{ incident.host }}\``,
		`{% endif %}- **${t('message.bubu.notifications.tplStarterDetailUrl')}**: {{ detail_url }}`,
	].join('\n');
}

function insertStarterTemplate() {
	tplForm.content = buildStarterTemplate();
	runTemplatePreview();
}

async function fetchTemplates(resetPage = false) {
	if (resetPage) templatesPage.value = 1;
	try {
		const params: Record<string, any> = { page: templatesPage.value, page_size: templatesPageSize.value };
		if (templatesSearch.value.trim()) params.search = templatesSearch.value.trim();
		const res = await notificationApi.listTemplates(params);
		templates.value = res.results || [];
		templatesTotal.value = res.count || 0;
	} catch {
		templates.value = [];
		templatesTotal.value = 0;
	}
	emit('templates-updated', templates.value, templatesTotal.value);
}

function openCreateTemplate() {
	editingTplId.value = null;
	tplForm.name = '';
	tplForm.description = '';
	tplForm.event_type = 'all';
	tplForm.channel_type = 'all';
	tplForm.content = '';
	tplForm.is_active = true;
	tplPreviewIncidentId.value = props.recentIncidents[0]?.id ?? null;
	tplPreviewRendered.value = '';
	tplPreviewError.value = '';
	tplDialogVisible.value = true;
}

function openEditTemplate(row: NotificationTemplateItem) {
	editingTplId.value = row.id;
	tplForm.name = row.name;
	tplForm.description = row.description || '';
	tplForm.event_type = row.event_type;
	tplForm.channel_type = row.channel_type || 'all';
	tplForm.content = row.content;
	tplForm.is_active = row.is_active;
	tplPreviewIncidentId.value = props.recentIncidents[0]?.id ?? null;
	tplDialogVisible.value = true;
	runTemplatePreview();
}

function appendTemplateVar(snippet: string) {
	tplForm.content = `${tplForm.content}${tplForm.content.endsWith(' ') ? '' : ' '}${snippet}`;
	runTemplatePreview();
}

async function runTemplatePreview() {
	if (!tplForm.content.trim()) {
		tplPreviewRendered.value = '';
		tplPreviewError.value = '';
		return;
	}
	tplPreviewLoading.value = true;
	try {
		const res = await notificationApi.previewTemplate({
			content: tplForm.content,
			event_type: tplForm.event_type,
			incident_id: tplPreviewIncidentId.value,
		});
		if (res.ok) {
			tplPreviewRendered.value = res.rendered;
			tplPreviewError.value = '';
		} else {
			tplPreviewRendered.value = '';
			tplPreviewError.value = res.error || t('message.bubu.notifications.tplRenderFailed');
		}
	} catch (err: any) {
		tplPreviewError.value = err?.message || t('message.bubu.notifications.tplPreviewRequestFailed');
	} finally {
		tplPreviewLoading.value = false;
	}
}

async function submitTemplate() {
	if (!tplForm.name.trim() || !tplForm.content.trim()) {
		ElMessage.warning(t('message.bubu.notifications.tplFieldsRequired'));
		return;
	}
	const payload = {
		name: tplForm.name.trim(),
		description: tplForm.description.trim(),
		event_type: tplForm.event_type,
		channel_type: tplForm.channel_type,
		content: tplForm.content,
		is_active: tplForm.is_active,
	};
	if (editingTplId.value) {
		await notificationApi.updateTemplate(editingTplId.value, payload);
		ElMessage.success(t('message.bubu.notifications.tplUpdated'));
	} else {
		await notificationApi.createTemplate(payload);
		ElMessage.success(t('message.bubu.notifications.tplCreated'));
	}
	tplDialogVisible.value = false;
	await fetchTemplates();
}

async function toggleTemplateActive(row: NotificationTemplateItem) {
	await notificationApi.updateTemplate(row.id, { is_active: row.is_active });
	ElMessage.success(
		row.is_active ? t('message.bubu.notifications.tplEnabled') : t('message.bubu.notifications.tplDisabled')
	);
}

async function deleteTemplate(row: NotificationTemplateItem) {
	await ElMessageBox.confirm(
		t('message.bubu.notifications.deleteTplConfirm', { name: row.name }),
		t('message.bubu.notifications.deleteTplTitle'),
		{ type: 'warning' }
	);
	await notificationApi.removeTemplate(row.id);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchTemplates();
}

defineExpose({ fetchTemplates, openCreateTemplate });
</script>

<template>
	<div>
		<el-card shadow="never" class="table-card">
			<div class="section-head" style="margin-bottom: 12px">
				<span class="section-title">{{ t('message.bubu.notifications.configuredTemplatesTitle') }}</span>
				<div class="channel-toolbar">
					<TableSearchInput
						v-model="templatesSearch"
						:placeholder="t('message.bubu.notifications.templateSearchPlaceholder')"
						size="small"
						width="230px"
						@search="fetchTemplates(true)"
					/>
					<el-button size="small" @click="fetchTemplates()">
						{{ t('message.bubu.domain.actions.refresh') }}
					</el-button>
				</div>
			</div>
			<el-table
				:data="templates"
				stripe
				:row-class-name="() => (canConfigure ? 'dblclick-row' : '')"
				@row-dblclick="(row: NotificationTemplateItem) => canConfigure && openEditTemplate(row)"
			>
				<el-table-column prop="name" :label="t('message.bubu.notifications.colTplName')" min-width="170" />
				<el-table-column :label="t('message.bubu.notifications.colTplEvent')" width="180">
					<template #default="{ row }">
						<el-tag size="small" effect="plain">
							{{ templateEventLabel[row.event_type] || row.event_type }}
						</el-tag>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.notifications.colTplSummary')" min-width="280">
					<template #default="{ row }">
						<el-popover placement="top-start" :width="480" trigger="hover" :show-after="200">
							<template #reference>
								<div class="tpl-summary-cell mono">{{ row.content }}</div>
							</template>
							<div class="tpl-hover-pop">
								<div class="tpl-hover-head">{{ t('message.bubu.notifications.tplHoverTitle') }}</div>
								<pre class="tpl-hover-pre mono">{{ row.content }}</pre>
							</div>
						</el-popover>
					</template>
				</el-table-column>
				<el-table-column :label="t('message.bubu.notifications.colEnabled')" width="84" align="center">
					<template #default="{ row }">
						<el-switch v-model="row.is_active" :disabled="!canConfigure" @click.stop @change="toggleTemplateActive(row)" />
					</template>
				</el-table-column>
				<el-table-column v-if="canConfigure" :label="t('message.bubu.notifications.colActions')" width="130" fixed="right">
					<template #default="{ row }">
						<el-button link type="primary" @click.stop="openEditTemplate(row)">
							{{ t('message.bubu.domain.actions.edit') }}
						</el-button>
						<el-button link type="danger" @click.stop="deleteTemplate(row)">
							{{ t('message.bubu.domain.actions.delete') }}
						</el-button>
					</template>
				</el-table-column>
			</el-table>
			<PaginationBar
				v-model:page="templatesPage"
				v-model:page-size="templatesPageSize"
				:total="templatesTotal"
				@change="fetchTemplates()"
			/>
		</el-card>

		<el-dialog
			v-model="tplDialogVisible"
			:title="
				editingTplId
					? t('message.bubu.notifications.editTplTitle')
					: t('message.bubu.notifications.createTplTitle')
			"
			width="920px"
		>
			<div class="tpl-editor-grid">
				<el-form label-position="top">
					<el-row :gutter="10">
						<el-col :span="14">
							<el-form-item :label="t('message.bubu.notifications.fieldTplName')" required>
								<el-input
									v-model="tplForm.name"
									:placeholder="t('message.bubu.notifications.fieldTplNamePlaceholder')"
								/>
							</el-form-item>
						</el-col>
						<el-col :span="10">
							<el-form-item :label="t('message.bubu.notifications.fieldTplEventType')">
								<el-select v-model="tplForm.event_type" style="width: 100%" @change="runTemplatePreview">
									<el-option v-for="opt in templateEventOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
								</el-select>
							</el-form-item>
						</el-col>
					</el-row>
					<el-form-item :label="t('message.bubu.notifications.fieldTplDesc')">
						<el-input
							v-model="tplForm.description"
							:placeholder="t('message.bubu.notifications.fieldTplDescPlaceholder')"
						/>
					</el-form-item>
					<el-form-item :label="t('message.bubu.notifications.fieldTplContent')" required>
						<div class="var-chips">
							<button
								v-for="v in templateVarSnippets"
								:key="v"
								type="button"
								class="var-chip mono"
								@click="appendTemplateVar(v)"
							>
								{{ v }}
							</button>
							<button
								type="button"
								class="var-chip var-chip-action"
								@click="insertStarterTemplate"
							>
								{{ t('message.bubu.notifications.insertStarterTemplateBtn') }}
							</button>
						</div>
						<el-input
							v-model="tplForm.content"
							type="textarea"
							:rows="9"
							class="mono-ta"
							:placeholder="t('message.bubu.notifications.fieldTplContentPlaceholder')"
							@input="scheduleTemplatePreview"
							@blur="runTemplatePreview"
						/>
						<div class="field-help">{{ t('message.bubu.notifications.fieldTplContentHelp') }}</div>
					</el-form-item>
				</el-form>

				<div class="tpl-preview-pane">
					<div class="preview-head">
						<span class="preview-title">{{ t('message.bubu.notifications.previewTitle') }}</span>
						<div style="display: flex; gap: 6px; align-items: center; flex-wrap: wrap">
							<el-radio-group v-model="tplPreviewMode" size="small">
								<el-radio-button value="rendered">
									{{ t('message.bubu.notifications.previewModeRendered') }}
								</el-radio-button>
								<el-radio-button value="raw">
									{{ t('message.bubu.notifications.previewModeRaw') }}
								</el-radio-button>
							</el-radio-group>
							<el-select
								v-model="tplPreviewIncidentId"
								clearable
								size="small"
								style="width: 175px"
								:placeholder="t('message.bubu.notifications.previewIncidentPlaceholder')"
								@change="runTemplatePreview"
							>
								<el-option
									v-for="inc in recentIncidents"
									:key="inc.id"
									:label="`${inc.incident_no} · ${inc.severity}`"
									:value="inc.id"
								/>
							</el-select>
							<el-button size="small" :loading="tplPreviewLoading" @click="runTemplatePreview">
								{{ t('message.bubu.domain.actions.refresh') }}
							</el-button>
						</div>
					</div>
					<el-alert v-if="tplPreviewError" type="error" :closable="false" :title="tplPreviewError" style="margin-bottom: 10px" />
					<div v-else-if="tplPreviewMode === 'rendered'" class="preview-md-box">
						<MarkdownView v-if="tplPreviewRendered" :content="tplPreviewRendered" compact />
						<span v-else style="font-size: 12px; color: #9ca3af">
							{{ t('message.bubu.notifications.previewEmptyRendered') }}
						</span>
					</div>
					<pre v-else class="preview-box">{{ tplPreviewRendered || t('message.bubu.notifications.previewEmptyRaw') }}</pre>
				</div>
			</div>
			<template #footer>
				<el-button @click="tplDialogVisible = false">{{ t('message.bubu.domain.actions.cancel') }}</el-button>
				<el-button type="primary" @click="submitTemplate">
					{{ editingTplId ? t('message.bubu.notifications.saveTplBtn') : t('message.bubu.notifications.createTplBtn') }}
				</el-button>
			</template>
		</el-dialog>
	</div>
</template>

<style scoped lang="scss">
.table-card {
	border-radius: 12px;
}
.section-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 10px;
	flex-wrap: wrap;
	margin-bottom: 12px;
}
.section-title {
	font-size: 14px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.channel-toolbar {
	display: flex;
	align-items: center;
	gap: 8px;
	flex-wrap: wrap;
}
.field-help {
	font-size: 11.5px;
	color: #71717a;
	line-height: 1.45;
	margin-top: 4px;
}
.mono {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.tpl-editor-grid {
	display: grid;
	grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
	gap: 16px;
}
.var-chips {
	display: flex;
	flex-wrap: wrap;
	gap: 5px;
	margin-bottom: 6px;
}
.var-chip {
	border: 1px solid var(--ah-border, #e4e4e7);
	background: var(--ah-surface-subtle, #fafafa);
	color: var(--ah-ink, #3f3f46);
	font-size: 11px;
	padding: 2px 6px;
	border-radius: 5px;
	cursor: pointer;
	&:hover {
		background: var(--ah-surface-hover, #f4f4f5);
		border-color: var(--ah-ink-strong, #18181b);
		color: var(--ah-ink-strong, #18181b);
	}
}
.var-chip-action {
	border-color: var(--ah-tint-indigo-bg, #c7d2fe);
	background: var(--ah-tint-indigo-bg, #eef2ff);
	color: var(--ah-tint-indigo-fg, #3730a3);
}
.mono-ta :deep(textarea) {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
	line-height: 1.5;
}
.tpl-preview-pane {
	border: 1px solid var(--ah-border, #e6e8ec);
	border-radius: 10px;
	background: var(--ah-surface-subtle, #fafafa);
	padding: 12px;
	display: flex;
	flex-direction: column;
	min-width: 0;
}
.preview-head {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	margin-bottom: 10px;
}
.preview-title {
	font-size: 13px;
	font-weight: 600;
	color: var(--ah-ink-strong, #18181b);
}
.preview-box {
	margin: 0;
	flex: 1;
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #eceef2);
	border-radius: 8px;
	padding: 12px;
	white-space: pre-wrap;
	word-break: break-word;
	font-size: 12.5px;
	line-height: 1.6;
	color: var(--ah-ink, #27272a);
	font-family: -apple-system, BlinkMacSystemFont, 'SF Pro Text', 'PingFang SC', sans-serif;
}
.preview-md-box {
	flex: 1;
	min-height: 260px;
	max-height: 440px;
	overflow-y: auto;
	padding: 12px 14px;
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 8px;
}
.tpl-summary-cell {
	font-size: 11.5px;
	color: #52525b;
	white-space: nowrap;
	overflow: hidden;
	text-overflow: ellipsis;
}
.tpl-hover-pop {
	display: flex;
	flex-direction: column;
	gap: 6px;
}
.tpl-hover-head {
	font-size: 11.5px;
	font-weight: 600;
	color: var(--ah-ink-secondary, #475569);
}
.tpl-hover-pre {
	margin: 0;
	padding: 10px 12px;
	background: #0f172a;
	color: #e2e8f0;
	border-radius: 6px;
	font-size: 12px;
	line-height: 1.55;
	white-space: pre-wrap;
	word-break: break-word;
	max-height: 300px;
	overflow-y: auto;
}
</style>
