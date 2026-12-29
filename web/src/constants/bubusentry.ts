/**
 * Canonical BubuSentry severity palette, labels & shared enums (FE-P2-6).
 * Single source of truth across Alerts, Incidents, Postmortems, Analytics & Dry-Run UI.
 */

export type AlertSeverity = 'P0' | 'P1' | 'P2' | 'P3' | 'P4';

export const SEVERITY_LEVELS: readonly AlertSeverity[] = ['P0', 'P1', 'P2', 'P3', 'P4'] as const;

export interface SeverityMeta {
	code: AlertSeverity;
	label: string;
	shortLabel: string;
	color: string;
	bg: string;
	border: string;
}

export const SEVERITY_META: Record<AlertSeverity, SeverityMeta> = {
	P0: {
		code: 'P0',
		label: 'P0 灾难',
		shortLabel: '灾难',
		color: '#DC2626',
		bg: '#FEF2F2',
		border: '#FECACA',
	},
	P1: {
		code: 'P1',
		label: 'P1 严重',
		shortLabel: '严重',
		color: '#EA580C',
		bg: '#FFF7ED',
		border: '#FED7AA',
	},
	P2: {
		code: 'P2',
		label: 'P2 警告',
		shortLabel: '警告',
		color: '#D97706',
		bg: '#FFFBEB',
		border: '#FDE68A',
	},
	P3: {
		code: 'P3',
		label: 'P3 提示',
		shortLabel: '提示',
		color: '#2563EB',
		bg: '#EFF6FF',
		border: '#BFDBFE',
	},
	P4: {
		code: 'P4',
		label: 'P4 信息',
		shortLabel: '信息',
		color: '#64748B',
		bg: '#F8FAFC',
		border: '#E2E8F0',
	},
};

export const SEVERITY_COLORS: Record<AlertSeverity, string> = {
	P0: SEVERITY_META.P0.color,
	P1: SEVERITY_META.P1.color,
	P2: SEVERITY_META.P2.color,
	P3: SEVERITY_META.P3.color,
	P4: SEVERITY_META.P4.color,
};

export function getSeverityMeta(sev?: string | null): SeverityMeta {
	const key = String(sev || 'P2').toUpperCase() as AlertSeverity;
	return SEVERITY_META[key] || SEVERITY_META.P2;
}

export function getSeverityColor(sev?: string | null): string {
	return getSeverityMeta(sev).color;
}
