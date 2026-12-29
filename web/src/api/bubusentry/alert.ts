import bubuClient from './client';
import type { PaginatedResponse } from './workspace';

export type AlertSeverity = 'P0' | 'P1' | 'P2' | 'P3' | 'P4';
export type AlertSourceStatus = 'firing' | 'resolved';
export type AlertHandlingStatus = 'unhandled' | 'processing' | 'observing' | 'closed';
export type SilenceMode = 'once' | 'weekly' | 'monthly' | 'cron' | 'eternal';

export interface AlertItem {
	id: number;
	workspace: number;
	integration: number | null;
	integration_name: string;
	adapter_type: string;
	incident: number | null;
	incident_no: string;
	fingerprint: string;
	title: string;
	description: string;
	severity: AlertSeverity;
	host: string;
	external_url: string;
	status: AlertSourceStatus;
	handling_status: AlertHandlingStatus;
	handled_by: number | null;
	handled_by_name: string;
	handled_at: string | null;
	closed_at: string | null;
	closed_reason: string;
	is_silenced: boolean;
	silenced_by_rule: number | null;
	silenced_by_rule_name: string;
	is_inhibited?: boolean;
	inhibited_by_rule?: number | null;
	inhibited_by_rule_name?: string;
	inhibited_by_alert?: number | null;
	inhibited_by_alert_title?: string;
	inhibited_by_alert_last_fired_at?: string | null;
	is_flapping?: boolean;
	flapping_since?: string | null;
	labels_json: Record<string, string>;
	trigger_count: number;
	first_fired_at: string;
	last_fired_at: string;
	resolved_at: string | null;
	has_ai_diagnosis?: boolean;
	has_ai_adopted?: boolean;
	updated_at: string;
}

export interface TagMetaItem {
	tag_id: number;
	managed: boolean;
	display_name: string;
	color: string;
	category: string;
}

export interface LabelFacetItem {
	label_key: string;
	label_value: string;
	label: string;
	count: number;
	tag_id?: number | null;
	managed?: boolean;
	display_name?: string;
	color?: string;
	category?: string;
}

export interface AlertActionLogItem {
	id: number;
	actor?: number | null;
	actor_name: string;
	action_type: string;
	comment: string;
	meta: Record<string, any>;
	created_at: string;
}

export interface MatcherItem {
	key: string;
	op: '=' | '!=' | '=~' | '!~' | 'in' | 'contains';
	value: string | string[];
}

export interface SilenceWindowPreviewItem {
	start: string;
	end: string | null;
	timezone: string;
	duration_minutes?: number;
	active_now?: boolean;
	label?: string;
}

export interface SilenceRuleItem {
	id: number;
	workspace: number;
	name: string;
	matchers: MatcherItem[];
	mode: SilenceMode;
	is_maintenance: boolean;
	timezone_name: string;
	starts_at: string | null;
	ends_at: string | null;
	cron_expr: string;
	cron_duration_minutes: number;
	recurrence_days: number[];
	window_start_time: string;
	window_end_time: string;
	reason: string;
	creator: number | null;
	creator_name: string;
	is_active: boolean;
	is_currently_effective: boolean;
	silenced_alert_count?: number;
	next_windows?: SilenceWindowPreviewItem[];
	created_at: string;
	updated_at: string;
}

export interface AlertDecisionTraceStage {
	key: string;
	title: string;
	outcome: 'passed' | 'applied' | 'blocked' | 'recovered' | 'warning' | 'not_routed' | 'skipped' | 'failed' | 'neutral';
	outcome_label: string;
	evidence_status: 'recorded' | 'inferred' | 'missing';
	summary: string;
	details: Record<string, any>;
}

export interface AlertDecisionTrace {
	alert_id: number;
	fingerprint: string;
	status: string;
	handling_status: string;
	has_incident: boolean;
	incident_id: number | null;
	incident_no: string;
	no_incident_reason: string;
	no_notification_reason: string;
	re_routed_after_recovery: boolean;
	re_routed_reasons: string[];
	stages: AlertDecisionTraceStage[];
}

export const alertApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<AlertItem>> {
		return bubuClient.get('/api/v1/alerts/', {
			params,
			paramsSerializer: {
				indexes: null,
			},
		});
	},
	labelFacets(params?: Record<string, any>): Promise<{
		summary: { total: number; p0: number; p1: number; unhandled: number; silenced?: number };
		facets: LabelFacetItem[];
		tag_meta?: Record<string, TagMetaItem>;
	}> {
		return bubuClient.get('/api/v1/alerts/label-facets/', { params });
	},
	handle(
		id: number,
		data: { action: 'process' | 'observe' | 'ignore' | 'close' | 'reopen'; comment?: string }
	): Promise<AlertItem> {
		return bubuClient.post(`/api/v1/alerts/${id}/handle/`, data);
	},
	batchHandle(data: {
		alert_ids: number[];
		action: 'process' | 'observe' | 'ignore' | 'close' | 'reopen';
		comment?: string;
	}): Promise<{
		updated_count: number;
		alert_ids: number[];
		action: string;
		handling_status: AlertHandlingStatus;
		alerts: AlertItem[];
	}> {
		return bubuClient.post('/api/v1/alerts/batch-handle/', data);
	},
	batchClose(data: {
		alert_ids?: number[];
		integration_ids?: number[];
		host?: string;
		title?: string;
		severity?: string;
		labels?: string[];
		starts_from?: string;
		ends_at?: string;
		time_field?: 'last_fired_at' | 'first_fired_at';
		comment?: string;
	}): Promise<{ closed_count: number; alert_ids: number[] }> {
		return bubuClient.post('/api/v1/alerts/batch-close/', data);
	},
	addLabels(id: number, labels: Record<string, string>): Promise<AlertItem> {
		return bubuClient.post(`/api/v1/alerts/${id}/labels/`, { labels });
	},
	removeLabels(id: number, keys: string[]): Promise<AlertItem> {
		return bubuClient.delete(`/api/v1/alerts/${id}/labels/`, { data: { keys } });
	},
	rawEvents(id: number, params?: Record<string, any>) {
		return bubuClient.get(`/api/v1/alerts/${id}/raw-events/`, { params });
	},
	actionLogs(id: number, params?: Record<string, any>): Promise<PaginatedResponse<AlertActionLogItem>> {
		return bubuClient.get(`/api/v1/alerts/${id}/action-logs/`, { params });
	},
	updateActionLog(alertId: number, logId: number, comment: string): Promise<AlertActionLogItem> {
		return bubuClient.patch(`/api/v1/alerts/${alertId}/action-logs/${logId}/`, { comment });
	},
	decisionTrace(id: number): Promise<AlertDecisionTrace> {
		return bubuClient.get(`/api/v1/alerts/${id}/decision-trace/`);
	},
};

export const silenceApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<SilenceRuleItem>> {
		return bubuClient.get('/api/v1/silences/', { params });
	},
	create(data: Partial<SilenceRuleItem> & { apply_existing?: boolean }): Promise<SilenceRuleItem> {
		return bubuClient.post('/api/v1/silences/', data);
	},
	update(id: number, data: Partial<SilenceRuleItem>): Promise<SilenceRuleItem> {
		return bubuClient.patch(`/api/v1/silences/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/silences/${id}/`);
	},
	previewWindows(data: Record<string, any>): Promise<{ windows: SilenceWindowPreviewItem[]; count: number }> {
		return bubuClient.post('/api/v1/silences/preview-windows/', data);
	},
};

export interface InhibitRuleItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	priority: number;
	source_matchers: MatcherItem[];
	target_matchers: MatcherItem[];
	equal_labels: string[];
	source_max_age_minutes: number;
	is_active: boolean;
	created_at: string;
	updated_at: string;
}

export const inhibitApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<InhibitRuleItem>> {
		return bubuClient.get('/api/v1/inhibits/', { params });
	},
	create(data: Partial<InhibitRuleItem>): Promise<InhibitRuleItem> {
		return bubuClient.post('/api/v1/inhibits/', data);
	},
	update(id: number, data: Partial<InhibitRuleItem>): Promise<InhibitRuleItem> {
		return bubuClient.patch(`/api/v1/inhibits/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/inhibits/${id}/`);
	},
};

export interface DropRuleItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	priority: number;
	matchers: MatcherItem[];
	is_active: boolean;
	dropped_count: number;
	last_dropped_at: string | null;
	created_at: string;
	updated_at: string;
}

export const dropRuleApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<DropRuleItem>> {
		return bubuClient.get('/api/v1/drop-rules/', { params });
	},
	create(data: Partial<DropRuleItem>): Promise<DropRuleItem> {
		return bubuClient.post('/api/v1/drop-rules/', data);
	},
	update(id: number, data: Partial<DropRuleItem>): Promise<DropRuleItem> {
		return bubuClient.patch(`/api/v1/drop-rules/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/drop-rules/${id}/`);
	},
};

export type HeartbeatStatus = 'pending' | 'alive' | 'firing' | 'paused';

export interface HeartbeatMonitorItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	heartbeat_key: string;
	require_token: boolean;
	token_preview: string;
	ping_url: string;
	interval_seconds: number;
	grace_seconds: number;
	alert_on_never_pinged: boolean;
	alert_title: string;
	alert_severity: AlertSeverity;
	labels_json: Record<string, string>;
	status: HeartbeatStatus;
	is_active: boolean;
	last_ping_at: string | null;
	last_ping_ip: string;
	last_ping_payload: Record<string, any>;
	ping_count: number;
	next_deadline_at: string | null;
	active_alert: number | null;
	active_alert_title: string;
	created_by: number | null;
	created_by_name: string;
	created_at: string;
	updated_at: string;
	initial_token?: string;
}

export const heartbeatApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<HeartbeatMonitorItem>> {
		return bubuClient.get('/api/v1/heartbeats/', { params });
	},
	create(data: Partial<HeartbeatMonitorItem>): Promise<HeartbeatMonitorItem> {
		return bubuClient.post('/api/v1/heartbeats/', data);
	},
	update(id: number, data: Partial<HeartbeatMonitorItem>): Promise<HeartbeatMonitorItem> {
		return bubuClient.patch(`/api/v1/heartbeats/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/heartbeats/${id}/`);
	},
	revealToken(id: number): Promise<{ heartbeat_id: number; token: string; token_preview: string }> {
		return bubuClient.get(`/api/v1/heartbeats/${id}/reveal-token/`);
	},
	rotateToken(id: number): Promise<{ heartbeat_id: number; token: string; token_preview: string }> {
		return bubuClient.post(`/api/v1/heartbeats/${id}/rotate-token/`);
	},
	pingTest(id: number): Promise<Record<string, any>> {
		return bubuClient.post(`/api/v1/heartbeats/${id}/ping-test/`);
	},
	checkNow(): Promise<{ ok: boolean; checked: number; fired: number; details: any[] }> {
		return bubuClient.post('/api/v1/heartbeats/check-now/');
	},
};
