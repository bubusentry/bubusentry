import bubuClient from './client';
import type { MatcherItem } from './alert';
import type { PaginatedResponse } from './workspace';

export interface EnrichmentSourceItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	source_type: 'static_table' | 'http_api';
	match_label_key: string;
	config: Record<string, any>;
	priority: number;
	is_active: boolean;
	entry_count: number;
	created_at: string;
	updated_at: string;
}

export interface StaticEnrichmentEntryItem {
	id: number;
	source: number;
	lookup_key: string;
	extra_labels: Record<string, string>;
	updated_at: string;
}

export interface TagRuleItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	priority: number;
	matchers: MatcherItem[];
	add_labels: Record<string, string>;
	remove_keys: string[];
	overwrite: boolean;
	stop_on_match: boolean;
	is_active: boolean;
	created_at: string;
	updated_at: string;
}

export interface TagCatalogItem {
	id: number | null;
	managed: boolean;
	is_key_only: boolean;
	label_key: string;
	label_value: string;
	label: string;
	display_name: string;
	color: string;
	category: string;
	description: string;
	is_active: boolean;
	active_alert_count: number;
	total_alert_count: number;
	updated_at: string | null;
}

export interface TagDefinitionPayload {
	label_key: string;
	label_value?: string;
	display_name?: string;
	color?: string;
	category?: string;
	description?: string;
	is_active?: boolean;
}

export interface TagRenamePayload {
	old_key: string;
	old_value?: string;
	new_key: string;
	new_value?: string;
	include_closed?: boolean;
	update_definition?: boolean;
	create_mapping_rule?: boolean;
	mapping_rule_name?: string;
	mapping_rule_priority?: number;
	mapping_rule_overwrite?: boolean;
	mapping_rule_is_active?: boolean;
	mapping_rule_stop_on_match?: boolean;
}

export interface CmdbPluginFieldSchema {
	key: string;
	label: string;
	type: 'text' | 'password' | 'select';
	required?: boolean;
	default?: any;
	placeholder?: string;
	options?: Array<{ label: string; value: string }>;
}

export interface CmdbPluginMeta {
	plugin_type: string;
	display_name: string;
	description: string;
	accent_color: string;
	version: string;
	sensitive_keys: string[];
	config_schema: CmdbPluginFieldSchema[];
	default_field_mappings: Record<string, string>;
}

export interface CmdbSyncSourceItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	plugin_type: string;
	plugin_display_name: string;
	config: Record<string, any>;
	match_label_keys: string[];
	field_mappings: Record<string, string>;
	overwrite_existing_labels: boolean;
	sync_enabled: boolean;
	sync_interval_minutes: number;
	missing_asset_policy: 'mark_stale' | 'delete';
	priority: number;
	is_active: boolean;
	last_sync_at: string | null;
	last_sync_status: string;
	last_sync_summary: Record<string, any>;
	asset_count: number;
	created_at: string;
	updated_at: string;
}

export interface CmdbAssetItem {
	id: number;
	workspace: number;
	source: number;
	source_name: string;
	plugin_type: string;
	external_id: string;
	asset_type: string;
	name: string;
	primary_ip: string;
	hostname: string;
	lookup_keys: string[];
	attributes: Record<string, any>;
	mapped_labels: Record<string, string>;
	is_stale: boolean;
	last_synced_at: string | null;
	updated_at: string;
}

export interface CmdbSyncRunItem {
	id: number;
	workspace: number;
	source: number;
	source_name: string;
	mode: 'dry_run' | 'sync';
	trigger_mode: string;
	status: 'running' | 'succeeded' | 'failed';
	stats_json: Record<string, number>;
	diff_preview_json: {
		to_create?: Array<Record<string, any>>;
		to_update?: Array<Record<string, any>>;
		missing?: Array<Record<string, any>>;
	};
	warnings_json: string[];
	error_message: string;
	triggered_by_name: string;
	started_at: string;
	completed_at: string | null;
	duration_ms: number | null;
}

export const enrichmentApi = {
	listSources(params?: Record<string, any>): Promise<PaginatedResponse<EnrichmentSourceItem>> {
		return bubuClient.get('/api/v1/enrichments/sources/', { params });
	},
	createSource(data: Partial<EnrichmentSourceItem>): Promise<EnrichmentSourceItem> {
		return bubuClient.post('/api/v1/enrichments/sources/', data);
	},
	updateSource(id: number, data: Partial<EnrichmentSourceItem>): Promise<EnrichmentSourceItem> {
		return bubuClient.patch(`/api/v1/enrichments/sources/${id}/`, data);
	},
	removeSource(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/enrichments/sources/${id}/`);
	},
	listEntries(sourceId: number, params?: Record<string, any>): Promise<PaginatedResponse<StaticEnrichmentEntryItem>> {
		return bubuClient.get(`/api/v1/enrichments/sources/${sourceId}/entries/`, { params });
	},
	createEntry(sourceId: number, data: { lookup_key: string; extra_labels: Record<string, string> }) {
		return bubuClient.post(`/api/v1/enrichments/sources/${sourceId}/entries/`, data);
	},
	updateEntry(
		sourceId: number,
		entryId: number,
		data: { lookup_key?: string; extra_labels?: Record<string, string> }
	) {
		return bubuClient.patch(`/api/v1/enrichments/sources/${sourceId}/entries/${entryId}/`, data);
	},
	removeEntry(sourceId: number, entryId: number) {
		return bubuClient.delete(`/api/v1/enrichments/sources/${sourceId}/entries/${entryId}/`);
	},
	importCsv(sourceId: number, csvText: string): Promise<{ created: number; updated: number; total: number }> {
		return bubuClient.post(`/api/v1/enrichments/sources/${sourceId}/import-csv/`, { csv_text: csvText });
	},
	listTagRules(params?: Record<string, any>): Promise<PaginatedResponse<TagRuleItem>> {
		return bubuClient.get('/api/v1/enrichments/tag-rules/', { params });
	},
	createTagRule(data: Partial<TagRuleItem>): Promise<TagRuleItem> {
		return bubuClient.post('/api/v1/enrichments/tag-rules/', data);
	},
	updateTagRule(id: number, data: Partial<TagRuleItem>): Promise<TagRuleItem> {
		return bubuClient.patch(`/api/v1/enrichments/tag-rules/${id}/`, data);
	},
	removeTagRule(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/enrichments/tag-rules/${id}/`);
	},
	listTagCatalog(params?: {
		search?: string;
		category?: string;
		source?: 'all' | 'managed' | 'discovered';
		page?: number;
		page_size?: number;
	}): Promise<{
		count: number;
		page: number;
		page_size: number;
		summary: { total: number; managed: number; discovered: number };
		categories: string[];
		results: TagCatalogItem[];
	}> {
		return bubuClient.get('/api/v1/enrichments/tags/catalog/', { params });
	},
	createTag(data: TagDefinitionPayload): Promise<TagCatalogItem> {
		return bubuClient.post('/api/v1/enrichments/tags/', data);
	},
	updateTag(id: number, data: Partial<TagDefinitionPayload>): Promise<TagCatalogItem> {
		return bubuClient.patch(`/api/v1/enrichments/tags/${id}/`, data);
	},
	removeTag(id: number, purgeAlerts = false): Promise<{ deleted: boolean; purged_alert_count: number }> {
		return bubuClient.delete(`/api/v1/enrichments/tags/${id}/`, {
			params: purgeAlerts ? { purge_alerts: 'true' } : undefined,
		});
	},
	renameTag(data: TagRenamePayload): Promise<{
		updated_alert_count: number;
		alert_ids: number[];
		definition_id: number | null;
		mapping_rule_id: number | null;
	}> {
		return bubuClient.post('/api/v1/enrichments/tags/rename/', data);
	},
	bindAlerts(data: {
		alert_ids: number[];
		labels: Record<string, string>;
		ensure_definition?: boolean;
	}): Promise<{ updated_count: number; alert_ids: number[] }> {
		return bubuClient.post('/api/v1/enrichments/tags/bind-alerts/', data);
	},
	unbindAlerts(data: {
		label_key: string;
		label_value?: string;
		alert_ids?: number[];
		apply_all_active?: boolean;
	}): Promise<{ updated_count: number; alert_ids: number[] }> {
		return bubuClient.post('/api/v1/enrichments/tags/unbind-alerts/', data);
	},

	// Sprint 9.1: Pluggable CMDB Asset Sync
	listCmdbPlugins(): Promise<{ plugins: CmdbPluginMeta[] }> {
		return bubuClient.get('/api/v1/enrichments/cmdb-plugins/');
	},
	listCmdbSources(params?: Record<string, any>): Promise<PaginatedResponse<CmdbSyncSourceItem>> {
		return bubuClient.get('/api/v1/enrichments/cmdb-sources/', { params });
	},
	createCmdbSource(data: Partial<CmdbSyncSourceItem>): Promise<CmdbSyncSourceItem> {
		return bubuClient.post('/api/v1/enrichments/cmdb-sources/', data);
	},
	updateCmdbSource(id: number, data: Partial<CmdbSyncSourceItem>): Promise<CmdbSyncSourceItem> {
		return bubuClient.patch(`/api/v1/enrichments/cmdb-sources/${id}/`, data);
	},
	removeCmdbSource(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/enrichments/cmdb-sources/${id}/`);
	},
	testCmdbSource(id: number): Promise<{ ok: boolean; detail: string }> {
		return bubuClient.post(`/api/v1/enrichments/cmdb-sources/${id}/test-connection/`);
	},
	dryRunCmdbSource(id: number): Promise<CmdbSyncRunItem> {
		return bubuClient.post(`/api/v1/enrichments/cmdb-sources/${id}/dry-run/`, undefined, { timeout: 120000 });
	},
	syncNowCmdbSource(id: number): Promise<CmdbSyncRunItem> {
		return bubuClient.post(`/api/v1/enrichments/cmdb-sources/${id}/sync-now/`, undefined, { timeout: 180000 });
	},
	listCmdbAssets(params?: Record<string, any>): Promise<PaginatedResponse<CmdbAssetItem>> {
		return bubuClient.get('/api/v1/enrichments/cmdb-assets/', { params });
	},
	listCmdbRuns(params?: Record<string, any>): Promise<PaginatedResponse<CmdbSyncRunItem>> {
		return bubuClient.get('/api/v1/enrichments/cmdb-sync-runs/', { params });
	},
};
