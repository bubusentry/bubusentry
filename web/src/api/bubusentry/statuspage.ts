import { Session } from '/@/utils/storage';
import bubuClient, { publicBubuClient } from './client';
import type { PaginatedResponse } from './workspace';

export type StatusPageAccessMode = 'public' | 'password' | 'authenticated';
export type ComponentStatus = 'operational' | 'degraded' | 'partial_outage' | 'major_outage' | 'maintenance';
export type NoticeStatus = 'investigating' | 'identified' | 'monitoring' | 'resolved' | 'scheduled';
export type NoticeImpact = 'none' | 'minor' | 'major' | 'critical' | 'maintenance';

export interface StatusPageItem {
	id: number;
	workspace: number;
	name: string;
	slug: string;
	title: string;
	subtitle: string;
	logo_url: string;
	theme_color: string;
	footer_text: string;
	access_mode: StatusPageAccessMode;
	has_password: boolean;
	auto_show_maintenance: boolean;
	email_channel: number | null;
	email_channel_name: string;
	rss_enabled: boolean;
	is_active: boolean;
	public_url: string;
	rss_url: string;
	component_count: number;
	active_notice_count: number;
	subscriber_count: number;
	created_at: string;
	updated_at: string;
}

export interface StatusComponentItem {
	id: number;
	workspace: number;
	status_page: number;
	group_name: string;
	name: string;
	description: string;
	status: ComponentStatus;
	status_label: string;
	sort_order: number;
	is_active: boolean;
}

export interface StatusNoticeUpdateItem {
	id: number;
	status: NoticeStatus;
	status_label: string;
	message: string;
	is_public?: boolean;
	created_by_name?: string;
	created_at: string;
}

export interface StatusDeliverySummary {
	publish_version: number;
	pending: number;
	sending: number;
	success: number;
	failed: number;
	skipped: number;
	unknown: number;
}

export interface StatusDeliveryItem {
	id: number;
	publish_version: number;
	revision?: number;
	subscriber_id: number | null;
	subscriber_type: 'webhook' | 'email';
	subscriber_target: string;
	status: 'pending' | 'sending' | 'success' | 'failed' | 'skipped' | 'unknown';
	status_label: string;
	attempt_count: number;
	auto_retry_disabled?: boolean;
	error_msg: string;
	lease_expires_at: string | null;
	attempted_at: string | null;
	created_at: string;
}

export interface StatusNoticeItem {
	id: number;
	workspace: number;
	status_page: number;
	linked_incident: number | null;
	linked_incident_no: string;
	title: string;
	status: NoticeStatus;
	status_label: string;
	impact: NoticeImpact;
	impact_label: string;
	affected_components_info: Array<{ id: number; name: string; group_name: string; status: string }>;
	is_published: boolean;
	revision?: number;
	publish_version?: number;
	delivery_summary?: StatusDeliverySummary;
	started_at: string;
	resolved_at: string | null;
	updates?: StatusNoticeUpdateItem[];
	public_updates?: StatusNoticeUpdateItem[];
	update_count?: number;
	latest_update_message?: string;
	created_at: string;
}

export interface StatusSubscriberItem {
	id: number;
	workspace: number;
	status_page: number;
	channel_type: 'webhook' | 'email';
	target: string;
	secret_preview: string;
	is_active: boolean;
	created_at: string;
}

export interface PublicStatusBarItem {
	date: string;
	status: ComponentStatus;
	downtime_minutes: number;
	uptime_pct: number;
	notice_count: number;
}

export interface PublicStatusPayload {
	slug: string;
	title: string;
	subtitle: string;
	logo_url: string;
	theme_color: string;
	footer_text: string;
	access_mode: StatusPageAccessMode;
	rss_enabled: boolean;
	rss_url: string;
	overall: { status: ComponentStatus; label: string };
	components: Array<{
		id: number;
		group_name: string;
		name: string;
		description: string;
		status: ComponentStatus;
		status_label: string;
		uptime_90d_pct: number;
		bars: PublicStatusBarItem[];
	}>;
	active_notices: Array<{
		id: number;
		title: string;
		status: NoticeStatus;
		status_label: string;
		impact: NoticeImpact;
		impact_label: string;
		affected_components: string[];
		started_at: string;
		resolved_at: string | null;
		updates: StatusNoticeUpdateItem[];
	}>;
	recent_notices: PublicStatusPayload['active_notices'];
	maintenance_windows: Array<{
		id: number;
		title: string;
		reason: string;
		mode: string;
		active_now: boolean;
		next_start: string | null;
		next_end: string | null;
		timezone: string;
	}>;
	generated_at: string;
}

export const statusPageApi = {
	listPages(params?: Record<string, any>): Promise<PaginatedResponse<StatusPageItem>> {
		return bubuClient.get('/api/v1/status-pages/pages/', { params });
	},
	createPage(data: Record<string, any>): Promise<StatusPageItem> {
		return bubuClient.post('/api/v1/status-pages/pages/', data);
	},
	updatePage(id: number, data: Record<string, any>): Promise<StatusPageItem> {
		return bubuClient.patch(`/api/v1/status-pages/pages/${id}/`, data);
	},
	removePage(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/status-pages/pages/${id}/`);
	},
	polishDraft(data: {
		incident_id: number;
		component_ids?: number[];
		status?: NoticeStatus;
	}): Promise<{
		title: string;
		message: string;
		suggested_status: NoticeStatus;
		suggested_impact: NoticeImpact | '';
		used_ai: boolean;
		provider_name: string;
	}> {
		return bubuClient.post('/api/v1/status-pages/pages/polish-draft/', data, { timeout: 60000 });
	},
	listComponents(params?: Record<string, any>): Promise<PaginatedResponse<StatusComponentItem>> {
		return bubuClient.get('/api/v1/status-pages/components/', { params });
	},
	createComponent(data: Partial<StatusComponentItem>): Promise<StatusComponentItem> {
		return bubuClient.post('/api/v1/status-pages/components/', data);
	},
	updateComponent(id: number, data: Partial<StatusComponentItem>): Promise<StatusComponentItem> {
		return bubuClient.patch(`/api/v1/status-pages/components/${id}/`, data);
	},
	removeComponent(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/status-pages/components/${id}/`);
	},
	listNotices(params?: Record<string, any>): Promise<PaginatedResponse<StatusNoticeItem>> {
		return bubuClient.get('/api/v1/status-pages/notices/', { params });
	},
	getNotice(id: number): Promise<StatusNoticeItem> {
		return bubuClient.get(`/api/v1/status-pages/notices/${id}/`);
	},
	createNotice(data: Record<string, any>): Promise<StatusNoticeItem> {
		return bubuClient.post('/api/v1/status-pages/notices/', data);
	},
	updateNotice(id: number, data: Record<string, any>): Promise<StatusNoticeItem> {
		return bubuClient.patch(`/api/v1/status-pages/notices/${id}/`, data);
	},
	addNoticeUpdate(
		id: number,
		data: {
			status?: NoticeStatus;
			message: string;
			sync_component_status?: boolean;
			notify_subscribers?: boolean;
			expected_revision?: number;
		}
	): Promise<
		StatusNoticeItem & {
			subscriber_delivery?: {
				publish_version?: number;
				queued?: number;
				task_enqueued?: boolean | null;
				enqueue_error?: string;
				sent?: number;
				failed?: number;
			};
		}
	> {
		return bubuClient.post(`/api/v1/status-pages/notices/${id}/add-update/`, data);
	},
	listNoticeDeliveries(
		noticeId: number,
		params?: Record<string, any>
	): Promise<PaginatedResponse<StatusDeliveryItem>> {
		return bubuClient.get(`/api/v1/status-pages/notices/${noticeId}/deliveries/`, { params });
	},
	resolveNoticeDelivery(
		noticeId: number,
		data: {
			delivery_id: number;
			action: 'confirm_sent' | 'mark_failed' | 'retry';
			reason?: string;
			expected_revision?: number;
		}
	): Promise<{
		id: number;
		status: string;
		revision?: number;
		error_msg: string;
		enqueued: boolean | null;
		enqueue_error: string;
		message: string;
	}> {
		return bubuClient.post(`/api/v1/status-pages/notices/${noticeId}/resolve-delivery/`, data);
	},
	removeNotice(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/status-pages/notices/${id}/`);
	},
	listSubscribers(params?: Record<string, any>): Promise<PaginatedResponse<StatusSubscriberItem>> {
		return bubuClient.get('/api/v1/status-pages/subscribers/', { params });
	},
	createSubscriber(data: Record<string, any>): Promise<StatusSubscriberItem> {
		return bubuClient.post('/api/v1/status-pages/subscribers/', data);
	},
	updateSubscriber(id: number, data: Record<string, any>): Promise<StatusSubscriberItem> {
		return bubuClient.patch(`/api/v1/status-pages/subscribers/${id}/`, data);
	},
	removeSubscriber(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/status-pages/subscribers/${id}/`);
	},
	testSubscriber(id: number): Promise<{ ok: boolean; detail: string; channel_type: string; target: string }> {
		return bubuClient.post(`/api/v1/status-pages/subscribers/${id}/test/`);
	},
};

export const publicStatusApi = {
	fetch(slug: string, unlockToken = ''): Promise<PublicStatusPayload> {
		const headers: Record<string, string> = {};
		const jwt = Session.get('token');
		if (jwt) headers.Authorization = `JWT ${jwt}`;
		if (unlockToken) headers['X-Status-Token'] = unlockToken;
		return publicBubuClient.get(`/api/v1/public/status/${slug}/`, { headers }).then((r) => r.data);
	},
	unlock(slug: string, password: string): Promise<{ ok: boolean; token: string }> {
		return publicBubuClient.post(`/api/v1/public/status/${slug}/unlock/`, { password }).then((r) => r.data);
	},
	subscribe(
		slug: string,
		data: { channel_type: 'webhook' | 'email'; target: string },
		unlockToken = ''
	): Promise<{ ok: boolean; created: boolean }> {
		const headers: Record<string, string> = {};
		const jwt = Session.get('token');
		if (jwt) headers.Authorization = `JWT ${jwt}`;
		if (unlockToken) headers['X-Status-Token'] = unlockToken;
		return publicBubuClient.post(`/api/v1/public/status/${slug}/subscribe/`, data, { headers }).then((r) => r.data);
	},
};
