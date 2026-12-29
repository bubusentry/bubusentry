import bubuClient from './client';
import type { MatcherItem } from './alert';
import type { PaginatedResponse } from './workspace';

export type WorkflowTriggerCode =
	| 'alert.ingested'
	| 'incident.created'
	| 'incident.acknowledged'
	| 'incident.resolved'
	| 'incident.escalated';

export interface WorkflowActionMeta {
	type: string;
	label: string;
	category: string;
	execution_phase?: 'inline' | 'deferred';
	desc: string;
	triggers: string[];
	config_fields: Array<{
		key: string;
		label: string;
		type: string;
		options?: string[];
	}>;
}

export interface WorkflowExecutionPlanStep {
	index: number;
	id: string;
	type: string;
	name: string;
	phase: 'inline' | 'deferred';
	phase_label: string;
	continue_on_error: boolean;
}

export interface AutomationConflictItem {
	code: string;
	severity: 'info' | 'warning';
	step_index: number;
	action_type: string;
	source: string;
	title: string;
	detail: string;
}

export interface WorkflowCatalog {
	triggers: Array<{ code: WorkflowTriggerCode; label: string }>;
	actions: WorkflowActionMeta[];
}

export interface WorkflowStepItem {
	id: string;
	type: string;
	name: string;
	config: Record<string, any>;
	continue_on_error?: boolean;
}

export interface EventWorkflowItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	trigger_event: WorkflowTriggerCode;
	priority: number;
	match_all: boolean;
	matchers: MatcherItem[];
	nodes_json: any[];
	edges_json: any[];
	steps_json: WorkflowStepItem[];
	step_count: number;
	execution_plan?: WorkflowExecutionPlanStep[];
	is_active: boolean;
	created_by: number | null;
	created_by_name: string;
	updated_by: number | null;
	updated_by_name: string;
	created_at: string;
	updated_at: string;
}

export interface WorkflowStepResult {
	id: string;
	type: string;
	name: string;
	status: 'succeeded' | 'simulated' | 'failed' | 'uncertain' | 'skipped';
	summary: string;
	error: string;
	duration_ms: number;
	idempotency_key?: string;
}

export interface WorkflowExecutionLogItem {
	id: number;
	workspace: number;
	workflow: number | null;
	workflow_name: string;
	trigger_event: string;
	target_type: string;
	target_id: number | null;
	target_label: string;
	is_dry_run: boolean;
	matched: boolean;
	status: 'pending' | 'running' | 'needs_review' | 'succeeded' | 'partial' | 'failed' | 'skipped';
	review_version?: number;
	step_count: number;
	failed_step_count: number;
	duration_ms: number;
	triggered_by: number | null;
	triggered_by_name: string;
	created_at: string;
	in_flight_step_json?: Record<string, any> | null;
	pending_steps_json?: any[];
	context_meta_json?: Record<string, any>;
	step_results_json?: WorkflowStepResult[];
	execution_plan?: WorkflowExecutionPlanStep[];
}

export const workflowsApi = {
	catalog(): Promise<WorkflowCatalog> {
		return bubuClient.get('/api/v1/workflows/catalog/');
	},
	list(params?: Record<string, any>): Promise<PaginatedResponse<EventWorkflowItem>> {
		return bubuClient.get('/api/v1/workflows/', { params });
	},
	create(data: Partial<EventWorkflowItem>): Promise<EventWorkflowItem> {
		return bubuClient.post('/api/v1/workflows/', data);
	},
	update(id: number, data: Partial<EventWorkflowItem>): Promise<EventWorkflowItem> {
		return bubuClient.patch(`/api/v1/workflows/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/workflows/${id}/`);
	},
	dryRun(
		id: number,
		data: { incident_id?: number | null; alert_id?: number | null; sample?: Record<string, any> }
	): Promise<WorkflowExecutionLogItem> {
		return bubuClient.post(`/api/v1/workflows/${id}/dry-run/`, data);
	},
	dryRunDraft(data: {
		name?: string;
		trigger_event: string;
		match_all?: boolean;
		matchers: MatcherItem[];
		steps_json: WorkflowStepItem[];
		incident_id?: number | null;
		alert_id?: number | null;
		sample?: Record<string, any>;
	}): Promise<WorkflowExecutionLogItem> {
		return bubuClient.post('/api/v1/workflows/dry-run-draft/', data);
	},
	checkConflicts(data: {
		trigger_event: string;
		steps_json: WorkflowStepItem[];
	}): Promise<{
		trigger_event: string;
		execution_plan: WorkflowExecutionPlanStep[];
		conflicts: AutomationConflictItem[];
	}> {
		return bubuClient.post('/api/v1/workflows/check-conflicts/', data);
	},
	listExecutions(params?: Record<string, any>): Promise<PaginatedResponse<WorkflowExecutionLogItem>> {
		return bubuClient.get('/api/v1/workflows/executions/', { params });
	},
	getExecution(id: number): Promise<WorkflowExecutionLogItem> {
		return bubuClient.get(`/api/v1/workflows/executions/${id}/`);
	},
	resolveReview(
		id: number,
		data: {
			action: 'confirm_succeeded' | 'skip_step' | 'retry_step';
			note?: string;
			expected_step_key?: string;
			expected_review_version?: number;
		}
	): Promise<WorkflowExecutionLogItem & { enqueued?: boolean; enqueue_error?: string }> {
		return bubuClient.post(`/api/v1/workflows/executions/${id}/resolve-review/`, data);
	},
};
