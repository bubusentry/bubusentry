/**
 * Shared BubuSentry date/time, duration, and Markdown/AI-adoption formatting utilities (FE-P2-6).
 */

function pad2(n: number): string {
	return String(n).padStart(2, '0');
}

function parseDate(raw?: string | number | Date | null): Date | null {
	if (raw === null || raw === undefined || raw === '') return null;
	const d = raw instanceof Date ? raw : new Date(raw);
	return Number.isNaN(d.getTime()) ? null : d;
}

/** Format timestamp as `YYYY-MM-DD HH:mm:ss` (canonical full display). */
export function formatDateTime(raw?: string | number | Date | null, fallback = '—'): string {
	const d = parseDate(raw);
	if (!d) return raw ? String(raw) : fallback;
	return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

/** Format timestamp as `YYYY-MM-DD HH:mm` (for public status page / timeline minutes). */
export function formatMinuteDateTime(raw?: string | number | Date | null, fallback = '—'): string {
	const d = parseDate(raw);
	if (!d) return raw ? String(raw) : fallback;
	return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/** Format timestamp as `MM-DD HH:mm:ss` (compact table/timeline display). */
export function formatShortDateTime(raw?: string | number | Date | null, fallback = '—'): string {
	const d = parseDate(raw);
	if (!d) return raw ? String(raw) : fallback;
	return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

/** Format duration in seconds into concise units (e.g. `45s`, `12m 30s`, `2h 15m`). */
export function formatDuration(seconds?: number | null, fallback = '—'): string {
	if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return fallback;
	const s = Math.max(0, Math.round(Number(seconds)));
	if (s < 60) return `${s}s`;
	if (s < 3600) {
		const m = Math.floor(s / 60);
		const rem = s % 60;
		return rem > 0 ? `${m}m ${rem}s` : `${m}m`;
	}
	const h = Math.floor(s / 3600);
	const m = Math.floor((s % 3600) / 60);
	return m > 0 ? `${h}h ${m}m` : `${h}h`;
}

/** Detect whether a text string contains Markdown block/inline syntax worth rendering with `<MarkdownView />`. */
export function isMarkdownText(text?: string | null): boolean {
	if (!text) return false;
	return /(^|\n)\s*(#{1,6}\s|[-*+]\s|\d+\.\s|```|>\s)|\*\*[^*]+\*\*|~~[^~]+~~|`[^`\n]+`|\[[^\]]+\]\([^)\s]+\)|【采纳 AI 研判/.test(
		text
	);
}

/** Detect whether a comment/timeline entry was adopted from an AI diagnosis run. */
export function isAiAdoptedText(text?: string | null, meta?: Record<string, any> | null): boolean {
	if (meta?.source === 'ai_diagnosis_adopt') return true;
	if (!text) return false;
	return (
		text.includes('【采纳 AI 研判') ||
		text.includes('AI 智能研判结论') ||
		text.includes('【AI 智能研判结论】') ||
		text.includes('AI 研判结论')
	);
}
