import bubuClient from './client';
import type { PaginatedResponse } from './workspace';
import { getBaseURL } from '/@/utils/baseUrl';

export interface AnalyticsOverview {
	days: number;
	raw_events_total: number;
	total_signals: number;
	alerts_total: number;
	total_triggers: number;
	silenced_alerts: number;
	inhibited_alerts: number;
	incidents_total: number;
	open_incidents: number;
	resolved_incidents: number;
	noise_reduction_rate: number;
	dedup_rate: number;
	avg_mtta_seconds: number | null;
	p95_mtta_seconds: number | null;
	avg_mttr_seconds: number | null;
	p95_mttr_seconds: number | null;
	severity_distribution: Record<'P0' | 'P1' | 'P2' | 'P3' | 'P4', number>;
	notification_total: number;
	notification_success_rate: number;
}

export interface AnalyticsTrendPoint {
	date: string;
	raw_events: number;
	alerts: number;
	incidents: number;
	resolved_incidents: number;
	avg_mtta_seconds: number | null;
	avg_mttr_seconds: number | null;
}

export interface AnalyticsTopNoise {
	days: number;
	top_titles: Array<{ title: string; severity: string; alert_count: number; total_triggers: number }>;
	top_hosts: Array<{ host: string; alert_count: number; total_triggers: number }>;
	top_integrations: Array<{
		integration_id: number;
		name: string;
		adapter_type: string;
		alert_count: number;
		total_triggers: number;
	}>;
}

export interface AnalyticsPerformanceItem {
	team_id?: number | null;
	user_id?: number | null;
	name: string;
	username?: string;
	incidents: number;
	resolved: number;
	avg_mtta_seconds: number | null;
	avg_mttr_seconds: number | null;
}

export interface SlaSeverityTarget {
	mtta_seconds: number | null;
	mttr_seconds: number | null;
}

export interface WorkspaceSlaConfigItem {
	id: number | null;
	workspace: number;
	enabled: boolean;
	targets_json: Record<string, SlaSeverityTarget>;
	updated_at: string | null;
}

export interface SlaSeverityMetricRow {
	severity: 'P0' | 'P1' | 'P2' | 'P3' | 'P4';
	mtta_target_seconds: number | null;
	mttr_target_seconds: number | null;
	incident_count: number;
	mtta_measured: number;
	mtta_met: number;
	mtta_breached: number;
	mtta_rate: number | null;
	mtta_health: 'green' | 'amber' | 'red' | 'unconfigured';
	mttr_measured: number;
	mttr_met: number;
	mttr_breached: number;
	mttr_rate: number | null;
	mttr_health: 'green' | 'amber' | 'red' | 'unconfigured';
}

export interface SlaLeaderboardRow {
	name: string;
	incident_count: number;
	mtta_measured: number;
	mtta_met: number;
	mtta_rate: number | null;
	mttr_measured: number;
	mttr_met: number;
	mttr_rate: number | null;
	breached_total: number;
	health: 'green' | 'amber' | 'red' | 'unconfigured';
}

export interface SlaMetricsResponse {
	workspace_id: number;
	days: number;
	enabled: boolean;
	targets: Record<string, SlaSeverityTarget>;
	overall: {
		incident_count: number;
		mtta_measured: number;
		mtta_met: number;
		mtta_breached: number;
		mtta_rate: number | null;
		mtta_health: 'green' | 'amber' | 'red' | 'unconfigured';
		mttr_measured: number;
		mttr_met: number;
		mttr_breached: number;
		mttr_rate: number | null;
		mttr_health: 'green' | 'amber' | 'red' | 'unconfigured';
	};
	by_severity: SlaSeverityMetricRow[];
	by_team: SlaLeaderboardRow[];
	by_service: SlaLeaderboardRow[];
}

export interface GovernanceReportSubscriptionItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	period: 'weekly' | 'monthly';
	schedule_day: number;
	schedule_hour: number;
	retry_grace_hours: number;
	timezone_name: string;
	channel: number | null;
	channel_name: string;
	channel_type: string;
	include_sla: boolean;
	include_noise_top: boolean;
	include_open_postmortem_actions: boolean;
	is_active: boolean;
	last_sent_at: string | null;
	last_status: string;
	last_error: string;
	created_at: string;
	updated_at: string;
}

export interface GovernanceReportRunItem {
	id: number;
	workspace: number;
	subscription: number | null;
	subscription_name: string;
	period: 'weekly' | 'monthly';
	days: number;
	channel_name: string;
	status: string;
	error_msg: string;
	summary_json: Record<string, any>;
	markdown_body?: string;
	triggered_by: number | null;
	triggered_by_name: string;
	created_at: string;
}

export const analyticsApi = {
	overview(days = 30): Promise<AnalyticsOverview> {
		return bubuClient.get('/api/v1/analytics/overview/', { params: { days } });
	},
	trend(days = 30): Promise<{ days: number; series: AnalyticsTrendPoint[] }> {
		return bubuClient.get('/api/v1/analytics/trend/', { params: { days } });
	},
	topNoise(days = 30, limit = 10): Promise<AnalyticsTopNoise> {
		return bubuClient.get('/api/v1/analytics/top-noise/', { params: { days, limit } });
	},
	teamPerformance(days = 30): Promise<{
		days: number;
		teams: AnalyticsPerformanceItem[];
		responders: AnalyticsPerformanceItem[];
	}> {
		return bubuClient.get('/api/v1/analytics/team-performance/', { params: { days } });
	},
	exportTeamPerformanceCsv(days = 30): Promise<Blob> {
		return bubuClient.get('/api/v1/analytics/team-performance/', {
			params: { days, export: 'csv' },
			responseType: 'blob',
		});
	},
	runCleanup(data: {
		raw_event_days?: number;
		notification_log_days?: number;
		closed_alert_days?: number;
		dry_run?: boolean;
	}): Promise<{
		dry_run?: boolean;
		raw_events_deleted: number;
		notification_logs_deleted: number;
		closed_alerts_deleted: number;
		raw_events_candidates?: number;
		notification_logs_candidates?: number;
		closed_alerts_candidates?: number;
		cutoffs?: {
			raw_events_before: string | null;
			notification_logs_before: string | null;
			closed_alerts_before: string | null;
		};
	}> {
		return bubuClient.post('/api/v1/analytics/cleanup/', data);
	},
	getExportUrl(days = 30): string {
		return getBaseURL(`/api/v1/analytics/team-performance/?days=${days}&export=csv`);
	},
	getSlaConfig(): Promise<WorkspaceSlaConfigItem> {
		return bubuClient.get('/api/v1/analytics/sla-config/');
	},
	saveSlaConfig(data: { enabled: boolean; targets_json: Record<string, SlaSeverityTarget> }): Promise<WorkspaceSlaConfigItem> {
		return bubuClient.put('/api/v1/analytics/sla-config/', data);
	},
	getSlaMetrics(days = 30): Promise<SlaMetricsResponse> {
		return bubuClient.get('/api/v1/analytics/sla-metrics/', { params: { days } });
	},
	exportSlaCsv(days = 30): Promise<Blob> {
		return bubuClient.get('/api/v1/analytics/sla-export/', {
			params: { days },
			responseType: 'blob',
		});
	},
	listReportSubscriptions(params?: Record<string, any>): Promise<PaginatedResponse<GovernanceReportSubscriptionItem>> {
		return bubuClient.get('/api/v1/analytics/report-subscriptions/', { params });
	},
	createReportSubscription(data: Partial<GovernanceReportSubscriptionItem>): Promise<GovernanceReportSubscriptionItem> {
		return bubuClient.post('/api/v1/analytics/report-subscriptions/', data);
	},
	updateReportSubscription(
		id: number,
		data: Partial<GovernanceReportSubscriptionItem>
	): Promise<GovernanceReportSubscriptionItem> {
		return bubuClient.patch(`/api/v1/analytics/report-subscriptions/${id}/`, data);
	},
	removeReportSubscription(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/analytics/report-subscriptions/${id}/`);
	},
	previewReportSubscription(id: number): Promise<{ markdown: string; summary: Record<string, any>; days: number }> {
		return bubuClient.post(`/api/v1/analytics/report-subscriptions/${id}/preview/`);
	},
	sendReportSubscriptionNow(id: number): Promise<GovernanceReportRunItem> {
		return bubuClient.post(`/api/v1/analytics/report-subscriptions/${id}/send-now/`);
	},
	instantReportPreview(period: 'weekly' | 'monthly' = 'weekly'): Promise<{
		markdown: string;
		summary: Record<string, any>;
		days: number;
	}> {
		return bubuClient.get('/api/v1/analytics/report-subscriptions/instant-preview/', { params: { period } });
	},
	listReportRuns(params?: Record<string, any>): Promise<PaginatedResponse<GovernanceReportRunItem>> {
		return bubuClient.get('/api/v1/analytics/report-runs/', { params });
	},
	getReportRun(id: number): Promise<GovernanceReportRunItem> {
		return bubuClient.get(`/api/v1/analytics/report-runs/${id}/`);
	},
};
