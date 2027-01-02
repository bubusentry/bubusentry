import type { Ref } from 'vue';
import type { AlertItem, TagMetaItem } from '/@/api/bubusentry/alert';
import { handlingStatusLabel } from '/@/utils/bubuDomainI18n';

export const SEVERITY_RANK: Record<string, number> = { P0: 0, P1: 1, P2: 2, P3: 3, P4: 4 };

export const HANDLING_TAG_TYPES: Record<string, 'danger' | 'warning' | 'info' | 'success'> = {
	unhandled: 'danger',
	processing: 'warning',
	observing: 'info',
	closed: 'success',
};

export interface AlertGroupBucket {
	key: string;
	label: string;
	rawValue: string;
	items: AlertItem[];
	highestSeverity: string;
	linkedCount: number;
}

const HANDLING_STATUS_KEYS: Record<string, string> = {
	unhandled: 'message.bubu.alerts.handlingStatus.unhandled',
	processing: 'message.bubu.alerts.handlingStatus.processing',
	observing: 'message.bubu.alerts.handlingStatus.observing',
	closed: 'message.bubu.alerts.handlingStatus.closed',
};

const ACTION_DIALOG_TITLE_KEYS: Record<string, string> = {
	process: 'message.bubu.alerts.handleDialog.titles.process',
	observe: 'message.bubu.alerts.handleDialog.titles.observe',
	ignore: 'message.bubu.alerts.handleDialog.titles.ignore',
	close: 'message.bubu.alerts.handleDialog.titles.close',
	reopen: 'message.bubu.alerts.handleDialog.titles.reopen',
};

const ACTION_TYPE_KEYS: Record<string, string> = {
	created: 'message.bubu.alerts.actionTypes.created',
	deduped: 'message.bubu.alerts.actionTypes.deduped',
	silenced: 'message.bubu.alerts.actionTypes.silenced',
	unsilenced: 'message.bubu.alerts.actionTypes.unsilenced',
	flapping_detected: 'message.bubu.alerts.actionTypes.flapping_detected',
	flapping_cleared: 'message.bubu.alerts.actionTypes.flapping_cleared',
	inhibited: 'message.bubu.alerts.actionTypes.inhibited',
	uninhibited: 'message.bubu.alerts.actionTypes.uninhibited',
	process: 'message.bubu.alerts.actionTypes.process',
	observe: 'message.bubu.alerts.actionTypes.observe',
	ignore: 'message.bubu.alerts.actionTypes.ignore',
	close: 'message.bubu.alerts.actionTypes.close',
	batch_close: 'message.bubu.alerts.actionTypes.batch_close',
	reopen: 'message.bubu.alerts.actionTypes.reopen',
	auto_resolved: 'message.bubu.alerts.actionTypes.auto_resolved',
	label_added: 'message.bubu.alerts.actionTypes.label_added',
	label_updated: 'message.bubu.alerts.actionTypes.label_updated',
	label_removed: 'message.bubu.alerts.actionTypes.label_removed',
};

export function highestSeverityOf(items: AlertItem[]): string {
	let best = 'P2';
	let bestRank = 9;
	for (const a of items) {
		const r = SEVERITY_RANK[a.severity] ?? 9;
		if (r < bestRank) {
			bestRank = r;
			best = a.severity;
		}
	}
	return best;
}

export function extractAvailableGroupKeys(facets: Array<{ label_key?: string }>, alerts: AlertItem[]): string[] {
	const set = new Set<string>();
	for (const f of facets) if (f.label_key) set.add(f.label_key);
	for (const a of alerts) {
		for (const k of Object.keys(a.labels_json || {})) if (k) set.add(k);
	}
	return Array.from(set).sort();
}

export function buildAlertGroups(
	alerts: AlertItem[],
	groupByKey: string,
	t: (key: string, params?: Record<string, any>) => string
): AlertGroupBucket[] {
	const gKey = groupByKey.trim();
	if (!gKey) return [];
	const map = new Map<string, AlertGroupBucket>();
	for (const item of alerts) {
		let rawVal = '';
		let label = '';
		if (gKey === '__host__') {
			rawVal = item.host || '';
			label = rawVal
				? t('message.bubu.alerts.group.hostValue', { value: rawVal })
				: t('message.bubu.alerts.group.hostEmpty');
		} else if (gKey === '__integration__') {
			rawVal = item.integration_name || '';
			label = rawVal
				? t('message.bubu.alerts.group.sourceValue', { value: rawVal })
				: t('message.bubu.alerts.group.sourceEmpty');
		} else if (gKey === '__incident__') {
			rawVal = item.incident_no || '';
			label = rawVal
				? t('message.bubu.alerts.group.incidentValue', { value: rawVal })
				: t('message.bubu.alerts.group.incidentEmpty');
		} else {
			rawVal = String((item.labels_json || {})[gKey] || '').trim();
			label = rawVal ? `${gKey} = ${rawVal}` : t('message.bubu.alerts.group.tagEmpty', { key: gKey });
		}
		const bucketKey = `${gKey}::${rawVal || '__empty__'}`;
		let bucket = map.get(bucketKey);
		if (!bucket) {
			bucket = {
				key: bucketKey,
				label,
				rawValue: rawVal,
				items: [],
				highestSeverity: item.severity,
				linkedCount: 0,
			};
			map.set(bucketKey, bucket);
		}
		bucket.items.push(item);
		if ((SEVERITY_RANK[item.severity] ?? 9) < (SEVERITY_RANK[bucket.highestSeverity] ?? 9)) {
			bucket.highestSeverity = item.severity;
		}
		if (item.incident) bucket.linkedCount += 1;
	}
	return Array.from(map.values()).sort((a, b) => {
		const sevDiff = (SEVERITY_RANK[a.highestSeverity] ?? 9) - (SEVERITY_RANK[b.highestSeverity] ?? 9);
		if (sevDiff !== 0) return sevDiff;
		return b.items.length - a.items.length;
	});
}

export function useAlertFormatters(deps: {
	t: (key: string, params?: Record<string, any>) => string;
	tagMeta: Ref<Record<string, TagMetaItem>>;
}) {
	const { t, tagMeta } = deps;

	function getHandlingStatusLabel(status?: string | null): string {
		if (!status) return '';
		const key = HANDLING_STATUS_KEYS[status];
		return key ? t(key) : handlingStatusLabel(status);
	}

	function getActionDialogTitle(action: string): string {
		const key = ACTION_DIALOG_TITLE_KEYS[action];
		return key ? t(key) : t('message.bubu.alerts.handleDialog.defaultTitle');
	}

	function getActionTypeLabel(actionType?: string | null): string {
		if (!actionType) return t('message.bubu.alerts.actionTypes.default');
		const key = ACTION_TYPE_KEYS[actionType];
		return key ? t(key) : actionType;
	}

	function getInhibitedSourceTooltip(alert: AlertItem): string {
		const baseTitle = alert.inhibited_by_alert_title || t('message.bubu.alerts.detail.inhibitedSourceFallback');
		if (alert.inhibited_by_alert_last_fired_at) {
			return t('message.bubu.alerts.detail.inhibitedSourceWithTime', {
				title: baseTitle,
				time: alert.inhibited_by_alert_last_fired_at,
			});
		}
		return baseTitle;
	}

	function resolveTagMeta(key: string, val?: string): TagMetaItem | null {
		if (val !== undefined && tagMeta.value[`${key}:${val}`]) {
			return tagMeta.value[`${key}:${val}`];
		}
		return tagMeta.value[key] || null;
	}

	function resolveTagStyle(color?: string) {
		if (!color) return undefined;
		return {
			borderColor: color,
			color,
			backgroundColor: `${color}14`,
		};
	}

	function formatFilterLabel(lv: string): string {
		const meta = tagMeta.value[lv];
		if (meta?.display_name) return `${meta.display_name} (${lv})`;
		return lv;
	}

	return {
		getHandlingStatusLabel,
		getActionDialogTitle,
		getActionTypeLabel,
		getInhibitedSourceTooltip,
		resolveTagMeta,
		resolveTagStyle,
		formatFilterLabel,
	};
}
