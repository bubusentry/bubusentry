import bubuClient from './client';
import type { PaginatedResponse } from './workspace';

export type AdapterType = string;
export type AuthMode = string;

export interface AdapterConfigFieldSpec {
	key: string;
	label: string;
	field_type: 'text' | 'password' | 'select' | 'number' | 'textarea' | 'switch' | 'boolean' | string;
	required?: boolean;
	sensitive?: boolean;
	placeholder?: string;
	default?: any;
	options?: Array<{ label: string; value: string } | string>;
	help_text?: string;
	min?: number;
	max?: number;
}

export interface AdapterAuthModeSpec {
	key: string;
	label: string;
	description?: string;
	requires_secret: boolean;
	builtin?: boolean;
	config_fields?: AdapterConfigFieldSpec[];
}

export interface AdapterMetadata {
	adapter_type: AdapterType;
	display_name: string;
	description: string;
	category: string;
	icon_key: string;
	accent_color: string;
	version: string;
	source: 'builtin' | 'entry_point' | 'dropin' | 'runtime' | string;
	capabilities?: string[];
	default_auth_mode: AuthMode;
	auth_modes: AdapterAuthModeSpec[];
	config_schema: AdapterConfigFieldSpec[];
	sample_headers?: Record<string, string>;
	default_mapping: Record<string, any>;
	sample_payload: Record<string, any>;
}

export interface IntegrationItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	adapter_type: AdapterType;
	adapter_display_name?: string;
	adapter_accent_color?: string;
	adapter_icon_key?: string;
	adapter_capabilities?: string[];
	integration_key: string;
	custom_webhook_url?: string;
	webhook_url: string;
	auth_mode: AuthMode;
	auth_mode_label?: string;
	auth_config?: Record<string, any>;
	clear_auth_config_keys?: string[];
	secret?: string;
	secret_preview: string;
	plain_secret?: string;
	mapping_config: Record<string, any>;
	effective_mapping: Record<string, any>;
	auto_resolve_minutes: number;
	is_active: boolean;
	rate_limit_rpm: number;
	created_at: string;
	updated_at: string;
}

export interface DryRunEventTrace {
	index: number;
	raw_event: Record<string, any>;
	extracted_fields: Record<string, any>;
	regex_matches: Array<{
		index: number;
		source: string;
		matched: boolean;
		groups: Record<string, string>;
	}>;
	labels: Record<string, string>;
	dedup_key: string;
	fingerprint: string;
	normalized: {
		title: string;
		description: string;
		severity: 'P0' | 'P1' | 'P2' | 'P3' | 'P4';
		status: 'firing' | 'resolved';
		host: string;
		external_url: string;
		occurred_at: string;
		labels: Record<string, string>;
		dedup_key: string;
		fingerprint: string;
	};
	enrichment?: {
		added_labels: Record<string, string>;
		traces: Array<Record<string, any>>;
	};
	tag_rules?: {
		added_labels: Record<string, string>;
		matched_rules: Array<{ rule_id: number; name: string; priority: number; added: Record<string, string> }>;
	};
	drop_match?: {
		rule_id: number;
		name: string;
		priority: number;
	} | null;
	silence_match?: {
		rule_id: number;
		name: string;
		mode: string;
		reason: string;
	} | null;
	inhibit_match?: {
		rule_id: number;
		name: string;
		source_alert_id: number;
		source_alert_title: string;
	} | null;
	routing_preview?: {
		rule_id: number;
		rule_name: string;
		is_default: boolean;
		group_by_keys: string[];
		group_key: string;
		group_wait_seconds: number;
		escalation_policy: string;
		team: string;
		primary_assignee: string;
		recipients?: string[];
		notify_channels: string[];
		warning?: string;
		rule_selected?: {
			target_type: string;
			escalation_policy: string;
			team: string;
			primary_assignee: string;
			recipients: string[];
			notify_channels: string[];
		};
		predicted_action?: 'create_new' | 'create_new_linked' | 'merge_by_group_key' | 'merge_by_topology' | 'reopen_recent';
		merge_reason?: string;
		target_incident?: {
			id: number;
			incident_no: string;
			title: string;
			status: string;
			severity: string;
			team: string;
			assignee: string;
			routing_rule_id?: number | null;
			routing_rule_name: string;
		} | null;
		linked_incident?: {
			id: number;
			incident_no: string;
			title: string;
			status: string;
			severity: string;
			team: string;
			assignee: string;
			routing_rule_id?: number | null;
			routing_rule_name: string;
		} | null;
		topology_correlation?: {
			enabled: boolean;
			checked: boolean;
			matched: boolean;
			max_hops: number;
			window_minutes: number;
			graph_id: number | null;
			graph_name: string;
			cross_team_policy?: string;
			cross_team_detected?: boolean;
			cross_team_reason?: string;
			path: string;
			hops: number | null;
			source_node: string;
			matched_node: string;
			matched_event_nodes: string[];
			candidates?: Array<{
				incident_id: number;
				incident_no: string;
				title: string;
				severity: string;
				status: string;
				hops: number;
				path: string;
				team: string;
				assignee: string;
				routing_rule_name: string;
			}>;
			reason: string;
		};
		topology_candidates?: Array<{
			incident_id: number;
			incident_no: string;
			title: string;
			severity: string;
			status: string;
			hops: number;
			path: string;
			team: string;
			assignee: string;
			routing_rule_name: string;
		}>;
		topology_cross_team_policy?: string;
		topology_cross_team_policy_label?: string;
		cross_team_detected?: boolean;
		cross_team_reason?: string;
		notification_impact?: {
			will_notify: boolean;
			notify_targets: string[];
			notify_channels: string[];
			cross_team_extra_targets: string[];
			cross_team_extra_channels: string[];
			skipped_reason: string;
			summary: string;
		};
		effective_team?: string;
		effective_assignee?: string;
		owner_changed_by_merge?: boolean;
		merge_warning?: string;
	} | null;
	warnings: string[];
}

export interface DryRunResult {
	dry_run: boolean;
	persisted: boolean;
	integration_id: number;
	integration_name: string;
	adapter_type: AdapterType;
	adapter_name: string;
	split_count: number;
	effective_mapping: Record<string, any>;
	events: DryRunEventTrace[];
	duration_ms: number;
}

export const integrationApi = {
	listAdapters(): Promise<{ adapters: AdapterMetadata[] }> {
		return bubuClient.get('/api/v1/integrations/adapters/');
	},
	list(params?: Record<string, any>): Promise<PaginatedResponse<IntegrationItem>> {
		return bubuClient.get('/api/v1/integrations/', { params });
	},
	create(data: Partial<IntegrationItem>): Promise<IntegrationItem> {
		return bubuClient.post('/api/v1/integrations/', data);
	},
	update(id: number, data: Partial<IntegrationItem>): Promise<IntegrationItem> {
		return bubuClient.patch(`/api/v1/integrations/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/integrations/${id}/`);
	},
	rotateSecret(
		id: number,
		data?: { secret?: string; webhook_url?: string; integration_key?: string }
	): Promise<{
		id: number;
		integration_key: string;
		webhook_url: string;
		secret_preview: string;
		plain_secret: string;
	}> {
		return bubuClient.post(`/api/v1/integrations/${id}/rotate-secret/`, data || {});
	},
	revealSecret(id: number): Promise<{
		id: number;
		integration_key: string;
		webhook_url: string;
		auth_mode?: AuthMode;
		auth_config?: Record<string, any>;
		secret_preview: string;
		plain_secret: string;
	}> {
		return bubuClient.get(`/api/v1/integrations/${id}/reveal-secret/`);
	},
	dryRun(
		id: number,
		data: {
			payload: any;
			headers?: Record<string, string>;
			mapping_config_override?: Record<string, any> | null;
		}
	): Promise<DryRunResult> {
		return bubuClient.post(`/api/v1/integrations/${id}/dry-run/`, data);
	},
	rawEvents(id: number, params?: Record<string, any>) {
		return bubuClient.get(`/api/v1/integrations/${id}/raw-events/`, { params });
	},
};
