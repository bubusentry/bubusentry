import bubuClient from './client';
import type { MatcherItem } from './alert';
import type { PaginatedResponse } from './workspace';

export type AiScenario = 'alert_triage' | 'incident_triage' | 'postmortem_draft';
export type AiTargetType = 'alert' | 'incident';
export type AiRunStatus = 'pending' | 'running' | 'succeeded' | 'failed' | 'skipped';
export type AiTriggerMode = 'manual' | 'auto_policy' | 'automation';
export type AiFeedback = '' | 'up' | 'down';

export interface AiPluginFieldSchema {
	key: string;
	label: string;
	type: 'text' | 'password' | 'select' | 'kv';
	required?: boolean;
	default?: any;
	placeholder?: string;
	options?: Array<{ label: string; value: string }>;
}

export interface AiPluginMeta {
	plugin_type: string;
	display_name: string;
	description: string;
	category: 'llm' | 'agent' | 'custom' | string;
	accent_color: string;
	version: string;
	source: string;
	config_schema: AiPluginFieldSchema[];
	sensitive_keys: string[];
}

export interface RedactionRuleItem {
	name: string;
	pattern: string;
	replacement: string;
	is_active: boolean;
}

export interface AiProviderItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	plugin_type: string;
	plugin_display_name: string;
	plugin_accent_color: string;
	plugin_category: string;
	config: Record<string, any>;
	enable_redaction: boolean;
	timeout_seconds: number;
	temperature: number;
	max_tokens: number;
	is_default: boolean;
	is_active: boolean;
	run_count: number;
	created_by_name: string;
	created_at: string;
	updated_at: string;
}

export interface WorkspaceAiSettings {
	workspace?: number;
	alert_primary_provider: number | null;
	alert_fallback_provider: number | null;
	alert_system_prompt: string;
	incident_primary_provider: number | null;
	incident_fallback_provider: number | null;
	incident_system_prompt: string;
	postmortem_primary_provider: number | null;
	postmortem_fallback_provider: number | null;
	postmortem_system_prompt: string;
	incident_title_style: string;
	auto_apply_suggested_title: boolean;
	include_raw_events: boolean;
	max_raw_event_chars: number;
	include_related_alerts: boolean;
	related_alerts_window_minutes: number;
	related_alerts_limit: number;
	related_alerts_match_keys: string[];
	include_correlated_changes: boolean;
	correlated_changes_limit: number;
	include_similar_incidents: boolean;
	similar_incidents_limit: number;
	include_runbooks: boolean;
	max_runbook_chars: number;
	redaction_rules: RedactionRuleItem[];
	auto_alert_enabled: boolean;
	auto_alert_matchers: MatcherItem[];
	auto_incident_enabled: boolean;
	auto_incident_matchers: MatcherItem[];
	auto_cooldown_minutes: number;
	auto_daily_quota: number;
	agent_mode_enabled?: boolean;
	agent_max_steps?: number;
	agent_max_duration_seconds?: number;
	agent_token_budget?: number;
	agent_enabled_builtin_tools?: string[];
	active_provider_count?: number;
	updated_at?: string | null;
}

export interface BuiltinAgentToolMeta {
	name: string;
	label: string;
	description: string;
	parameters: Record<string, any>;
}

export interface AgentToolTraceStep {
	step: number;
	tool_name: string;
	source: 'builtin' | 'mcp_http' | 'http_readonly' | 'blocked' | string;
	source_name: string;
	arguments: Record<string, any>;
	ok: boolean;
	duration_ms: number;
	result_preview: string;
	error?: string;
}

export interface AgentToolSourceItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	source_type: 'mcp_http' | 'http_readonly';
	source_type_label: string;
	endpoint_url: string;
	config: Record<string, any>;
	discovered_tools: Array<{
		name: string;
		description: string;
		inputSchema?: Record<string, any>;
		read_only_hint?: boolean;
		risk_flag?: boolean;
	}>;
	allowed_tool_names: string[];
	timeout_seconds: number;
	is_active: boolean;
	last_discovered_at: string | null;
	created_by_name: string;
	created_at: string;
	updated_at: string;
}

export interface AiEvidenceRef {
	ref_type: 'alert' | 'incident' | 'timeline' | 'change' | 'topology' | 'postmortem' | string;
	ref_id: number;
	verified: boolean;
	label: string;
	verify_reason?: string;
	route_path: string;
	route_query: Record<string, string>;
}

export interface AiEvidenceReport {
	schema_version: number;
	facts: Array<{
		summary: string;
		refs: AiEvidenceRef[];
	}>;
	inferences: Array<{ text: string }>;
	unverified_gaps: Array<{
		text: string;
		source?: 'model' | 'tool_degraded' | 'citation_guard' | 'context_gap' | string;
	}>;
	stats: {
		facts_count: number;
		inferences_count: number;
		unverified_gaps_count: number;
		total_refs: number;
		verified_refs: number;
		invalid_refs: number;
		ref_accuracy_rate: number | null;
		has_tool_failures: boolean;
		failed_tools?: string[];
	};
}

export interface AiRunDegradationInfo {
	degraded: boolean;
	severity: 'info' | 'warning' | 'error' | string;
	code: string;
	title: string;
	detail: string;
	core_chain_affected: boolean;
}

export interface AiReadinessInfo {
	ai_available: boolean;
	active_provider_count: number;
	quota_exhausted: boolean;
	today_auto_used: number;
	auto_daily_quota: number;
	degraded_code: 'ready' | 'no_provider' | 'quota_exhausted' | string;
	degraded_reason: string;
	action_hint: string;
	action_route: string;
}

export interface AiEvalDailyPoint {
	date: string;
	total: number;
	succeeded: number;
	failed: number;
	skipped: number;
	adopted: number;
	feedback_up: number;
	feedback_down: number;
	avg_latency_ms: number;
	total_tokens: number;
	verified_refs: number;
	invalid_refs: number;
}

export interface AiEvalStats {
	total: number;
	succeeded: number;
	failed: number;
	skipped?: number;
	success_rate: number;
	adopted: number;
	adoption_rate: number;
	feedback_up: number;
	feedback_down: number;
	positive_rate: number;
	agent_runs: number;
	avg_tool_steps: number;
	avg_latency_ms: number;
	total_tokens: number;
	avg_tokens: number;
	evidence_runs?: number;
	total_refs?: number;
	verified_refs?: number;
	invalid_refs?: number;
	evidence_ref_accuracy_rate?: number | null;
	degraded_runs?: number;
	by_provider: Array<{
		label: string;
		total: number;
		succeeded: number;
		adoption_rate: number;
		positive_rate: number;
		avg_latency_ms: number;
		total_tokens: number;
		evidence_ref_accuracy_rate?: number | null;
	}>;
	by_scenario: Array<{
		scenario: string;
		total: number;
		succeeded: number;
		adoption_rate: number;
		positive_rate: number;
		total_tokens: number;
	}>;
	daily_trend?: AiEvalDailyPoint[];
}

export interface RunbookItem {
	id: number;
	workspace: number;
	title: string;
	description: string;
	category: string;
	matchers: MatcherItem[];
	content_markdown: string;
	external_url: string;
	priority: number;
	is_active: boolean;
	created_by_name: string;
	updated_by_name: string;
	created_at: string;
	updated_at: string;
}

export interface AiDiagnosisRunSummary {
	total: number;
	all_total?: number;
	succeeded: number;
	failed: number;
	skipped?: number;
	adopted: number;
	feedback_up: number;
	feedback_down: number;
	by_trigger_mode?: {
		manual: number;
		auto_policy: number;
		automation: number;
	};
	today_auto_used?: number;
	auto_daily_quota?: number | null;
}

export interface AiDiagnosisRunItem {
	id: number;
	workspace: number;
	target_type: AiTargetType;
	target_type_label: string;
	alert: number | null;
	alert_title: string;
	incident: number | null;
	incident_no: string;
	incident_title: string;
	scenario: AiScenario;
	scenario_label: string;
	trigger_mode: AiTriggerMode;
	trigger_mode_label: string;
	trigger_source?: string;
	trigger_rule_id?: number | null;
	trigger_rule_name?: string;
	skip_reason?: string;
	status: AiRunStatus;
	status_label: string;
	provider: number | null;
	provider_name: string;
	plugin_type: string;
	model_name: string;
	used_fallback: boolean;
	redacted_count: number;
	context_snapshot: {
		system_prompt?: string;
		user_prompt?: string;
		structured?: Record<string, any>;
	};
	context_stats: Record<string, number>;
	suggested_title: string;
	output_markdown: string;
	evidence_report?: AiEvidenceReport | null;
	degradation_info?: AiRunDegradationInfo | null;
	edited_by?: number | null;
	edited_by_name?: string;
	edited_at?: string | null;
	usage_json: Record<string, any>;
	agent_mode?: boolean;
	tool_trace_json?: AgentToolTraceStep[];
	tool_steps_count?: number;
	latency_ms: number | null;
	error_msg: string;
	feedback: AiFeedback;
	feedback_note: string;
	adopted_at: string | null;
	created_by_name: string;
	created_at: string;
	completed_at: string | null;
}

export const aiopsApi = {
	catalog(): Promise<{
		plugins: AiPluginMeta[];
		scenarios: Array<{ code: AiScenario; label: string }>;
		builtin_agent_tools?: BuiltinAgentToolMeta[];
		default_redaction_rules: RedactionRuleItem[];
		default_incident_title_style?: string;
	}> {
		return bubuClient.get('/api/v1/aiops/catalog/');
	},
	// Providers
	listProviders(params?: Record<string, any>): Promise<PaginatedResponse<AiProviderItem>> {
		return bubuClient.get('/api/v1/aiops/providers/', { params });
	},
	createProvider(data: Partial<AiProviderItem>): Promise<AiProviderItem> {
		return bubuClient.post('/api/v1/aiops/providers/', data);
	},
	updateProvider(id: number, data: Partial<AiProviderItem>): Promise<AiProviderItem> {
		return bubuClient.patch(`/api/v1/aiops/providers/${id}/`, data);
	},
	removeProvider(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/aiops/providers/${id}/`);
	},
	testProvider(id: number): Promise<{ ok: boolean; model: string; latency_ms: number | null; reply: string; error: string }> {
		return bubuClient.post(`/api/v1/aiops/providers/${id}/test/`);
	},
	// Settings
	getSettings(): Promise<WorkspaceAiSettings> {
		return bubuClient.get('/api/v1/aiops/settings/');
	},
	updateSettings(data: Partial<WorkspaceAiSettings>): Promise<WorkspaceAiSettings> {
		return bubuClient.patch('/api/v1/aiops/settings/', data);
	},
	// Runbooks
	listRunbooks(params?: Record<string, any>): Promise<PaginatedResponse<RunbookItem>> {
		return bubuClient.get('/api/v1/aiops/runbooks/', { params });
	},
	createRunbook(data: Partial<RunbookItem>): Promise<RunbookItem> {
		return bubuClient.post('/api/v1/aiops/runbooks/', data);
	},
	updateRunbook(id: number, data: Partial<RunbookItem>): Promise<RunbookItem> {
		return bubuClient.patch(`/api/v1/aiops/runbooks/${id}/`, data);
	},
	removeRunbook(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/aiops/runbooks/${id}/`);
	},
	runbooksForTarget(target_type: AiTargetType, target_id: number): Promise<{ results: RunbookItem[] }> {
		return bubuClient.get('/api/v1/aiops/runbooks/for-target/', { params: { target_type, target_id } });
	},
	// Persistent Diagnosis Runs
	listRuns(params?: Record<string, any>): Promise<PaginatedResponse<AiDiagnosisRunItem>> {
		return bubuClient.get('/api/v1/aiops/runs/', { params });
	},
	runsSummary(): Promise<AiDiagnosisRunSummary> {
		return bubuClient.get('/api/v1/aiops/runs/summary/');
	},
	readiness(): Promise<AiReadinessInfo> {
		return bubuClient.get('/api/v1/aiops/runs/readiness/');
	},
	triggerRun(data: {
		target_type: AiTargetType;
		target_id: number;
		scenario?: AiScenario;
		provider_id?: number | null;
		async_mode?: boolean;
	}): Promise<AiDiagnosisRunItem> {
		return bubuClient.post('/api/v1/aiops/runs/run/', data, { timeout: 180000 });
	},
	submitFeedback(id: number, feedback: AiFeedback, feedback_note = ''): Promise<AiDiagnosisRunItem> {
		return bubuClient.post(`/api/v1/aiops/runs/${id}/feedback/`, { feedback, feedback_note });
	},
	adoptRun(id: number): Promise<{ adopted: boolean; synced_incident?: boolean; run: AiDiagnosisRunItem }> {
		return bubuClient.post(`/api/v1/aiops/runs/${id}/adopt/`);
	},
	updateRun(id: number, data: { output_markdown?: string; suggested_title?: string }): Promise<AiDiagnosisRunItem> {
		return bubuClient.patch(`/api/v1/aiops/runs/${id}/`, data);
	},
	applyRunTitle(
		id: number,
		title?: string
	): Promise<{ applied: boolean; incident_id: number; incident_no: string; incident_title: string; run: AiDiagnosisRunItem }> {
		return bubuClient.post(`/api/v1/aiops/runs/${id}/apply-title/`, title ? { title } : {});
	},
	removeRun(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/aiops/runs/${id}/`);
	},
	evalStats(days?: number): Promise<AiEvalStats> {
		return bubuClient.get('/api/v1/aiops/runs/eval-stats/', { params: days ? { days } : undefined });
	},
	// Sprint 9.2: External Read-Only Agent Tools & MCP Servers
	listAgentTools(params?: Record<string, any>): Promise<PaginatedResponse<AgentToolSourceItem>> {
		return bubuClient.get('/api/v1/aiops/agent-tools/', { params });
	},
	createAgentTool(data: Partial<AgentToolSourceItem>): Promise<AgentToolSourceItem> {
		return bubuClient.post('/api/v1/aiops/agent-tools/', data);
	},
	updateAgentTool(id: number, data: Partial<AgentToolSourceItem>): Promise<AgentToolSourceItem> {
		return bubuClient.patch(`/api/v1/aiops/agent-tools/${id}/`, data);
	},
	removeAgentTool(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/aiops/agent-tools/${id}/`);
	},
	discoverAgentTools(id: number): Promise<{ ok: boolean; detail: string; tools: any[]; source: AgentToolSourceItem }> {
		return bubuClient.post(`/api/v1/aiops/agent-tools/${id}/discover-tools/`, undefined, { timeout: 60000 });
	},
	testAgentTool(
		id: number,
		data: { tool_name?: string; arguments?: Record<string, any> }
	): Promise<{ ok: boolean; tool_name: string; duration_ms: number; result: any; error: string }> {
		return bubuClient.post(`/api/v1/aiops/agent-tools/${id}/test-tool/`, data);
	},
};
