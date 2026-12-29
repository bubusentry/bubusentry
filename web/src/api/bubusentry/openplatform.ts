import bubuClient from './client';
import type { MatcherItem } from './alert';
import type { PaginatedResponse } from './workspace';

export interface OutboundPluginFieldSchema {
	key: string;
	label: string;
	type: 'text' | 'password' | 'url' | 'select' | 'kv' | 'textarea' | 'number' | 'switch';
	required?: boolean;
	default?: any;
	placeholder?: string;
	options?: Array<{ label: string; value: string }>;
}

export interface OutboundPluginMeta {
	plugin_type: string;
	display_name: string;
	category: 'webhook' | 'itsm' | 'cicd' | 'custom';
	icon_key: string;
	accent_color: string;
	description: string;
	default_events: string[];
	sensitive_keys: string[];
	config_schema: OutboundPluginFieldSchema[];
}

export interface OutboundEventTypeMeta {
	code: string;
	label: string;
	group: string;
}

export interface ApiKeyScopeMeta {
	code: string;
	label: string;
	group: string;
	desc: string;
}

export interface OpenPlatformCatalog {
	plugins: OutboundPluginMeta[];
	event_types: OutboundEventTypeMeta[];
	api_key_scopes: ApiKeyScopeMeta[];
}

export interface OutboundConnectorItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	plugin_type: string;
	plugin_display_name: string;
	plugin_icon_key: string;
	plugin_accent_color: string;
	config: Record<string, any>;
	subscribed_events: string[];
	matchers: MatcherItem[];
	timeout_seconds: number;
	max_retries: number;
	is_active: boolean;
	created_by: number | null;
	created_by_name: string;
	delivery_total: number;
	delivery_failed: number;
	created_at: string;
	updated_at: string;
}

export interface OutboundDeliveryItem {
	id: number;
	workspace: number;
	connector: number;
	connector_name: string;
	plugin_type: string;
	event_id: string;
	event_type: string;
	resource_type: string;
	resource_id: number | null;
	status: 'pending' | 'sending' | 'accepted' | 'success' | 'failed' | 'unknown' | 'skipped';
	status_label?: string;
	can_verify?: boolean;
	http_status: number | null;
	target_url: string;
	request_headers: Record<string, string>;
	request_body: string;
	response_body: string;
	latency_ms: number | null;
	attempt_count: number;
	external_ref: string;
	external_url: string;
	error_msg: string;
	created_at: string;
	completed_at: string | null;
}

export interface OutboundAuditCounts {
	total: number;
	connector: number;
	ai_model: number;
	failed: number;
}

export interface OutboundAuditItem {
	uid: string;
	category: 'connector' | 'ai_model';
	category_label: string;
	source_id: number;
	target_name: string;
	target_sub: string;
	event_label: string;
	status: 'succeeded' | 'accepted' | 'failed' | 'pending' | 'unknown' | 'skipped';
	raw_status: string;
	status_label: string;
	http_status: number | null;
	latency_ms: number | null;
	attempt_count: number;
	redacted_count: number;
	used_fallback: boolean;
	total_tokens: number | null;
	adopted: boolean;
	alert_id: number | null;
	incident_id: number | null;
	incident_no: string;
	external_ref: string;
	actor_name: string;
	error_msg: string;
	summary: string;
	detail: Record<string, any>;
	created_at: string;
}

export interface OutboundAuditResponse {
	count: number;
	counts: OutboundAuditCounts;
	results: OutboundAuditItem[];
}

export interface WorkspaceApiKeyItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	key_prefix: string;
	scopes: string[];
	workspace_role: 'viewer' | 'member' | 'admin';
	is_active: boolean;
	rate_limit_per_min: number;
	burst_limit_per_sec: number;
	expires_at: string | null;
	is_expired: boolean;
	created_by: number | null;
	created_by_name: string;
	last_used_at: string | null;
	last_used_ip: string;
	created_at: string;
	updated_at: string;
	raw_key?: string | null;
}

export interface McpAuditDetail {
	protocol?: string;
	rpc_method?: string;
	tool_name?: string;
	status?: 'ok' | 'denied' | 'error' | string;
	arguments?: Record<string, any>;
	result?: Record<string, any>;
	error?: string;
}

export interface ApiKeyAccessLogItem {
	id: number;
	workspace: number;
	api_key: number;
	api_key_name: string;
	api_key_prefix: string;
	method: string;
	path: string;
	status_code: number;
	latency_ms: number;
	client_ip: string;
	request_id: string;
	mcp_tool?: string;
	mcp_status?: string;
	has_detail?: boolean;
	detail_json?: McpAuditDetail;
	created_at: string;
}

export interface ApiKeyStatsResponse {
	api_key_id: number;
	api_key_name: string;
	days: number;
	total_calls: number;
	error_4xx: number;
	throttled_429: number;
	error_5xx: number;
	avg_latency_ms: number;
	top_endpoints: Array<{
		method: string;
		path: string;
		count: number;
		error_count: number;
		avg_latency_ms: number;
	}>;
	recent_logs: ApiKeyAccessLogItem[];
}

export const openplatformApi = {
	catalog(): Promise<OpenPlatformCatalog> {
		return bubuClient.get('/api/v1/openplatform/catalog/');
	},
	listConnectors(params?: Record<string, any>): Promise<PaginatedResponse<OutboundConnectorItem>> {
		return bubuClient.get('/api/v1/openplatform/connectors/', { params });
	},
	createConnector(data: Partial<OutboundConnectorItem>): Promise<OutboundConnectorItem> {
		return bubuClient.post('/api/v1/openplatform/connectors/', data);
	},
	updateConnector(id: number, data: Partial<OutboundConnectorItem>): Promise<OutboundConnectorItem> {
		return bubuClient.patch(`/api/v1/openplatform/connectors/${id}/`, data);
	},
	removeConnector(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/openplatform/connectors/${id}/`);
	},
	testConnector(id: number): Promise<OutboundDeliveryItem> {
		return bubuClient.post(`/api/v1/openplatform/connectors/${id}/test/`);
	},
	listDeliveries(params?: Record<string, any>): Promise<PaginatedResponse<OutboundDeliveryItem>> {
		return bubuClient.get('/api/v1/openplatform/deliveries/', { params });
	},
	listOutboundAudit(params?: Record<string, any>): Promise<OutboundAuditResponse> {
		return bubuClient.get('/api/v1/openplatform/outbound-audit/', { params });
	},
	replayDelivery(id: number, data?: { force?: boolean }): Promise<OutboundDeliveryItem> {
		return bubuClient.post(`/api/v1/openplatform/deliveries/${id}/replay/`, data || {});
	},
	verifyDelivery(
		id: number,
		data: { outcome: 'delivered' | 'failed'; note?: string; trigger_retry?: boolean }
	): Promise<{ delivery: OutboundDeliveryItem; replayed_delivery: OutboundDeliveryItem | null }> {
		return bubuClient.post(`/api/v1/openplatform/deliveries/${id}/verify/`, data);
	},
	listApiKeys(params?: Record<string, any>): Promise<PaginatedResponse<WorkspaceApiKeyItem>> {
		return bubuClient.get('/api/v1/openplatform/api-keys/', { params });
	},
	createApiKey(data: Partial<WorkspaceApiKeyItem>): Promise<WorkspaceApiKeyItem> {
		return bubuClient.post('/api/v1/openplatform/api-keys/', data);
	},
	updateApiKey(id: number, data: Partial<WorkspaceApiKeyItem>): Promise<WorkspaceApiKeyItem> {
		return bubuClient.patch(`/api/v1/openplatform/api-keys/${id}/`, data);
	},
	rotateApiKey(id: number): Promise<WorkspaceApiKeyItem> {
		return bubuClient.post(`/api/v1/openplatform/api-keys/${id}/rotate/`);
	},
	removeApiKey(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/openplatform/api-keys/${id}/`);
	},
	apiKeyStats(id: number, days = 7): Promise<ApiKeyStatsResponse> {
		return bubuClient.get(`/api/v1/openplatform/api-keys/${id}/stats/`, { params: { days } });
	},
	listApiKeyLogs(params?: Record<string, any>): Promise<PaginatedResponse<ApiKeyAccessLogItem>> {
		return bubuClient.get('/api/v1/openplatform/api-key-logs/', { params });
	},
	mcpInfo(): Promise<{ name: string; version: string; protocol: string; workspace_id: number; tools: any[] }> {
		return bubuClient.get('/api/v1/openplatform/mcp/');
	},
};
