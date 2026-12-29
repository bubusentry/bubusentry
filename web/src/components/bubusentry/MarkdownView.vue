<script setup lang="ts">
import { computed } from 'vue';

const props = withDefaults(
	defineProps<{
		content?: string | null;
		compact?: boolean;
		inline?: boolean;
	}>(),
	{
		content: '',
		compact: false,
		inline: false,
	}
);

function escapeHtml(raw: string): string {
	return raw
		.replace(/&/g, '&amp;')
		.replace(/</g, '&lt;')
		.replace(/>/g, '&gt;')
		.replace(/"/g, '&quot;')
		.replace(/'/g, '&#39;');
}

function renderInline(raw: string): string {
	// Protect inline code spans first so inner markdown syntax isn't mangled
	const codeTokens: string[] = [];
	let text = escapeHtml(raw).replace(/`([^`\n]+)`/g, (_, code: string) => {
		const idx = codeTokens.length;
		codeTokens.push(`<code class="md-inline-code">${code}</code>`);
		return `@@CODE_${idx}@@`;
	});

	// Safe links [label](url) - allow only http(s) or relative paths
	text = text.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, label: string, url: string) => {
		const trimmed = url.trim();
		if (/^(https?:\/\/|\/)/i.test(trimmed)) {
			return `<a class="md-link" href="${trimmed}" target="_blank" rel="noopener noreferrer">${label}</a>`;
		}
		return `${label} (${trimmed})`;
	});

	// Bold + Italic (***text***), Bold (**text** or __text__)
	text = text.replace(/\*\*\*([^\n]+?)\*\*\*/g, '<strong><em>$1</em></strong>');
	text = text.replace(/\*\*([^\n]+?)\*\*/g, '<strong>$1</strong>');
	text = text.replace(/__([^_\n]+)__/g, '<strong>$1</strong>');

	// Strikethrough
	text = text.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');

	// Italic (*text*)
	text = text.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>');

	// Restore inline code tokens
	text = text.replace(/@@CODE_(\d+)@@/g, (_, idx: string) => codeTokens[Number(idx)] || '');
	return text;
}

function isTableSeparator(line: string): boolean {
	return /^\s*\|?(\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$/.test(line);
}

function splitTableRow(line: string): string[] {
	return line
		.trim()
		.replace(/^\|/, '')
		.replace(/\|$/, '')
		.split('|')
		.map((cell) => cell.trim());
}

function parseMarkdown(source: string): string {
	const lines = (source || '').replace(/\r\n/g, '\n').split('\n');
	const html: string[] = [];
	let i = 0;

	while (i < lines.length) {
		const line = lines[i];

		// Blank line
		if (!line.trim()) {
			i += 1;
			continue;
		}

		// Fenced code block ```lang
		const fenceMatch = line.match(/^\s*```([\w+-]*)\s*$/);
		if (fenceMatch) {
			const lang = escapeHtml(fenceMatch[1] || '');
			const codeLines: string[] = [];
			i += 1;
			while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) {
				codeLines.push(lines[i]);
				i += 1;
			}
			i += 1; // skip closing fence
			const langTag = lang ? `<span class="md-code-lang">${lang}</span>` : '';
			html.push(
				`<div class="md-code-wrap">${langTag}<pre class="md-code-block"><code>${escapeHtml(codeLines.join('\n'))}</code></pre></div>`
			);
			continue;
		}

		// Heading #..######
		const headingMatch = line.match(/^\s*(#{1,6})\s+(.+?)\s*#*$/);
		if (headingMatch) {
			const level = headingMatch[1].length;
			html.push(`<h${level} class="md-h md-h${level}">${renderInline(headingMatch[2])}</h${level}>`);
			i += 1;
			continue;
		}

		// Horizontal rule
		if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
			html.push('<hr class="md-hr" />');
			i += 1;
			continue;
		}

		// GFM Table
		if (line.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
			const headers = splitTableRow(line);
			i += 2;
			const bodyRows: string[][] = [];
			while (i < lines.length && lines[i].includes('|') && lines[i].trim() !== '') {
				bodyRows.push(splitTableRow(lines[i]));
				i += 1;
			}
			const thead = `<thead><tr>${headers.map((h) => `<th>${renderInline(h)}</th>`).join('')}</tr></thead>`;
			const tbody = `<tbody>${bodyRows
				.map((r) => `<tr>${headers.map((_, idx) => `<td>${renderInline(r[idx] || '')}</td>`).join('')}</tr>`)
				.join('')}</tbody>`;
			html.push(`<div class="md-table-wrap"><table class="md-table">${thead}${tbody}</table></div>`);
			continue;
		}

		// Blockquote
		if (/^\s*>\s?/.test(line)) {
			const quoteLines: string[] = [];
			while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
				quoteLines.push(lines[i].replace(/^\s*>\s?/, ''));
				i += 1;
			}
			html.push(`<blockquote class="md-quote">${parseMarkdown(quoteLines.join('\n'))}</blockquote>`);
			continue;
		}

		// Unordered / Task List
		if (/^\s*[-*+]\s+/.test(line)) {
			const items: string[] = [];
			while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
				const rawItem = lines[i].replace(/^\s*[-*+]\s+/, '');
				const taskMatch = rawItem.match(/^\[(x|X| )\]\s+(.*)$/);
				if (taskMatch) {
					const checked = taskMatch[1].toLowerCase() === 'x';
					items.push(
						`<li class="md-task-item"><span class="md-check ${checked ? 'checked' : ''}">${checked ? '✓' : ''}</span><span>${renderInline(taskMatch[2])}</span></li>`
					);
				} else {
					items.push(`<li>${renderInline(rawItem)}</li>`);
				}
				i += 1;
			}
			html.push(`<ul class="md-ul">${items.join('')}</ul>`);
			continue;
		}

		// Ordered List
		if (/^\s*\d+[.)]\s+/.test(line)) {
			const items: string[] = [];
			while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
				const rawItem = lines[i].replace(/^\s*\d+[.)]\s+/, '');
				items.push(`<li>${renderInline(rawItem)}</li>`);
				i += 1;
			}
			html.push(`<ol class="md-ol">${items.join('')}</ol>`);
			continue;
		}

		// Paragraph (merge consecutive plain lines)
		const paraLines: string[] = [];
		while (
			i < lines.length &&
			lines[i].trim() !== '' &&
			!/^\s*(?:```|#{1,6}\s|>\s?|[-*+]\s|\d+[.)]\s|-{3,}|\*{3,}|_{3,})/.test(lines[i]) &&
			!(lines[i].includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
		) {
			paraLines.push(renderInline(lines[i]));
			i += 1;
		}
		html.push(`<p class="md-p">${paraLines.join('<br />')}</p>`);
	}

	return html.join('\n');
}

const renderAsInline = computed(() => {
	if (!props.inline) return false;
	const src = (props.content || '').replace(/\r\n/g, '\n').trim();
	if (!src || src.includes('\n')) return false;
	return !/^\s*(?:```|#{1,6}\s|>\s?|[-*+]\s|\d+[.)]\s|-{3,}|\*{3,}|_{3,})/.test(src);
});

const renderedHtml = computed(() => {
	const src = props.content || '';
	if (renderAsInline.value) {
		return renderInline(src.trim());
	}
	return parseMarkdown(src);
});
</script>

<template>
	<span v-if="renderAsInline" class="ah-markdown is-inline" :class="{ compact }" v-html="renderedHtml" />
	<div v-else class="ah-markdown" :class="{ compact }" v-html="renderedHtml" />
</template>

<style scoped>
.ah-markdown {
	font-size: 13.5px;
	line-height: 1.7;
	color: var(--ah-ink, #1e293b);
	word-break: break-word;
}
.ah-markdown.compact {
	font-size: 13px;
	line-height: 1.65;
}
.ah-markdown.is-inline {
	display: inline;
}
.ah-markdown.compact :deep(> :first-child) {
	margin-top: 0;
}
.ah-markdown.compact :deep(> :last-child) {
	margin-bottom: 0;
}
.ah-markdown :deep(strong) {
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
.ah-markdown :deep(.md-h) {
	margin: 14px 0 8px;
	font-weight: 700;
	color: var(--ah-ink-strong, #0f172a);
	line-height: 1.4;
}
.ah-markdown :deep(.md-h:first-child) {
	margin-top: 2px;
}
.ah-markdown :deep(.md-h1) {
	font-size: 18px;
	padding-bottom: 6px;
	border-bottom: 1px solid var(--ah-border, #e2e8f0);
}
.ah-markdown :deep(.md-h2) {
	font-size: 15.5px;
	padding-bottom: 4px;
	border-bottom: 1px solid var(--ah-border-subtle, #f1f5f9);
}
.ah-markdown :deep(.md-h3) {
	font-size: 14px;
	color: var(--ah-accent-link, #1d4ed8);
}
.ah-markdown :deep(.md-h4),
.ah-markdown :deep(.md-h5),
.ah-markdown :deep(.md-h6) {
	font-size: 13.5px;
}
.ah-markdown :deep(.md-p) {
	margin: 6px 0;
}
.ah-markdown :deep(.md-ul),
.ah-markdown :deep(.md-ol) {
	margin: 6px 0 8px;
	padding-left: 20px;
}
.ah-markdown :deep(.md-ul li),
.ah-markdown :deep(.md-ol li) {
	margin: 3px 0;
}
.ah-markdown :deep(.md-task-item) {
	list-style: none;
	margin-left: -18px;
	display: flex;
	align-items: flex-start;
	gap: 6px;
}
.ah-markdown :deep(.md-check) {
	display: inline-flex;
	align-items: center;
	justify-content: center;
	width: 15px;
	height: 15px;
	margin-top: 3px;
	border-radius: 3px;
	border: 1px solid var(--ah-border-strong, #cbd5e1);
	font-size: 11px;
	flex-shrink: 0;
}
.ah-markdown :deep(.md-check.checked) {
	background: #10b981;
	border-color: #10b981;
	color: #ffffff;
}
.ah-markdown :deep(.md-inline-code) {
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 0.92em;
	background: var(--ah-surface-subtle, #f1f5f9);
	color: var(--ah-danger, #b91c1c);
	padding: 1px 5px;
	border-radius: 4px;
	border: 1px solid var(--ah-border, #e2e8f0);
}
:global(html.dark) .ah-markdown :deep(.md-inline-code) {
	background: rgba(15, 23, 42, 0.72);
	color: #7dd3fc;
	border-color: rgba(148, 163, 184, 0.28);
}
.ah-markdown :deep(.md-code-wrap) {
	position: relative;
	margin: 8px 0;
	border-radius: 8px;
	overflow: hidden;
	background: #0f172a;
	border: 1px solid var(--ah-border, transparent);
}
.ah-markdown :deep(.md-code-lang) {
	position: absolute;
	top: 6px;
	right: 10px;
	font-size: 10.5px;
	color: #94a3b8;
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	text-transform: uppercase;
}
.ah-markdown :deep(.md-code-block) {
	margin: 0;
	padding: 12px 14px;
	overflow-x: auto;
	background: transparent !important;
	color: #e2e8f0 !important;
	border: none !important;
	font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
	font-size: 12px;
	line-height: 1.55;
}
.ah-markdown :deep(.md-code-block code) {
	display: block;
	background: transparent !important;
	color: #e2e8f0 !important;
	border: none !important;
	padding: 0 !important;
	margin: 0 !important;
	border-radius: 0 !important;
	font-family: inherit;
	font-size: inherit;
	line-height: inherit;
	white-space: pre;
}
.ah-markdown :deep(.md-quote) {
	margin: 8px 0;
	padding: 6px 12px;
	border-left: 3px solid var(--el-color-primary, #3b82f6);
	background: var(--ah-surface-subtle, #f8fafc);
	color: var(--ah-ink-secondary, #475569);
	border-radius: 0 6px 6px 0;
}
.ah-markdown :deep(.md-hr) {
	border: none;
	border-top: 1px solid var(--ah-border, #e2e8f0);
	margin: 12px 0;
}
.ah-markdown :deep(.md-link) {
	color: var(--ah-accent-link, #2563eb);
	text-decoration: none;
}
.ah-markdown :deep(.md-link:hover) {
	text-decoration: underline;
}
.ah-markdown :deep(.md-table-wrap) {
	overflow-x: auto;
	margin: 8px 0;
}
.ah-markdown :deep(.md-table) {
	width: 100%;
	border-collapse: collapse;
	font-size: 12.5px;
}
.ah-markdown :deep(.md-table th),
.ah-markdown :deep(.md-table td) {
	border: 1px solid var(--ah-border, #e2e8f0);
	padding: 6px 10px;
	text-align: left;
}
.ah-markdown :deep(.md-table th) {
	background: var(--ah-surface-subtle, #f8fafc);
	font-weight: 600;
	color: var(--ah-ink-strong, #0f172a);
}
</style>
