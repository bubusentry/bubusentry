import type { MatcherItem } from '/@/api/bubusentry/alert';

export type RuleDraftTarget = 'silence' | 'inhibit' | 'drop' | 'routing';
export type RuleDraftSourceKind = 'alert' | 'noise_title' | 'noise_host' | 'noise_integration';

export interface RuleDraftPrefillPayload {
	id: string;
	workspaceId: number;
	target: RuleDraftTarget;
	matchers: MatcherItem[];
	suggestedName: string;
	sourceKind: RuleDraftSourceKind;
	sourceLabel: string;
	createdAt: number;
}

const STORAGE_KEY = 'bubusentry_rule_draft_prefill_v1';
const DRAFT_TTL_MS = 5 * 60 * 1000;

const HIGH_SIGNAL_LABEL_KEYS = [
	'alertname',
	'service',
	'app',
	'env',
	'cluster',
	'namespace',
	'component',
	'instance',
	'job',
];

let memoryDraft: RuleDraftPrefillPayload | null = null;

function safeSessionGet(): RuleDraftPrefillPayload | null {
	try {
		if (typeof sessionStorage === 'undefined') return null;
		const raw = sessionStorage.getItem(STORAGE_KEY);
		if (!raw) return null;
		const parsed = JSON.parse(raw);
		if (!parsed || typeof parsed !== 'object') return null;
		return parsed as RuleDraftPrefillPayload;
	} catch {
		return null;
	}
}

function safeSessionSet(draft: RuleDraftPrefillPayload | null) {
	try {
		if (typeof sessionStorage === 'undefined') return;
		if (!draft) {
			sessionStorage.removeItem(STORAGE_KEY);
		} else {
			sessionStorage.setItem(STORAGE_KEY, JSON.stringify(draft));
		}
	} catch {
		// Ignore storage quota or private-mode restrictions
	}
}

export function clearRuleDraftPrefill() {
	memoryDraft = null;
	safeSessionSet(null);
}

export function saveRuleDraftPrefill(input: Omit<RuleDraftPrefillPayload, 'id' | 'createdAt'>): RuleDraftPrefillPayload {
	const draft: RuleDraftPrefillPayload = {
		...input,
		id: `rd-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`,
		matchers: (input.matchers || []).map((m) => ({
			key: String(m.key || '').trim(),
			op: m.op || '=',
			value: Array.isArray(m.value) ? m.value.join(',') : String(m.value ?? '').trim(),
		})).filter((m) => m.key && m.value !== ''),
		suggestedName: String(input.suggestedName || '').trim().slice(0, 64),
		sourceLabel: String(input.sourceLabel || '').trim().slice(0, 120),
		createdAt: Date.now(),
	};
	memoryDraft = draft;
	safeSessionSet(draft);
	return draft;
}

/**
 * Consume a one-shot rule draft prefill for the target page within the exact workspace.
 * - Expired drafts (> 5 min) are discarded.
 * - Workspace mismatches are discarded immediately (strict multi-tenant boundary).
 * - Target mismatches are left untouched unless expired/wrong workspace.
 */
export function consumeRuleDraftPrefill(
	expectedTarget: RuleDraftTarget,
	currentWorkspaceId: number | null | undefined,
	nowMs = Date.now()
): RuleDraftPrefillPayload | null {
	const candidate = memoryDraft || safeSessionGet();
	if (!candidate) return null;
	if (!candidate.createdAt || nowMs - candidate.createdAt > DRAFT_TTL_MS) {
		clearRuleDraftPrefill();
		return null;
	}
	if (!currentWorkspaceId || Number(candidate.workspaceId) !== Number(currentWorkspaceId)) {
		clearRuleDraftPrefill();
		return null;
	}
	if (candidate.target !== expectedTarget) {
		return null;
	}
	clearRuleDraftPrefill();
	if (!Array.isArray(candidate.matchers) || candidate.matchers.length === 0) {
		return null;
	}
	return candidate;
}

export function getRuleDraftRouteLocation(draft: RuleDraftPrefillPayload): { path: string; query: Record<string, string> } {
	switch (draft.target) {
		case 'silence':
			return { path: '/bubusentry/silences', query: { prefill: draft.id } };
		case 'inhibit':
			return { path: '/bubusentry/inhibits', query: { tab: 'inhibits', prefill: draft.id } };
		case 'drop':
			return { path: '/bubusentry/inhibits', query: { tab: 'drops', prefill: draft.id } };
		case 'routing':
			return { path: '/bubusentry/routing', query: { prefill: draft.id } };
	}
}

export function buildSuggestedRuleName(prefix: string, subject: string, maxLen = 64): string {
	const cleanPrefix = String(prefix || '').trim();
	const cleanSubject = String(subject || '')
		.replace(/\s+/g, ' ')
		.trim();
	if (!cleanSubject) return cleanPrefix.slice(0, maxLen);
	const combined = cleanPrefix ? `${cleanPrefix} · ${cleanSubject}` : cleanSubject;
	return combined.length <= maxLen ? combined : `${combined.slice(0, Math.max(1, maxLen - 1))}…`;
}

export interface PrefillAlertLike {
	title?: string | null;
	description?: string | null;
	host?: string | null;
	severity?: string | null;
	status?: string | null;
	integration?: number | null;
	integration_id?: number | null;
	integration_name?: string | null;
	adapter_type?: string | null;
	labels_json?: Record<string, any> | null;
}

const CANONICAL_EVENT_FIELD_KEYS = new Set([
	'severity',
	'status',
	'title',
	'description',
	'host',
	'integration_id',
	'integration_name',
	'adapter_type',
]);

/**
 * Mirror backend `apps.common.matchers.resolve_matcher_field` precedence:
 * when a matcher key is a canonical top-level event field, the matching engine
 * always reads the normalized top-level Alert attribute (e.g. `severity = "P2"`)
 * rather than raw `labels_json.severity` (e.g. `"warning"`).
 */
export function resolveCanonicalAlertFieldValue(alert: PrefillAlertLike, key: string): string | null {
	if (!CANONICAL_EVENT_FIELD_KEYS.has(key)) return null;
	if (key === 'integration_id') {
		const rawId = alert.integration_id ?? alert.integration;
		if (rawId !== undefined && rawId !== null && String(rawId).trim()) {
			return String(rawId).trim();
		}
		return null;
	}
	const val = (alert as Record<string, any>)[key];
	if (val !== undefined && val !== null && String(val).trim()) {
		return String(val).trim();
	}
	return null;
}

export function buildMatchersFromAlert(alert: PrefillAlertLike, selectedLabels: string[] = []): MatcherItem[] {
	const out: MatcherItem[] = [];
	const seenKeys = new Set<string>();
	const pushUnique = (key: string, value: string) => {
		const k = key.trim();
		const v = value.trim();
		if (!k || !v || seenKeys.has(k)) return;
		seenKeys.add(k);
		out.push({ key: k, op: '=', value: v });
	};

	// 1. Honor explicit labels selected inside the alert detail drawer first, normalizing canonical keys
	for (const raw of selectedLabels || []) {
		const idx = raw.indexOf(':');
		if (idx <= 0) continue;
		const key = raw.slice(0, idx).trim();
		const rawVal = raw.slice(idx + 1).trim();
		const canonicalVal = resolveCanonicalAlertFieldValue(alert, key);
		pushUnique(key, canonicalVal ?? rawVal);
		if (out.length >= 6) break;
	}
	if (out.length > 0) return out;

	// 2. Otherwise synthesize a tight, low-blast-radius matcher set from host + high-signal labels
	const host = String(alert.host || '').trim();
	if (host) pushUnique('host', host);

	const labels = alert.labels_json && typeof alert.labels_json === 'object' ? alert.labels_json : {};
	let addedLabels = 0;
	for (const key of HIGH_SIGNAL_LABEL_KEYS) {
		if (addedLabels >= 3) break;
		const val = labels[key];
		if (val !== undefined && val !== null && String(val).trim()) {
			if (!seenKeys.has(key)) {
				const canonicalVal = resolveCanonicalAlertFieldValue(alert, key);
				pushUnique(key, canonicalVal ?? String(val));
				addedLabels += 1;
			}
		}
	}
	if (addedLabels === 0) {
		for (const [k, val] of Object.entries(labels)) {
			if (addedLabels >= 2) break;
			if (k.startsWith('__') || CANONICAL_EVENT_FIELD_KEYS.has(k)) continue;
			if (val !== undefined && val !== null && String(val).trim()) {
				if (!seenKeys.has(k)) {
					pushUnique(k, String(val));
					addedLabels += 1;
				}
			}
		}
	}

	// Guard against overly broad host-only or empty matcher when labels are absent
	const title = String(alert.title || '').trim();
	if (addedLabels === 0 && title) {
		pushUnique('title', title);
	}
	if (out.length === 0) {
		const severity = String(alert.severity || '').trim();
		if (severity) pushUnique('severity', severity);
		const integId = resolveCanonicalAlertFieldValue(alert, 'integration_id');
		if (integId) pushUnique('integration_id', integId);
		else {
			const integName = String(alert.integration_name || '').trim();
			if (integName) pushUnique('integration_name', integName);
		}
	}
	return out;
}

export function buildMatchersFromNoiseRow(
	kind: 'noise_title' | 'noise_host' | 'noise_integration',
	row: { title?: string; severity?: string; host?: string; integration_id?: number | string | null; name?: string }
): MatcherItem[] {
	if (kind === 'noise_title') {
		const out: MatcherItem[] = [];
		const title = String(row.title || '').trim();
		if (title) out.push({ key: 'title', op: '=', value: title });
		const sev = String(row.severity || '').trim();
		if (sev) out.push({ key: 'severity', op: '=', value: sev });
		return out;
	}
	if (kind === 'noise_host') {
		const host = String(row.host || '').trim();
		return host ? [{ key: 'host', op: '=', value: host }] : [];
	}
	if (row.integration_id !== undefined && row.integration_id !== null && String(row.integration_id).trim()) {
		return [{ key: 'integration_id', op: '=', value: String(row.integration_id).trim() }];
	}
	const integName = String(row.name || '').trim();
	return integName ? [{ key: 'integration_name', op: '=', value: integName }] : [];
}
