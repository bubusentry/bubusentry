import bubuClient from './client';

export type PipelineSimulateMode = 'integration_payload' | 'alert' | 'normalized_event';

export interface PipelineSimulateRequest {
	mode: PipelineSimulateMode;
	integration_id?: number;
	payload?: Record<string, any> | any[];
	headers?: Record<string, string>;
	mapping_config_override?: Record<string, any>;
	alert_id?: number;
	normalized_event?: {
		title: string;
		description?: string;
		severity?: string;
		status?: string;
		host?: string;
		labels?: Record<string, string>;
		dedup_key?: string;
		fingerprint?: string;
	};
	allow_http_enrichment?: boolean;
	re_run_enrichment?: boolean;
}

export interface SimulatedChannelResult {
	channel_id: number;
	channel_name: string;
	channel_type: string;
	is_active: boolean;
	will_deliver: boolean;
	allowed_recipients: string[];
	skipped_by_preferences: Array<{ user: string; reason: string }>;
	missing_external_identities: string[];
	identity_provider?: string;
	skip_reason: string;
}

export interface SimulatedCardPreview {
	is_existing_incident: boolean;
	preview_channel_id?: number | null;
	preview_channel_name?: string;
	incident_no: string;
	title: string;
	severity: string;
	status: string;
	status_display: string;
	alert_count: number;
	assignee_name: string;
	team_name: string;
	cmdb_summary: Record<string, string>;
	recent_change: {
		change_id: number;
		title: string;
		service: string;
		env: string;
		version: string;
		operator: string;
		occurred_at: string;
	} | null;
	ai_summary: {
		run_id: number;
		summary_lines: string[];
		verified_citations: number;
		total_citations: number;
	} | null;
	warroom: {
		warroom_id: number;
		chat_name: string;
		platform: string;
		status: string;
	} | null;
	allowed_actions: Array<{
		action_type: string;
		label: string;
		style: string;
		read_only: boolean;
	}>;
	change_window_minutes?: number;
}

export interface SimulatedEventResult {
	index: number;
	verdict: string;
	normalized: Record<string, any>;
	stage_1_normalize: {
		executed: boolean;
		adapter_type?: string;
		from_alert_id?: number;
		title: string;
		severity: string;
		status: string;
		host: string;
		dedup_key: string;
		fingerprint: string;
		regex_matches: Array<Record<string, any>>;
		warnings: string[];
	};
	stage_2_enrichment: {
		executed: boolean;
		allow_http_enrichment: boolean;
		labels_before: Record<string, string>;
		labels_after: Record<string, string>;
		diff_added_or_updated: Record<string, string>;
		diff_removed: string[];
		source_traces: Array<Record<string, any>>;
		tag_rules: Array<Record<string, any>>;
	};
	stage_3_noise_reduction: {
		outcome: 'passed' | 'dropped' | 'silenced' | 'inhibited';
		blocked_routing: boolean;
		drop_match: { rule_id: number; name: string; description?: string } | null;
		silence_match: { rule_id: number; name: string; mode?: string; reason?: string } | null;
		inhibit_match: { rule_id: number; name: string; source_alert_id: number; source_alert_title: string } | null;
		reason: string;
	};
	stage_4_routing: Record<string, any> | null;
	stage_5_oncall: {
		evaluated: boolean;
		reason?: string;
		target_type?: string;
		escalation_policy?: string;
		escalation_policy_active?: boolean | null;
		target_schedule?: string;
		primary_assignee: string;
		team: string;
		recipients: Array<{ id: number; name: string }>;
		channels: SimulatedChannelResult[];
		deliverable_channel_count: number;
		warnings: string[];
	};
	stage_6_card_preview: SimulatedCardPreview | null;
	warnings: string[];
}

export interface PipelineSimulateResponse {
	dry_run: boolean;
	persisted: boolean;
	workspace_id: number;
	simulated_at: string;
	duration_ms: number;
	allow_http_enrichment: boolean;
	truncated_count: number;
	source: Record<string, any>;
	event_count: number;
	events: SimulatedEventResult[];
}

export type ConfigHealthDomain = 'routing' | 'oncall' | 'notifications' | 'integrations';
export type ConfigHealthSeverity = 'critical' | 'warning';

export interface ConfigHealthIssue {
	id: string;
	check: string;
	domain: ConfigHealthDomain;
	severity: ConfigHealthSeverity;
	code: string;
	resource_type: string;
	resource_id: number;
	resource_name: string;
	route_path: string;
	route_query: Record<string, string>;
	details: Record<string, any>;
	message: string;
}

export interface ConfigHealthDomainCounts {
	critical: number;
	warning: number;
	total: number;
}

export interface ConfigHealthResponse {
	workspace_id: number;
	filtered_domain: ConfigHealthDomain | null;
	checked_at: string;
	duration_ms: number;
	healthy: boolean;
	summary: {
		critical: number;
		warning: number;
		total: number;
		by_domain: Record<ConfigHealthDomain, ConfigHealthDomainCounts>;
	};
	checks: Record<string, { checked: number; critical: number; warning: number }>;
	issues: ConfigHealthIssue[];
}

export const pipelineApi = {
	simulate(data: PipelineSimulateRequest) {
		return bubuClient.post<any, PipelineSimulateResponse>('/api/v1/pipeline/simulate/', data, {
			timeout: 30000,
		});
	},
	configHealth(domain?: ConfigHealthDomain) {
		return bubuClient.get<any, ConfigHealthResponse>('/api/v1/pipeline/config-health/', {
			params: domain ? { domain } : undefined,
			timeout: 20000,
		});
	},
};
