import bubuClient from './client';
import type { PaginatedResponse } from './workspace';

export type ChangeEventType = 'deploy' | 'config' | 'infra' | 'db' | 'rollback' | 'feature_flag' | 'other';
export type ChangeEventStatus = 'in_progress' | 'succeeded' | 'failed' | 'rolled_back';

export interface ChangeEventItem {
	id: number;
	workspace: number;
	external_id: string;
	title: string;
	summary: string;
	change_type: ChangeEventType;
	change_type_label: string;
	status: ChangeEventStatus;
	status_label: string;
	source: string;
	service: string;
	env: string;
	version: string;
	commit_sha: string;
	operator: string;
	external_url: string;
	labels_json: Record<string, string>;
	occurred_at: string;
	created_by: number | null;
	created_by_name: string;
	created_at: string;
	updated_at: string;
}

export interface CorrelatedChangeItem extends ChangeEventItem {
	delta_minutes: number;
	delta_label: string;
	match_level: 'high' | 'medium' | 'window_only';
	matched_keys: string[];
	relevance_score: number;
}

export interface CorrelatedChangesResponse {
	window_before_minutes: number;
	window_after_minutes: number;
	match_keys: string[];
	total: number;
	results: CorrelatedChangeItem[];
}

export interface SimilarIncidentPostmortemPreview {
	id: number;
	title: string;
	status: string;
	root_cause_category: string;
	root_cause: string;
	resolution_steps: string;
}

export interface SimilarIncidentItem {
	id: number;
	incident_no: string;
	title: string;
	severity: 'P0' | 'P1' | 'P2' | 'P3' | 'P4';
	status: string;
	team_name: string;
	assignee_name: string;
	alert_count: number;
	triggered_at: string;
	resolved_at: string | null;
	mtta_seconds: number | null;
	mttr_seconds: number | null;
	labels_json: Record<string, string>;
	score: number;
	matched_labels: string[];
	reasons: string[];
	resolution_note: string;
	postmortem: SimilarIncidentPostmortemPreview | null;
}

export interface SimilarIncidentsResponse {
	lookback_days: number;
	min_score: number;
	total: number;
	results: SimilarIncidentItem[];
}

export interface AiAnalyzeResponse {
	mode: 'triage' | 'postmortem_draft';
	model: string;
	provider_name: string;
	latency_ms: number;
	usage: Record<string, any>;
	content: string;
	context_stats: {
		alerts_count: number;
		correlated_changes_count: number;
		similar_incidents_count: number;
	};
}

export type PostmortemStatus = 'draft' | 'in_review' | 'published';
export type ActionItemPriority = 'P0' | 'P1' | 'P2' | 'P3';
export type ActionItemStatus = 'open' | 'in_progress' | 'done' | 'wont_fix';

export interface PostmortemTimelineRow {
	time: string;
	actor: string;
	event: string;
	note: string;
}

export interface PostmortemItem {
	id: number;
	workspace: number;
	incident: number;
	incident_no: string;
	incident_title: string;
	incident_status: string;
	incident_triggered_at: string | null;
	incident_resolved_at: string | null;
	incident_mtta_seconds: number | null;
	incident_mttr_seconds: number | null;
	incident_alert_count: number;
	title: string;
	status: PostmortemStatus;
	status_label: string;
	severity: 'P0' | 'P1' | 'P2' | 'P3' | 'P4';
	root_cause_category: string;
	impact_summary: string;
	trigger_and_detection: string;
	root_cause: string;
	resolution_steps: string;
	lessons_learned: string;
	timeline_snapshot: PostmortemTimelineRow[];
	related_change_ids: number[];
	related_changes: Array<{
		id: number;
		title: string;
		change_type: string;
		change_type_label: string;
		service: string;
		env: string;
		version: string;
		operator: string;
		occurred_at: string;
	}>;
	owner: number | null;
	owner_name: string;
	action_items_summary: {
		total: number;
		done: number;
		open: number;
		overdue: number;
	};
	published_at: string | null;
	created_at: string;
	updated_at: string;
}

export interface SimpleUserRef {
	id: number;
	username: string;
	name: string;
}

export interface PostmortemActionItem {
	id: number;
	workspace: number;
	postmortem: number;
	postmortem_title: string;
	incident_id: number;
	incident_no: string;
	title: string;
	description: string;
	category: string;
	priority: ActionItemPriority;
	priority_label: string;
	status: ActionItemStatus;
	status_label: string;
	assignee: number | null;
	assignee_name: string;
	assignee_team?: number | null;
	assignee_team_name?: string;
	assignee_dept?: number | null;
	assignee_dept_name?: string;
	assignee_display?: string;
	due_date: string | null;
	is_overdue: boolean;
	escalation_chain?: number[];
	escalation_chain_users?: SimpleUserRef[];
	effective_escalation_chain_users?: SimpleUserRef[];
	last_reminded_at?: string | null;
	remind_count?: number;
	current_escalation_level?: number;
	external_url: string;
	completed_at: string | null;
	created_at: string;
	updated_at: string;
}

export interface SuggestedActionItem {
	title: string;
	description: string;
	category: string;
	priority: ActionItemPriority;
	suggested_due_days: number;
	due_date: string;
}

export interface ActionOverduePolicy {
	high_priorities: string[];
	high_l2_overdue_days: number;
	high_l3_overdue_days: number;
	low_digest_interval_days: number;
	cooldown_hours: number;
	workdays_only: boolean;
}

export interface ActionItemSummary {
	total: number;
	open: number;
	in_progress: number;
	done: number;
	overdue: number;
	mine_open: number;
}

export interface WorkspaceInsightConfig {
	workspace?: number;
	change_window_before_minutes: number;
	change_window_after_minutes: number;
	change_match_keys: string[];
	similar_lookback_days: number;
	similar_match_keys: string[];
	similar_min_score: number;
	similar_max_results: number;
	ai_enabled: boolean;
	ai_provider_name: string;
	ai_base_url: string;
	ai_model: string;
	ai_api_key?: string;
	clear_ai_api_key?: boolean;
	ai_api_key_masked?: string;
	has_ai_api_key?: boolean;
	ai_configured?: boolean;
	ai_timeout_seconds: number;
	ai_temperature: number;
	ai_system_prompt: string;
	action_reminder_enabled?: boolean;
	action_reminder_channel?: number | null;
	action_reminder_channel_name?: string;
	action_reminder_template?: number | null;
	action_reminder_template_name?: string;
	action_default_escalation_chain?: number[];
	action_notify_on_assign?: boolean;
	action_remind_before_days?: number;
	action_overdue_policy?: ActionOverduePolicy;
	updated_at?: string | null;
}

export const changeEventApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<ChangeEventItem>> {
		return bubuClient.get('/api/v1/changes/', { params });
	},
	create(data: Partial<ChangeEventItem> & { upsert?: boolean }): Promise<ChangeEventItem> {
		return bubuClient.post('/api/v1/changes/', data);
	},
	update(id: number, data: Partial<ChangeEventItem>): Promise<ChangeEventItem> {
		return bubuClient.patch(`/api/v1/changes/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/changes/${id}/`);
	},
};

export const postmortemApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<PostmortemItem>> {
		return bubuClient.get('/api/v1/postmortems/', { params });
	},
	get(id: number): Promise<PostmortemItem> {
		return bubuClient.get(`/api/v1/postmortems/${id}/`);
	},
	generate(incident_id: number, refresh = false, postmortem_id?: number): Promise<PostmortemItem> {
		return bubuClient.post('/api/v1/postmortems/generate/', {
			incident_id,
			refresh,
			...(postmortem_id !== undefined ? { postmortem_id } : {}),
		});
	},
	update(id: number, data: Partial<PostmortemItem>): Promise<PostmortemItem> {
		return bubuClient.patch(`/api/v1/postmortems/${id}/`, data);
	},
	publish(id: number): Promise<PostmortemItem> {
		return bubuClient.post(`/api/v1/postmortems/${id}/publish/`);
	},
	exportMarkdown(id: number): Promise<{ filename: string; markdown: string }> {
		return bubuClient.get(`/api/v1/postmortems/${id}/export-markdown/`);
	},
	aiDraft(
		id: number,
		provider_id?: number | null
	): Promise<{ content: string; model: string; provider_name: string; source: string; run_id?: number }> {
		return bubuClient.post(
			`/api/v1/postmortems/${id}/ai-draft/`,
			{
				...(provider_id ? { provider_id } : {}),
			},
			{ timeout: 180000 }
		);
	},
	suggestActions(
		id: number,
		provider_id?: number | null
	): Promise<{
		source: 'ai' | 'heuristic';
		provider_name: string;
		model: string;
		suggestions: SuggestedActionItem[];
		warning: string;
	}> {
		return bubuClient.post(
			`/api/v1/postmortems/${id}/suggest-actions/`,
			{
				...(provider_id ? { provider_id } : {}),
			},
			{ timeout: 120000 }
		);
	},
	bulkCreateActions(
		id: number,
		items: Array<Partial<PostmortemActionItem>>
	): Promise<{ created_count: number; results: PostmortemActionItem[] }> {
		return bubuClient.post(`/api/v1/postmortems/${id}/bulk-create-actions/`, { items });
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/postmortems/${id}/`);
	},
};

export const actionItemApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<PostmortemActionItem>> {
		return bubuClient.get('/api/v1/postmortem-actions/', { params });
	},
	summary(): Promise<ActionItemSummary> {
		return bubuClient.get('/api/v1/postmortem-actions/summary/');
	},
	create(data: Partial<PostmortemActionItem>): Promise<PostmortemActionItem> {
		return bubuClient.post('/api/v1/postmortem-actions/', data);
	},
	update(id: number, data: Partial<PostmortemActionItem>): Promise<PostmortemActionItem> {
		return bubuClient.patch(`/api/v1/postmortem-actions/${id}/`, data);
	},
	remindNow(
		id: number,
		data?: { escalation_level?: number; note?: string }
	): Promise<{ item: PostmortemActionItem; dispatch: any }> {
		return bubuClient.post(`/api/v1/postmortem-actions/${id}/remind-now/`, data || {});
	},
	runReminders(): Promise<{ checked: number; sent: number; workday: boolean; details: any[] }> {
		return bubuClient.post('/api/v1/postmortem-actions/run-reminders/');
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/postmortem-actions/${id}/`);
	},
};

export const insightApi = {
	correlatedChanges(incidentId: number, params?: Record<string, any>): Promise<CorrelatedChangesResponse> {
		return bubuClient.get(`/api/v1/incidents/${incidentId}/correlated-changes/`, { params });
	},
	similarIncidents(incidentId: number, params?: Record<string, any>): Promise<SimilarIncidentsResponse> {
		return bubuClient.get(`/api/v1/incidents/${incidentId}/similar/`, { params });
	},
	aiAnalyze(incidentId: number, mode: 'triage' | 'postmortem_draft' = 'triage'): Promise<AiAnalyzeResponse> {
		return bubuClient.post(`/api/v1/incidents/${incidentId}/ai-analyze/`, { mode }, { timeout: 180000 });
	},
	getConfig(): Promise<WorkspaceInsightConfig> {
		return bubuClient.get('/api/v1/incidents/insight-config/');
	},
	updateConfig(data: Partial<WorkspaceInsightConfig>): Promise<WorkspaceInsightConfig> {
		return bubuClient.patch('/api/v1/incidents/insight-config/', data);
	},
	testAi(data: {
		ai_base_url: string;
		ai_model: string;
		ai_api_key?: string;
		ai_timeout_seconds?: number;
	}): Promise<{ ok: boolean; model: string; latency_ms: number | null; reply: string; error: string }> {
		return bubuClient.post('/api/v1/incidents/insight-config/test-ai/', data, { timeout: 60000 });
	},
};
