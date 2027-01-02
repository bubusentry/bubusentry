import bubuClient from './client';
import type { PaginatedResponse } from './workspace';

export interface OnCallLayerItem {
	id: number;
	schedule: number;
	name: string;
	priority: number;
	rotation_type: 'daily' | 'weekly';
	rotation_interval: number;
	handoff_hour: number;
	start_time: string;
	end_time: string | null;
	user_ids: number[];
	users_info: Array<{ id: number; username: string; name: string }>;
}

export interface OnCallScheduleItem {
	id: number;
	workspace: number;
	team: number | null;
	team_name: string;
	name: string;
	description: string;
	timezone_name: string;
	notify_channel_ids?: number[];
	notify_channels_info?: Array<{ id: number; name: string; channel_type: string; is_active?: boolean }>;
	is_active: boolean;
	layers: OnCallLayerItem[];
	current_oncall: {
		user_id: number;
		user: { id: number; username: string; name: string };
		source: 'override' | 'layer';
		layer_name: string;
	} | null;
}

export interface OnCallCalendarDay {
	date: string;
	weekday: string;
	handoff_hour?: number;
	primary_user: { id: number; username: string; name: string } | null;
	is_override: boolean;
	override_id?: number | null;
	override_reason: string;
	override_starts_at?: string | null;
	override_ends_at?: string | null;
	layers: Array<{ layer_id?: number; layer_name: string; user: { id: number; username: string; name: string } }>;
}

export type EscalationTargetType = 'schedule' | 'team' | 'dept' | 'role' | 'users';

export interface EscalationStepItem {
	id?: number;
	step_order: number;
	delay_minutes: number;
	target_type: EscalationTargetType;
	schedule?: number | null;
	schedule_name?: string;
	target_team?: number | null;
	target_team_name?: string;
	target_dept_ids?: number[];
	target_depts_info?: Array<{ id: number; name: string; full_name: string }>;
	target_role_ids?: number[];
	target_roles_info?: Array<{ id: number; name: string; key: string }>;
	target_user_ids: number[];
	notify_channel_ids: number[];
}

export interface EscalationPolicyItem {
	id: number;
	workspace: number;
	team: number | null;
	team_name: string;
	name: string;
	description: string;
	repeat_times: number;
	repeat_interval_minutes?: number;
	is_active: boolean;
	steps: EscalationStepItem[];
}

export interface TimeWindowItem {
	start: string;
	end: string;
}

export interface ServiceCalendarExceptionItem {
	id: number;
	calendar: number;
	date: string;
	exception_type: 'off' | 'work';
	name: string;
	custom_time_windows: TimeWindowItem[];
	created_at: string;
}

export interface ServiceCalendarItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	timezone_name: string;
	work_days: number[];
	time_windows: TimeWindowItem[];
	is_active: boolean;
	exception_count: number;
	current_status?: {
		matched: boolean;
		local_time: string;
		timezone: string;
		reason: string;
	};
	exceptions?: ServiceCalendarExceptionItem[];
	created_at: string;
	updated_at: string;
}

export interface MyShiftBlock {
	schedule_id: number;
	schedule_name: string;
	team_name: string;
	timezone_name: string;
	handoff_hour: number;
	start_date: string;
	end_date: string;
	days_count: number;
	role: 'primary' | 'backup';
	layer_name: string;
	is_override: boolean;
	override_reason: string;
}

export interface MyShiftsResponse {
	user_id: number;
	days: number;
	active_now: Array<{
		schedule_id: number;
		schedule_name: string;
		team_name: string;
		source: 'override' | 'layer';
		layer_name: string;
		override_reason: string;
	}>;
	summary: {
		active_schedule_count: number;
		upcoming_shift_count: number;
		primary_days: number;
		backup_days: number;
	};
	shifts: MyShiftBlock[];
}

export interface ChannelPluginFieldSpec {
	key: string;
	label: string;
	field_type: 'text' | 'password' | 'select' | 'number' | 'textarea' | 'switch' | 'session_picker';
	required: boolean;
	placeholder: string;
	default: any;
	options: Array<{ label: string; value: any }>;
	help_text: string;
	sensitive: boolean;
	col_span: number;
}

export interface IdentityProviderMeta {
	provider: string;
	label: string;
	placeholder?: string;
	accent_color?: string;
	legacy_field?: string;
	plugin_types?: string[];
}

export interface ChannelPluginManifest {
	channel_type: string;
	name: string;
	description: string;
	mode: 'stateless' | 'long_connection';
	capabilities: string[];
	config_schema: ChannelPluginFieldSpec[];
	builtin: boolean;
	version: string;
	platform?: string;
	identity_provider?: string;
	identity_provider_label?: string;
	identity_provider_placeholder?: string;
	accent_color?: string;
	badge?: string;
	icon?: 'chat' | 'robot' | 'mail' | 'webhook' | 'sms' | 'voice';
	callback_slug?: string;
	callback_url_template?: string;
	callback_label?: string;
}

export interface GatewaySessionItem {
	chat_id: string;
	chat_type: number;
	label: string;
	last_from?: string;
	last_seen_at?: string;
}

export interface ChannelGatewayStateItem {
	status: 'offline' | 'connecting' | 'connected' | 'reconnecting' | 'error';
	online: boolean;
	last_heartbeat_at: string | null;
	last_error: string;
	discovered_sessions: GatewaySessionItem[];
}

export interface NotificationTemplateItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	event_type: 'all' | 'incident.triggered' | 'incident.escalated' | 'incident.acknowledged' | 'incident.resolved';
	channel_type: string;
	content: string;
	is_active: boolean;
	created_at: string;
	updated_at: string;
}

export interface NotificationChannelItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	channel_type: string;
	plugin_mode?: 'stateless' | 'long_connection';
	plugin_platform?: string;
	plugin_capabilities?: string[];
	callback_url_template?: string;
	callback_label?: string;
	masked_config: Record<string, any>;
	gateway_state?: ChannelGatewayStateItem | null;
	template?: number | null;
	template_name?: string;
	template_override: string;
	is_active: boolean;
	created_at: string;
}

export type NotificationDeliveryStatus = 'pending' | 'accepted' | 'success' | 'failed' | 'unknown' | 'skipped';

export interface NotificationLogItem {
	id: number;
	incident: number | null;
	incident_no: string;
	channel: number | null;
	channel_name: string;
	channel_type: string;
	recipient: string;
	status: NotificationDeliveryStatus;
	status_label?: string;
	external_message_id?: string;
	delivery_evidence_json?: Record<string, any>;
	verified_by_name?: string;
	verified_at?: string | null;
	verification_note?: string;
	can_verify?: boolean;
	response_body: string;
	retry_count: number;
	created_at: string;
}

export interface EscalationSimulationResult {
	dry_run: boolean;
	policy_id: number;
	policy_name: string;
	policy_active: boolean;
	repeat_enabled: boolean;
	repeat_limit: number;
	at_time: string;
	severity: string;
	calendar_check: {
		calendar_id: number;
		calendar_name: string;
		match_mode: string;
		in_hours: boolean;
		matched: boolean;
		reason: string;
		local_time: string;
	} | null;
	total_steps: number;
	reachable_steps: number;
	total_unique_recipients: number;
	warnings: string[];
	steps: Array<{
		step_order: number;
		wait_minutes: number;
		offset_minutes: number;
		simulated_at: string;
		target_type: string;
		target_label: string;
		resolution_source: string;
		source_detail: string;
		resolved_users: Array<{ id: number; username: string; name: string }>;
		channel_deliveries: Array<{
			channel_id: number;
			channel_name: string;
			channel_type: string;
			will_deliver: boolean;
			delivered_users: Array<{ id: number; username: string; name: string }>;
			skipped_users: Array<{ user: string; reason: string }>;
			skip_reason: string;
		}>;
		will_notify_any: boolean;
		step_summary: string;
	}>;
}

export const oncallApi = {
	listSchedules(params?: Record<string, any>): Promise<PaginatedResponse<OnCallScheduleItem>> {
		return bubuClient.get('/api/v1/oncall/schedules/', { params });
	},
	createSchedule(data: Partial<OnCallScheduleItem>): Promise<OnCallScheduleItem> {
		return bubuClient.post('/api/v1/oncall/schedules/', data);
	},
	updateSchedule(id: number, data: Partial<OnCallScheduleItem>): Promise<OnCallScheduleItem> {
		return bubuClient.patch(`/api/v1/oncall/schedules/${id}/`, data);
	},
	removeSchedule(id: number) {
		return bubuClient.delete(`/api/v1/oncall/schedules/${id}/`);
	},
	calendar(
		scheduleId: number,
		daysOrParams: number | { start?: string; days?: number } = 42
	): Promise<{ schedule_id: number; schedule_name: string; days: OnCallCalendarDay[] }> {
		const params = typeof daysOrParams === 'number' ? { days: daysOrParams } : daysOrParams;
		return bubuClient.get(`/api/v1/oncall/schedules/${scheduleId}/calendar/`, { params });
	},
	createLayer(scheduleId: number, data: Partial<OnCallLayerItem>) {
		return bubuClient.post(`/api/v1/oncall/schedules/${scheduleId}/layers/`, data);
	},
	updateLayer(scheduleId: number, layerId: number, data: Partial<OnCallLayerItem>) {
		return bubuClient.patch(`/api/v1/oncall/schedules/${scheduleId}/layers/${layerId}/`, data);
	},
	removeLayer(scheduleId: number, layerId: number) {
		return bubuClient.delete(`/api/v1/oncall/schedules/${scheduleId}/layers/${layerId}/`);
	},
	listOverrides(scheduleId: number) {
		return bubuClient.get(`/api/v1/oncall/schedules/${scheduleId}/overrides/`);
	},
	createOverride(scheduleId: number, data: { user_id: number; starts_at: string; ends_at: string; reason: string }) {
		return bubuClient.post(`/api/v1/oncall/schedules/${scheduleId}/overrides/`, data);
	},
	updateOverride(
		scheduleId: number,
		overrideId: number,
		data: { user_id?: number; starts_at?: string; ends_at?: string; reason?: string }
	) {
		return bubuClient.patch(`/api/v1/oncall/schedules/${scheduleId}/overrides/${overrideId}/`, data);
	},
	removeOverride(scheduleId: number, overrideId: number) {
		return bubuClient.delete(`/api/v1/oncall/schedules/${scheduleId}/overrides/${overrideId}/`);
	},
	listPolicies(params?: Record<string, any>): Promise<PaginatedResponse<EscalationPolicyItem>> {
		return bubuClient.get('/api/v1/oncall/escalation-policies/', { params });
	},
	createPolicy(data: Partial<EscalationPolicyItem>): Promise<EscalationPolicyItem> {
		return bubuClient.post('/api/v1/oncall/escalation-policies/', data);
	},
	updatePolicy(id: number, data: Partial<EscalationPolicyItem>): Promise<EscalationPolicyItem> {
		return bubuClient.patch(`/api/v1/oncall/escalation-policies/${id}/`, data);
	},
	removePolicy(id: number) {
		return bubuClient.delete(`/api/v1/oncall/escalation-policies/${id}/`);
	},
	simulatePolicy(
		id: number,
		data: {
			at_time?: string;
			severity?: string;
			calendar_id?: number | null;
			calendar_match_mode?: 'always' | 'in_hours' | 'off_hours';
			extra_channel_ids?: number[];
		}
	): Promise<EscalationSimulationResult> {
		return bubuClient.post(`/api/v1/oncall/escalation-policies/${id}/simulate/`, data);
	},
	myShifts(params?: { days?: number; start?: string; user_id?: number }): Promise<MyShiftsResponse> {
		return bubuClient.get('/api/v1/oncall/schedules/my-shifts/', { params });
	},
	downloadMyShiftsIcs(days = 60): Promise<Blob> {
		return bubuClient.get('/api/v1/oncall/schedules/my-shifts-ics/', {
			params: { days },
			responseType: 'blob',
		});
	},
	listCalendars(params?: Record<string, any>): Promise<PaginatedResponse<ServiceCalendarItem>> {
		return bubuClient.get('/api/v1/oncall/calendars/', { params });
	},
	createCalendar(data: Partial<ServiceCalendarItem>): Promise<ServiceCalendarItem> {
		return bubuClient.post('/api/v1/oncall/calendars/', data);
	},
	updateCalendar(id: number, data: Partial<ServiceCalendarItem>): Promise<ServiceCalendarItem> {
		return bubuClient.patch(`/api/v1/oncall/calendars/${id}/`, data);
	},
	removeCalendar(id: number) {
		return bubuClient.delete(`/api/v1/oncall/calendars/${id}/`);
	},
	checkCalendar(
		id: number,
		at?: string
	): Promise<{ calendar_id: number; calendar_name: string; matched: boolean; local_time: string; reason: string }> {
		return bubuClient.get(`/api/v1/oncall/calendars/${id}/check/`, { params: at ? { at } : undefined });
	},
	listCalendarExceptions(
		calendarId: number,
		params?: Record<string, any>
	): Promise<PaginatedResponse<ServiceCalendarExceptionItem>> {
		return bubuClient.get(`/api/v1/oncall/calendars/${calendarId}/exceptions/`, { params });
	},
	createCalendarException(
		calendarId: number,
		data: { date: string; exception_type: 'off' | 'work'; name?: string; custom_time_windows?: TimeWindowItem[] }
	): Promise<ServiceCalendarExceptionItem> {
		return bubuClient.post(`/api/v1/oncall/calendars/${calendarId}/exceptions/`, data);
	},
	updateCalendarException(
		calendarId: number,
		exceptionId: number,
		data: Partial<ServiceCalendarExceptionItem>
	): Promise<ServiceCalendarExceptionItem> {
		return bubuClient.patch(`/api/v1/oncall/calendars/${calendarId}/exceptions/${exceptionId}/`, data);
	},
	removeCalendarException(calendarId: number, exceptionId: number) {
		return bubuClient.delete(`/api/v1/oncall/calendars/${calendarId}/exceptions/${exceptionId}/`);
	},
};

export const notificationApi = {
	listPlugins(): Promise<{ results: ChannelPluginManifest[]; identity_providers?: IdentityProviderMeta[] }> {
		return bubuClient.get('/api/v1/notifications/channels/plugins/');
	},
	listIdentityProviders(): Promise<{ results: IdentityProviderMeta[] }> {
		return bubuClient.get('/api/v1/notifications/profiles/identity-providers/');
	},
	listTemplates(params?: Record<string, any>): Promise<PaginatedResponse<NotificationTemplateItem>> {
		return bubuClient.get('/api/v1/notifications/templates/', { params });
	},
	createTemplate(data: Partial<NotificationTemplateItem>): Promise<NotificationTemplateItem> {
		return bubuClient.post('/api/v1/notifications/templates/', data);
	},
	updateTemplate(id: number, data: Partial<NotificationTemplateItem>): Promise<NotificationTemplateItem> {
		return bubuClient.patch(`/api/v1/notifications/templates/${id}/`, data);
	},
	removeTemplate(id: number) {
		return bubuClient.delete(`/api/v1/notifications/templates/${id}/`);
	},
	previewTemplate(data: {
		content: string;
		event_type?: string;
		incident_id?: number | null;
	}): Promise<{ ok: boolean; rendered: string; error: string; context: Record<string, any> }> {
		return bubuClient.post('/api/v1/notifications/templates/preview/', data);
	},
	listChannels(params?: Record<string, any>): Promise<PaginatedResponse<NotificationChannelItem>> {
		return bubuClient.get('/api/v1/notifications/channels/', { params });
	},
	createChannel(data: Record<string, any>): Promise<NotificationChannelItem> {
		return bubuClient.post('/api/v1/notifications/channels/', data);
	},
	updateChannel(id: number, data: Record<string, any>): Promise<NotificationChannelItem> {
		return bubuClient.patch(`/api/v1/notifications/channels/${id}/`, data);
	},
	revealConfig(id: number): Promise<NotificationChannelItem & { config: Record<string, any> }> {
		return bubuClient.get(`/api/v1/notifications/channels/${id}/reveal-config/`);
	},
	removeChannel(id: number) {
		return bubuClient.delete(`/api/v1/notifications/channels/${id}/`);
	},
	testChannel(id: number): Promise<NotificationLogItem> {
		return bubuClient.post(`/api/v1/notifications/channels/${id}/test/`);
	},
	listLogs(params?: Record<string, any>): Promise<PaginatedResponse<NotificationLogItem>> {
		return bubuClient.get('/api/v1/notifications/logs/', { params });
	},
	retryLog(id: number): Promise<NotificationLogItem> {
		return bubuClient.post(`/api/v1/notifications/logs/${id}/retry/`);
	},
	verifyLog(
		id: number,
		data: { outcome: 'delivered' | 'failed'; note?: string; trigger_retry?: boolean }
	): Promise<{ log: NotificationLogItem; retried_log: NotificationLogItem | null }> {
		return bubuClient.post(`/api/v1/notifications/logs/${id}/verify/`, data);
	},
	listProfiles() {
		return bubuClient.get('/api/v1/notifications/profiles/');
	},
	saveProfile(data: {
		user_id?: number;
		external_identities?: Record<string, string>;
		wecom_userid?: string;
		dingtalk_userid?: string;
		feishu_userid?: string;
	}) {
		return bubuClient.post('/api/v1/notifications/profiles/', data);
	},
	getMyProfile(): Promise<{
		id: number;
		wecom_userid: string;
		dingtalk_userid: string;
		feishu_userid: string;
		external_identities?: Record<string, string>;
		preferences_json: {
			severity_channels: Record<string, string[]>;
			quiet_hours_enabled: boolean;
			quiet_start_time: string;
			quiet_end_time: string;
			timezone_name: string;
			quiet_bypass_severities: string[];
			quiet_skip_when_oncall: boolean;
		};
	}> {
		return bubuClient.get('/api/v1/notifications/profiles/me/');
	},
	updateMyProfile(data: Record<string, any>) {
		return bubuClient.patch('/api/v1/notifications/profiles/me/', data);
	},
};
