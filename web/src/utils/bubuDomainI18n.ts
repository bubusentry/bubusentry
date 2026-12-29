import { i18n } from '/@/i18n/index';

/**
 * Translate a BubuSentry message key (`bubu.<subkey>`) without triggering TS2589.
 * Centralizes shared domain enums/statuses/actions so views never repeat `isEn ? ... : ...` ternaries.
 */
export function tBubu(subKey: string, params?: Record<string, unknown>): string {
	const fullKey = subKey.startsWith('message.') ? subKey : `message.bubu.${subKey}`;
	return params ? String((i18n.global as any).t(fullKey, params)) : String((i18n.global as any).t(fullKey));
}

function lookupDomainEnum(group: string, rawCode: string | null | undefined, fallback = ''): string {
	const code = String(rawCode || '').trim().toLowerCase();
	if (!code) return fallback;
	const fullKey = `message.bubu.domain.${group}.${code}`;
	const translated = String((i18n.global as any).t(fullKey));
	return translated && translated !== fullKey ? translated : fallback || String(rawCode);
}

export function alertStatusLabel(status?: string | null): string {
	return lookupDomainEnum('alertStatus', status, status || '');
}

export function handlingStatusLabel(status?: string | null): string {
	return lookupDomainEnum('handlingStatus', status, status || '');
}

export function incidentStatusLabel(status?: string | null): string {
	return lookupDomainEnum('incidentStatus', status, status || '');
}

export function deliveryStatusLabel(status?: string | null): string {
	return lookupDomainEnum('deliveryStatus', status, status || '');
}

export function severityLabel(severity?: string | null): string {
	const sev = String(severity || '').trim().toUpperCase();
	if (!sev) return '';
	const fullKey = `message.bubu.domain.severity.${sev}`;
	const translated = String((i18n.global as any).t(fullKey));
	return translated && translated !== fullKey ? translated : sev;
}

export function weekdayLabel(dayIndex: number): string {
	const keys = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];
	const k = keys[((dayIndex % 7) + 7) % 7];
	return tBubu(`domain.time.${k}`);
}
