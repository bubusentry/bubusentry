import bubuClient from './client';
import type { AlertItem, MatcherItem } from './alert';
import type { PaginatedResponse } from './workspace';

export type IncidentStatus = 'triggered' | 'acknowledged' | 'resolved';

export interface IncidentItem {
	id: number;
	workspace: number;
	incident_no: string;
	group_key: string;
	routing_rule: number | null;
	routing_rule_name: string;
	title: string;
	description: string;
	severity: 'P0' | 'P1' | 'P2' | 'P3' | 'P4';
	status: IncidentStatus;
	team: number | null;
	team_name: string;
	assignee: number | null;
	assignee_name: string;
	escalation_policy: number | null;
	escalation_policy_name: string;
	current_escalation_level: number;
	escalation_repeat_count?: number;
	labels_json: Record<string, string>;
	alert_count: number;
	triggered_at: string;
	acknowledged_at: string | null;
	resolved_at: string | null;
	last_notified_at: string | null;
	snoozed_until?: string | null;
	is_snoozed?: boolean;
	pending_group_alerts?: number;
	mtta_seconds: number | null;
	mttr_seconds: number | null;
	postmortem_id?: number | null;
	postmortem_status?: string;
	has_ai_diagnosis?: boolean;
	has_ai_adopted?: boolean;
	warroom_status?: 'active' | 'archived' | '';
	warroom_chat_name?: string;
	updated_at: string;
}

export interface IncidentTimelineItem {
	id: number;
	incident: number;
	actor_type: 'system' | 'user';
	actor_name: string;
	event_type: string;
	content: string;
	meta: Record<string, any>;
	created_at: string;
}

export type RoutingTargetType = 'escalation_policy' | 'schedule' | 'team' | 'dept' | 'role' | 'users';
export type TopologyCrossTeamPolicy = 'merge_keep_owner' | 'link_only' | 'merge_notify_both';

export interface RoutingRuleItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	priority: number;
	matchers: MatcherItem[];
	group_by_keys: string[];
	group_wait_seconds: number;
	group_interval_seconds: number;
	topology_correlate_enabled?: boolean;
	topology_max_hops?: number;
	topology_window_minutes?: number;
	topology_graph?: number | null;
	topology_graph_name?: string;
	topology_cross_team_policy?: TopologyCrossTeamPolicy;
	topology_cross_team_policy_label?: string;
	auto_warroom_enabled?: boolean;
	auto_warroom_severities?: string[];
	auto_warroom_channel?: number | null;
	auto_warroom_channel_name?: string;
	target_type: RoutingTargetType;
	escalation_policy: number | null;
	escalation_policy_name: string;
	target_schedule?: number | null;
	target_schedule_name?: string;
	target_team: number | null;
	target_team_name: string;
	target_dept_ids?: number[];
	target_depts_info?: Array<{ id: number; name: string; full_name: string }>;
	target_role_ids?: number[];
	target_roles_info?: Array<{ id: number; name: string; key: string }>;
	target_user_ids: number[];
	notify_channel_ids: number[];
	notify_channels_info?: Array<{ id: number; name: string; channel_type: string; is_active?: boolean }>;
	effective_channel_count?: number;
	auto_resolve_on_alerts_resolved: boolean;
	notify_on_ack?: boolean;
	notify_on_resolve?: boolean;
	reopen_window_minutes?: number;
	service_calendar?: number | null;
	service_calendar_name?: string;
	calendar_match_mode?: 'always' | 'in_hours' | 'off_hours';
	is_default: boolean;
	is_active: boolean;
	created_at: string;
}

export interface IncidentMySummary {
	mine_open: number;
	mine_triggered: number;
	mine_alert_count: number;
	my_teams_open: number;
	unclaimed_open: number;
	all_open: number;
	top_my_incidents: Array<{
		id: number;
		incident_no: string;
		title: string;
		severity: 'P0' | 'P1' | 'P2' | 'P3' | 'P4';
		status: IncidentStatus;
		alert_count: number;
		triggered_at: string;
	}>;
}

export const incidentApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<IncidentItem>> {
		return bubuClient.get('/api/v1/incidents/', { params });
	},
	mySummary(): Promise<IncidentMySummary> {
		return bubuClient.get('/api/v1/incidents/my-summary/');
	},
	create(data: {
		title: string;
		severity: string;
		description?: string;
		team_id?: number | null;
		assignee_id?: number | null;
		labels?: Record<string, string>;
		alert_ids?: number[];
	}): Promise<IncidentItem> {
		return bubuClient.post('/api/v1/incidents/', data);
	},
	update(id: number, data: { title?: string; description?: string; severity?: string }): Promise<IncidentItem> {
		return bubuClient.patch(`/api/v1/incidents/${id}/`, data);
	},
	ack(id: number, comment = ''): Promise<IncidentItem> {
		return bubuClient.post(`/api/v1/incidents/${id}/ack/`, { comment });
	},
	unack(id: number, comment = ''): Promise<IncidentItem> {
		return bubuClient.post(`/api/v1/incidents/${id}/unack/`, { comment });
	},
	snooze(id: number, data: { minutes: number; comment?: string }): Promise<IncidentItem> {
		return bubuClient.post(`/api/v1/incidents/${id}/snooze/`, data);
	},
	wake(id: number, comment = ''): Promise<IncidentItem> {
		return bubuClient.post(`/api/v1/incidents/${id}/wake/`, { comment });
	},
	reopen(id: number, comment = ''): Promise<IncidentItem> {
		return bubuClient.post(`/api/v1/incidents/${id}/reopen/`, { comment });
	},
	reassign(id: number, data: { assignee_id?: number | null; team_id?: number | null; comment?: string }): Promise<IncidentItem> {
		return bubuClient.post(`/api/v1/incidents/${id}/reassign/`, data);
	},
	resolve(id: number, data: { comment?: string; sync_close_alerts?: boolean }): Promise<IncidentItem> {
		return bubuClient.post(`/api/v1/incidents/${id}/resolve/`, data);
	},
	merge(data: { target_incident_id: number; source_incident_ids: number[]; comment?: string }): Promise<IncidentItem> {
		return bubuClient.post('/api/v1/incidents/merge/', data);
	},
	attachAlerts(id: number, alert_ids: number[]): Promise<IncidentItem> {
		return bubuClient.post(`/api/v1/incidents/${id}/attach-alerts/`, { alert_ids });
	},
	comment(id: number, content: string): Promise<IncidentTimelineItem> {
		return bubuClient.post(`/api/v1/incidents/${id}/comments/`, { content });
	},
	timelines(id: number, params?: Record<string, any>): Promise<PaginatedResponse<IncidentTimelineItem>> {
		return bubuClient.get(`/api/v1/incidents/${id}/timelines/`, { params });
	},
	editTimeline(id: number, timelineId: number, content: string): Promise<IncidentTimelineItem> {
		return bubuClient.patch(`/api/v1/incidents/${id}/timelines/${timelineId}/`, { content });
	},
	linkedAlerts(id: number, params?: Record<string, any>): Promise<PaginatedResponse<AlertItem>> {
		return bubuClient.get(`/api/v1/incidents/${id}/alerts/`, { params });
	},
	topology(id: number): Promise<IncidentTopologySummary> {
		return bubuClient.get(`/api/v1/incidents/${id}/topology/`);
	},
	getWarRoom(id: number): Promise<{
		exists: boolean;
		warroom: IncidentWarRoomItem | null;
		card_receipts?: IncidentCardReceiptItem[];
	}> {
		return bubuClient.get(`/api/v1/incidents/${id}/warroom/`);
	},
	createWarRoom(
		id: number,
		data: {
			channel_id?: number | null;
			chat_id?: string;
			join_url?: string;
			chat_name?: string;
			retry_create_group?: boolean;
			fallback_to_bound_chat?: boolean;
		}
	): Promise<{
		exists: boolean;
		created: boolean;
		warroom: IncidentWarRoomItem;
		card_receipts?: IncidentCardReceiptItem[];
	}> {
		return bubuClient.post(`/api/v1/incidents/${id}/warroom/`, data);
	},
	syncWarRoomCards(id: number): Promise<{
		ok: boolean;
		summary: {
			total?: number;
			synced: number;
			skipped: number;
			expired: number;
			failed: number;
			stale_dropped?: number;
		};
		card_receipts: IncidentCardReceiptItem[];
	}> {
		return bubuClient.post(`/api/v1/incidents/${id}/warroom/sync-cards/`, {}, { timeout: 60000 });
	},
	archiveWarRoom(id: number): Promise<{
		ok: boolean;
		status: string;
		archived_at: string;
		archive_push_ok?: boolean | null;
		archive_push_status?: string;
		archive_push_error?: string;
	}> {
		return bubuClient.post(`/api/v1/incidents/${id}/warroom/archive/`);
	},
	notifyWarRoom(id: number): Promise<{ ok: boolean; error: string; meta: Record<string, any> }> {
		return bubuClient.post(`/api/v1/incidents/${id}/warroom/notify/`);
	},
	sendWarRoomCommand(id: number, text: string): Promise<{ ok: boolean; command?: string; reply: string; incident_status?: string }> {
		return bubuClient.post(`/api/v1/incidents/${id}/warroom/command/`, { text });
	},
	batchAction(data: {
		incident_ids: number[];
		action: 'ack' | 'resolve' | 'snooze' | 'reassign';
		comment?: string;
		sync_close_alerts?: boolean;
		minutes?: number;
		assignee_id?: number | null;
		team_id?: number | null;
	}): Promise<{
		processed_count: number;
		incident_ids: number[];
		processed_ids: number[];
		skipped_count: number;
		skipped_ids: number[];
		skipped_reasons: Record<string, string>;
	}> {
		return bubuClient.post('/api/v1/incidents/batch-action/', data);
	},
};

export interface RoutingReplayMetrics {
	total_samples: number;
	routed_count: number;
	unrouted_count: number;
	incident_count: number;
	merged_count: number;
	topology_merged_count: number;
	topology_linked_count: number;
	cross_team_merge_count: number;
	estimated_notifications: number;
	cross_team_extra_notifications: number;
}

export interface RoutingReplayChangedSample {
	alert_id: number;
	title: string;
	severity: string;
	host: string;
	first_fired_at: string | null;
	sample_tags: string[];
	baseline: {
		matched: boolean;
		rule_name: string;
		action: string;
		owner: string;
		team: string;
		cross_team: boolean;
		notify_count: number;
		reason: string;
	};
	proposed: {
		matched: boolean;
		rule_name: string;
		action: string;
		owner: string;
		team: string;
		cross_team: boolean;
		notify_count: number;
		reason: string;
	};
}

export interface RoutingReplayResult {
	dry_run: boolean;
	persisted: boolean;
	window_hours: number;
	sample_count: number;
	coverage: {
		silence_expired: number;
		inhibit_recovered: number;
		flapping: number;
		unrouted_baseline: number;
	};
	baseline: RoutingReplayMetrics;
	proposed: RoutingReplayMetrics;
	diff_summary: {
		incident_delta: number;
		merged_delta: number;
		cross_team_merge_delta: number;
		unrouted_delta: number;
		notification_delta: number;
		changed_samples_count: number;
	};
	changed_samples: RoutingReplayChangedSample[];
}

export const routingApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<RoutingRuleItem>> {
		return bubuClient.get('/api/v1/routing-rules/', { params });
	},
	create(data: Partial<RoutingRuleItem>): Promise<RoutingRuleItem> {
		return bubuClient.post('/api/v1/routing-rules/', data);
	},
	update(id: number, data: Partial<RoutingRuleItem>): Promise<RoutingRuleItem> {
		return bubuClient.patch(`/api/v1/routing-rules/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/routing-rules/${id}/`);
	},
	preview(data: Record<string, any>): Promise<{ matched: boolean; routing_preview: any; reason: string }> {
		return bubuClient.post('/api/v1/routing-rules/preview/', data);
	},
	replay(data: {
		window_hours?: number;
		limit?: number;
		alert_ids?: number[];
		draft_rule?: Partial<RoutingRuleItem> | null;
		disabled_rule_ids?: number[];
	}): Promise<RoutingReplayResult> {
		return bubuClient.post('/api/v1/routing-rules/replay/', data);
	},
};

export type TopologyRelationType = 'depends_on' | 'calls' | 'hosted_on' | 'contains';

export interface TopologyGraphItem {
	id: number;
	workspace: number;
	name: string;
	business_domain: string;
	description: string;
	owner_team: number | null;
	owner_team_name: string;
	sort_order: number;
	is_active: boolean;
	edge_count: number;
	firing_alert_count: number;
	created_at: string;
	updated_at: string;
}

export interface TopologyGraphRef {
	id: number;
	name: string;
	business_domain: string;
}

export interface TopologyEdgeItem {
	id: number;
	workspace: number;
	graph: number | null;
	graph_name: string;
	upstream_key: string;
	upstream_value: string;
	downstream_key: string;
	downstream_value: string;
	relation_type: TopologyRelationType;
	relation_label: string;
	weight: number;
	source: string;
	description: string;
	is_active: boolean;
	created_at: string;
	updated_at: string;
}

export interface TopologyNodeIncidentRef {
	id: number;
	incident_no: string;
	title: string;
	severity: string;
	status: string;
}

export interface TopologyGraphNode {
	id: string;
	key: string;
	value: string;
	firing_alerts: number;
	active_incidents?: TopologyNodeIncidentRef[];
	in_degree: number;
	out_degree: number;
	graphs: TopologyGraphRef[];
	shared_graphs: TopologyGraphRef[];
	is_shared_hub: boolean;
}

export interface TopologyGraphEdge {
	id: number;
	upstream: string;
	downstream: string;
	upstream_key: string;
	upstream_value: string;
	downstream_key: string;
	downstream_value: string;
	relation_type: TopologyRelationType;
	relation_label: string;
	source: string;
	description: string;
	graph_id: number | null;
	graph_names: string[];
}

export interface IncidentTopologySummary {
	has_topology: boolean;
	nodes: Array<{
		id: string;
		key: string;
		value: string;
		is_affected: boolean;
		is_root_cause: boolean;
		alert_count: number;
		alerts: Array<{ id: number; title: string; severity: string; status: string }>;
		graphs?: TopologyGraphRef[];
		is_shared_hub?: boolean;
	}>;
	edges: Array<{
		id: number;
		upstream: string;
		downstream: string;
		relation_type: string;
		relation_label: string;
		graph_id?: number | null;
		graph_name?: string;
		source: string;
	}>;
	root_cause_nodes: string[];
	affected_graphs?: TopologyGraphRef[];
	summary_text: string;
}

export type CardSyncStatusCode = 'active' | 'synced' | 'skipped' | 'failed' | 'expired';

export interface IncidentCardReceiptItem {
	id: number;
	channel_id: number;
	channel_name: string;
	channel_type: string;
	platform: string;
	target_kind: string;
	target_id: string;
	external_message_id: string;
	sync_status: CardSyncStatusCode;
	card_version: number;
	last_synced_at: string | null;
	last_sync_error: string;
	updated_at: string;
}

export interface IncidentWarRoomItem {
	id: number;
	incident: number;
	channel: number | null;
	channel_name: string;
	platform: string;
	chat_id: string;
	chat_name: string;
	join_url: string;
	status: 'active' | 'archived';
	member_user_ids: number[];
	meta: Record<string, any>;
	gateway_required?: boolean;
	gateway_online?: boolean;
	scheduled_archive_at?: string | null;
	created_at: string;
	archived_at: string | null;
}

export const topologyApi = {
	listGraphs(params?: Record<string, any>): Promise<PaginatedResponse<TopologyGraphItem>> {
		return bubuClient.get('/api/v1/topology-graphs/', { params });
	},
	createGraph(data: Partial<TopologyGraphItem>): Promise<TopologyGraphItem> {
		return bubuClient.post('/api/v1/topology-graphs/', data);
	},
	updateGraph(id: number, data: Partial<TopologyGraphItem>): Promise<TopologyGraphItem> {
		return bubuClient.patch(`/api/v1/topology-graphs/${id}/`, data);
	},
	removeGraph(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/topology-graphs/${id}/`);
	},
	list(params?: Record<string, any>): Promise<PaginatedResponse<TopologyEdgeItem>> {
		return bubuClient.get('/api/v1/topology-edges/', { params });
	},
	create(data: Partial<TopologyEdgeItem>): Promise<TopologyEdgeItem> {
		return bubuClient.post('/api/v1/topology-edges/', data);
	},
	update(id: number, data: Partial<TopologyEdgeItem>): Promise<TopologyEdgeItem> {
		return bubuClient.patch(`/api/v1/topology-edges/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/topology-edges/${id}/`);
	},
	graph(graphId?: number | null): Promise<{ graph_id: number | null; nodes: TopologyGraphNode[]; edges: TopologyGraphEdge[] }> {
		return bubuClient.get('/api/v1/topology-edges/graph/', {
			params: graphId ? { graph: graphId } : {},
		});
	},
	syncFromCmdb(opts?: { sourceId?: number | null; graphId?: number | null }): Promise<{
		ok: boolean;
		graph_id: number | null;
		graph_name: string;
		scanned_assets: number;
		created: number;
		updated: number;
	}> {
		const payload: Record<string, any> = {};
		if (opts?.sourceId) payload.source_id = opts.sourceId;
		if (opts?.graphId) payload.graph_id = opts.graphId;
		return bubuClient.post('/api/v1/topology-edges/sync-from-cmdb/', payload);
	},
};
