<script setup lang="ts">
import { computed, nextTick, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import MarkdownView from './MarkdownView.vue';

const { t } = useI18n();

const props = withDefaults(
	defineProps<{
		modelValue?: string | null;
		mode?: 'compact' | 'full';
		placeholder?: string;
		rows?: number;
		minHeight?: number;
		disabled?: boolean;
		readonly?: boolean;
		maxlength?: number;
	}>(),
	{
		modelValue: '',
		mode: 'compact',
		placeholder: '',
		rows: undefined,
		minHeight: undefined,
		disabled: false,
		readonly: false,
		maxlength: undefined,
	}
);

const resolvedPlaceholder = computed(() => props.placeholder || t('message.bubu.editor.defaultPlaceholder'));

const emit = defineEmits<{
	(e: 'update:modelValue', val: string): void;
	(e: 'change', val: string): void;
}>();

type ViewTab = 'edit' | 'split' | 'preview';
const viewTab = ref<ViewTab>('edit');
const textareaRef = ref<HTMLTextAreaElement | null>(null);
const isFocused = ref(false);

const textValue = computed({
	get: () => props.modelValue ?? '',
	set: (val: string) => {
		emit('update:modelValue', val);
		emit('change', val);
	},
});

const effectiveRows = computed(() => {
	if (props.rows) return props.rows;
	return props.mode === 'full' ? 10 : 3;
});

const bodyMinHeight = computed(() => {
	if (props.minHeight) return `${props.minHeight}px`;
	return props.mode === 'full' ? '220px' : `${Math.max(effectiveRows.value * 24 + 14, 78)}px`;
});

function updateAndRestoreSelection(newVal: string, selStart: number, selEnd: number) {
	textValue.value = newVal;
	nextTick(() => {
		const el = textareaRef.value;
		if (!el) return;
		el.focus();
		el.setSelectionRange(selStart, selEnd);
	});
}

function wrapInline(prefix: string, suffix: string, fallbackText: string) {
	if (props.disabled || props.readonly) return;
	if (viewTab.value === 'preview') viewTab.value = 'edit';
	nextTick(() => {
		const el = textareaRef.value;
		if (!el) return;
		const val = textValue.value;
		const start = el.selectionStart ?? val.length;
		const end = el.selectionEnd ?? val.length;
		const selected = val.slice(start, end);
		const inner = selected || fallbackText;
		const next = val.slice(0, start) + prefix + inner + suffix + val.slice(end);
		updateAndRestoreSelection(next, start + prefix.length, start + prefix.length + inner.length);
	});
}

function prefixLines(prefixBuilder: (idx: number) => string, fallbackText: string) {
	if (props.disabled || props.readonly) return;
	if (viewTab.value === 'preview') viewTab.value = 'edit';
	nextTick(() => {
		const el = textareaRef.value;
		if (!el) return;
		const val = textValue.value;
		const start = el.selectionStart ?? val.length;
		const end = el.selectionEnd ?? val.length;
		const lineStart = val.lastIndexOf('\n', Math.max(0, start - 1)) + 1;
		const nextNewline = val.indexOf('\n', end);
		const lineEnd = nextNewline === -1 ? val.length : nextNewline;
		const block = val.slice(lineStart, lineEnd);

		if (!block.trim() && start === end) {
			const pfx = prefixBuilder(0);
			const inserted = pfx + fallbackText;
			const next = val.slice(0, start) + inserted + val.slice(end);
			updateAndRestoreSelection(next, start + pfx.length, start + inserted.length);
			return;
		}

		const lines = block.split('\n');
		const transformed = lines.map((l, idx) => `${prefixBuilder(idx)}${l}`).join('\n');
		const next = val.slice(0, lineStart) + transformed + val.slice(lineEnd);
		updateAndRestoreSelection(next, lineStart, lineStart + transformed.length);
	});
}

function insertCodeBlock() {
	if (props.disabled || props.readonly) return;
	if (viewTab.value === 'preview') viewTab.value = 'edit';
	nextTick(() => {
		const el = textareaRef.value;
		if (!el) return;
		const val = textValue.value;
		const start = el.selectionStart ?? val.length;
		const end = el.selectionEnd ?? val.length;
		const selected = val.slice(start, end) || t('message.bubu.editor.snippetCode');
		const needLeadNl = start > 0 && val[start - 1] !== '\n' ? '\n' : '';
		const needTrailNl = end < val.length && val[end] !== '\n' ? '\n' : '';
		const snippet = `${needLeadNl}\`\`\`bash\n${selected}\n\`\`\`${needTrailNl}`;
		const next = val.slice(0, start) + snippet + val.slice(end);
		const codeStart = start + needLeadNl.length + 8;
		updateAndRestoreSelection(next, codeStart, codeStart + selected.length);
	});
}

function insertLink() {
	if (props.disabled || props.readonly) return;
	if (viewTab.value === 'preview') viewTab.value = 'edit';
	nextTick(() => {
		const el = textareaRef.value;
		if (!el) return;
		const val = textValue.value;
		const start = el.selectionStart ?? val.length;
		const end = el.selectionEnd ?? val.length;
		const label = val.slice(start, end) || t('message.bubu.editor.snippetLink');
		const snippet = `[${label}](https://)`;
		const next = val.slice(0, start) + snippet + val.slice(end);
		const urlStart = start + label.length + 3;
		updateAndRestoreSelection(next, urlStart, urlStart + 8);
	});
}

function insertTable() {
	if (props.disabled || props.readonly) return;
	if (viewTab.value === 'preview') viewTab.value = 'edit';
	nextTick(() => {
		const el = textareaRef.value;
		if (!el) return;
		const val = textValue.value;
		const start = el.selectionStart ?? val.length;
		const end = el.selectionEnd ?? val.length;
		const lead = start > 0 && val[start - 1] !== '\n' ? '\n' : '';
		const table = `${lead}| ${t('message.bubu.editor.tableHeaderCol1')} | ${t('message.bubu.editor.tableHeaderCol2')} |\n| --- | --- |\n| ${t('message.bubu.editor.tableSampleItem')} | ${t('message.bubu.editor.tableSampleResult')} |\n`;
		const next = val.slice(0, start) + table + val.slice(end);
		updateAndRestoreSelection(next, start + table.length, start + table.length);
	});
}

function handleKeydown(e: KeyboardEvent) {
	if (props.disabled || props.readonly) return;
	const mod = e.metaKey || e.ctrlKey;
	if (mod && e.key.toLowerCase() === 'b') {
		e.preventDefault();
		wrapInline('**', '**', t('message.bubu.editor.snippetBold'));
	} else if (mod && e.key.toLowerCase() === 'i') {
		e.preventDefault();
		wrapInline('*', '*', t('message.bubu.editor.snippetItalic'));
	} else if (mod && e.key.toLowerCase() === 'k') {
		e.preventDefault();
		insertLink();
	} else if (e.key === 'Tab') {
		e.preventDefault();
		const el = textareaRef.value;
		if (!el) return;
		const val = textValue.value;
		const start = el.selectionStart ?? 0;
		const end = el.selectionEnd ?? 0;
		const next = val.slice(0, start) + '  ' + val.slice(end);
		updateAndRestoreSelection(next, start + 2, start + 2);
	}
}
</script>

<template>
	<div v-if="readonly" class="md-editor-readonly">
		<MarkdownView v-if="textValue.trim()" :content="textValue" :compact="mode === 'compact'" />
		<span v-else class="md-empty-tip">{{ t('message.bubu.editor.emptyReadonly') }}</span>
	</div>
	<div
		v-else
		class="md-editor"
		:class="[`is-${mode}`, { 'is-focused': isFocused, 'is-disabled': disabled }]"
	>
		<div class="md-toolbar">
			<div class="md-tb-left">
				<button
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.boldTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="wrapInline('**', '**', t('message.bubu.editor.snippetBold'))"
				>
					<strong>B</strong>
				</button>
				<button
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.italicTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="wrapInline('*', '*', t('message.bubu.editor.snippetItalic'))"
				>
					<em>I</em>
				</button>
				<button
					v-if="mode === 'full'"
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.strikeTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="wrapInline('~~', '~~', t('message.bubu.editor.snippetStrike'))"
				>
					<del>S</del>
				</button>
				<button
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.headingTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="prefixLines(() => (mode === 'full' ? '## ' : '### '), t('message.bubu.editor.snippetHeading'))"
				>
					H
				</button>
				<span class="md-tb-sep" />
				<button
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.bulletListTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="prefixLines(() => '- ', t('message.bubu.editor.snippetListItem'))"
				>
					{{ t('message.bubu.editor.bulletListBtn') }}
				</button>
				<button
					v-if="mode === 'full'"
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.orderedListTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="prefixLines((i) => `${i + 1}. `, t('message.bubu.editor.snippetStep'))"
				>
					{{ t('message.bubu.editor.orderedListBtn') }}
				</button>
				<button
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.taskListTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="prefixLines(() => '- [ ] ', t('message.bubu.editor.snippetTask'))"
				>
					{{ t('message.bubu.editor.taskListBtn') }}
				</button>
				<button
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.quoteTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="prefixLines(() => '> ', t('message.bubu.editor.snippetQuote'))"
				>
					”
				</button>
				<span class="md-tb-sep" />
				<button
					type="button"
					class="md-tb-btn mono"
					:title="t('message.bubu.editor.inlineCodeTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="wrapInline('`', '`', 'code')"
				>
					&lt;/&gt;
				</button>
				<button
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.codeBlockTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="insertCodeBlock"
				>
					{{ t('message.bubu.editor.codeBlockBtn') }}
				</button>
				<button
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.linkTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="insertLink"
				>
					{{ t('message.bubu.editor.linkBtn') }}
				</button>
				<button
					v-if="mode === 'full'"
					type="button"
					class="md-tb-btn"
					:title="t('message.bubu.editor.tableTitle')"
					:disabled="disabled"
					@mousedown.prevent
					@click="insertTable"
				>
					{{ t('message.bubu.editor.tableBtn') }}
				</button>
			</div>

			<div class="md-tb-right">
				<div class="md-view-switch">
					<button
						type="button"
						class="md-sw-btn"
						:class="{ active: viewTab === 'edit' }"
						@click="viewTab = 'edit'"
					>
						{{ t('message.bubu.editor.tabEdit') }}
					</button>
					<button
						v-if="mode === 'full'"
						type="button"
						class="md-sw-btn"
						:class="{ active: viewTab === 'split' }"
						@click="viewTab = 'split'"
					>
						{{ t('message.bubu.editor.tabSplit') }}
					</button>
					<button
						type="button"
						class="md-sw-btn"
						:class="{ active: viewTab === 'preview' }"
						@click="viewTab = 'preview'"
					>
						{{ t('message.bubu.editor.tabPreview') }}
					</button>
				</div>
			</div>
		</div>

		<div class="md-body" :class="{ 'is-split': viewTab === 'split' }" :style="{ minHeight: bodyMinHeight }">
			<textarea
				v-show="viewTab !== 'preview'"
				ref="textareaRef"
				v-model="textValue"
				class="md-textarea"
				:rows="effectiveRows"
				:placeholder="resolvedPlaceholder"
				:disabled="disabled"
				:maxlength="maxlength"
				:style="{ minHeight: bodyMinHeight }"
				@focus="isFocused = true"
				@blur="isFocused = false"
				@keydown="handleKeydown"
			/>
			<div v-if="viewTab === 'preview' || viewTab === 'split'" class="md-preview" :style="{ minHeight: bodyMinHeight }">
				<MarkdownView v-if="textValue.trim()" :content="textValue" :compact="mode === 'compact'" />
				<div v-else class="md-empty-tip">{{ t('message.bubu.editor.emptyPreview') }}</div>
			</div>
		</div>
	</div>
</template>

<style scoped lang="scss">
.md-editor-readonly {
	width: 100%;
	padding: 10px 12px;
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	background: var(--ah-surface-subtle, #f9fafb);
}

.md-editor {
	width: 100%;
	border: 1px solid var(--ah-border-strong, #dcdfe6);
	border-radius: 6px;
	background: var(--ah-surface, #ffffff);
	overflow: hidden;
	transition: border-color 0.15s ease, box-shadow 0.15s ease;

	&:hover:not(.is-disabled) {
		border-color: var(--ah-ink-muted, #c0c4cc);
	}

	&.is-focused {
		border-color: var(--ah-focus-border, #2563eb);
		box-shadow: 0 0 0 2px var(--ah-focus-ring, rgba(37, 99, 235, 0.12));
	}

	&.is-disabled {
		background: var(--ah-surface-subtle, #f5f7fa);
		opacity: 0.78;
	}
}

.md-toolbar {
	display: flex;
	align-items: center;
	justify-content: space-between;
	gap: 8px;
	flex-wrap: wrap;
	padding: 5px 8px;
	background: var(--ah-surface-subtle, #f8fafc);
	border-bottom: 1px solid var(--ah-border, #e5e7eb);
}

.md-tb-left {
	display: flex;
	align-items: center;
	gap: 2px;
	flex-wrap: wrap;
}

.md-tb-btn {
	border: 1px solid transparent;
	background: transparent;
	color: var(--ah-ink-secondary, #374151);
	font-size: 12px;
	line-height: 1;
	height: 24px;
	padding: 0 6px;
	border-radius: 4px;
	cursor: pointer;
	transition: background-color 0.12s, color 0.12s, border-color 0.12s;

	&:hover:not(:disabled) {
		background: var(--ah-surface-hover, #e2e8f0);
		color: var(--ah-ink-strong, #111827);
	}

	&:disabled {
		cursor: not-allowed;
		opacity: 0.5;
	}

	&.mono {
		font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
		font-size: 11px;
	}
}

.md-tb-sep {
	width: 1px;
	height: 14px;
	background: var(--ah-border-strong, #d1d5db);
	margin: 0 4px;
}

.md-tb-right {
	margin-left: auto;
	display: flex;
	align-items: center;
}

.md-view-switch {
	display: inline-flex;
	background: var(--ah-surface-hover, #e5e7eb);
	border-radius: 5px;
	padding: 2px;
	gap: 2px;
}

.md-sw-btn {
	border: none;
	background: transparent;
	color: var(--ah-ink-secondary, #4b5563);
	font-size: 11px;
	padding: 3px 8px;
	border-radius: 4px;
	cursor: pointer;
	line-height: 1.2;
	transition: background-color 0.12s, color 0.12s;

	&.active {
		background: var(--ah-surface, #ffffff);
		color: var(--ah-accent-link, #1d4ed8);
		font-weight: 600;
		box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
	}
}

.md-body {
	display: flex;
	width: 100%;

	&.is-split {
		.md-textarea {
			width: 50%;
			border-right: 1px solid var(--ah-border, #e5e7eb);
		}
		.md-preview {
			width: 50%;
		}
	}
}

.md-textarea {
	width: 100%;
	border: none;
	outline: none;
	resize: vertical;
	padding: 9px 11px;
	font-size: 13px;
	line-height: 1.6;
	color: var(--ah-ink, #1f2937);
	background: transparent;
	font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'PingFang SC', 'Microsoft YaHei', sans-serif;
	box-sizing: border-box;

	&::placeholder {
		color: var(--ah-ink-muted, #9ca3af);
	}
}

.md-preview {
	width: 100%;
	padding: 9px 12px;
	background: var(--ah-surface, #ffffff);
	overflow-y: auto;
	box-sizing: border-box;
}

.md-empty-tip {
	font-size: 12px;
	color: var(--ah-ink-muted, #9ca3af);
	padding: 6px 0;
}
</style>
