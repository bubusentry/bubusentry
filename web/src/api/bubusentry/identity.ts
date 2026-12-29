import bubuClient, { publicBubuClient } from './client';
import type { PaginatedResponse } from './workspace';
import { request } from '/@/utils/service';

export interface IdentityPluginField {
	key: string;
	label: string;
	type: 'text' | 'password' | 'select';
	required?: boolean;
	default?: string;
	placeholder?: string;
	options?: Array<{ label: string; value: string }>;
}

export interface IdentityPluginSpec {
	plugin_type: string;
	display_name: string;
	description: string;
	category: string;
	im_profile_field: string;
	supports_directory_sync: boolean;
	supports_sso: boolean;
	supports_login_code: boolean;
	sensitive_keys: string[];
	config_schema: IdentityPluginField[];
}

export interface IdentityProviderItem {
	id: number;
	name: string;
	plugin_type: string;
	plugin_display_name: string;
	description: string;
	is_active: boolean;
	config_json: Record<string, any>;
	sync_enabled: boolean;
	sync_interval_minutes: number;
	root_dept_name: string;
	match_priority: string[];
	auto_create_users: boolean;
	auto_update_users: boolean;
	default_role_ids: number[];
	departed_user_policy: 'keep' | 'disable';
	sso_enabled: boolean;
	sso_auto_create_user: boolean;
	login_code_enabled: boolean;
	supports_sso: boolean;
	supports_login_code: boolean;
	im_profile_field: string;
	synced_dept_count: number;
	synced_user_count: number;
	departed_user_count: number;
	last_sync_at: string | null;
	last_sync_status: string;
	last_sync_summary: Record<string, any>;
	created_at: string;
	updated_at: string;
}

export interface IdentitySyncRunItem {
	id: number;
	provider: number;
	provider_name: string;
	plugin_type: string;
	trigger_mode: 'manual' | 'dry_run' | 'scheduled';
	status: 'running' | 'succeeded' | 'failed';
	triggered_by: number | null;
	triggered_by_name: string;
	stats_json: Record<string, any>;
	diff_preview_json: {
		depts_to_create?: any[];
		depts_to_update?: any[];
		users_to_create?: any[];
		users_to_match?: any[];
		users_to_update?: any[];
		users_departed?: any[];
	};
	warnings_json: string[];
	error_message: string;
	started_at: string;
	finished_at: string | null;
}

export interface ExternalUserMappingItem {
	id: number;
	provider: number;
	provider_name: string;
	plugin_type: string;
	external_user_id: string;
	union_id: string;
	user: number;
	username: string;
	user_name: string;
	mobile: string;
	email: string;
	dept_name: string;
	is_active: boolean;
	is_departed: boolean;
	synced_at: string;
}

export interface SystemLoginPolicy {
	allow_password_login: boolean;
	allow_mobile_password_login: boolean;
	allow_email_password_login: boolean;
	allow_mobile_code_login: boolean;
	login_code_ttl_seconds: number;
	login_code_cooldown_seconds: number;
	sso_default_redirect_path: string;
	updated_at?: string;
}

export interface PublicAuthOptions {
	allow_password_login: boolean;
	allow_mobile_password_login: boolean;
	allow_email_password_login: boolean;
	allow_mobile_code_login: boolean;
	login_code_cooldown_seconds: number;
	sso_default_redirect_path: string;
	sso_providers: Array<{ id: number; name: string; plugin_type: string; display_name: string }>;
	code_providers: Array<{ id: number; name: string; plugin_type: string; display_name: string }>;
}

export const identityApi = {
	listSystemRoles(limit = 100): Promise<any> {
		return request({ url: '/api/system/role/', method: 'get', params: { limit } });
	},
	listPlugins(): Promise<{ results: IdentityPluginSpec[] }> {
		return bubuClient.get('/api/v1/identity/providers/plugins/');
	},
	listProviders(params?: Record<string, any>): Promise<PaginatedResponse<IdentityProviderItem>> {
		return bubuClient.get('/api/v1/identity/providers/', { params });
	},
	createProvider(data: Partial<IdentityProviderItem>): Promise<IdentityProviderItem> {
		return bubuClient.post('/api/v1/identity/providers/', data);
	},
	updateProvider(id: number, data: Partial<IdentityProviderItem>): Promise<IdentityProviderItem> {
		return bubuClient.patch(`/api/v1/identity/providers/${id}/`, data);
	},
	deleteProvider(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/identity/providers/${id}/`);
	},
	testConnection(
		id: number,
		config_json?: Record<string, any>
	): Promise<{ ok: boolean; detail: string; meta?: Record<string, any> }> {
		return bubuClient.post(`/api/v1/identity/providers/${id}/test-connection/`, {
			...(config_json ? { config_json } : {}),
		});
	},
	dryRun(id: number): Promise<IdentitySyncRunItem> {
		return bubuClient.post(`/api/v1/identity/providers/${id}/dry-run/`, undefined, { timeout: 120000 });
	},
	syncNow(id: number, asyncMode = false): Promise<IdentitySyncRunItem> {
		return bubuClient.post(`/api/v1/identity/providers/${id}/sync/`, { async: asyncMode }, { timeout: 180000 });
	},
	listUserMappings(
		id: number,
		params?: Record<string, any>
	): Promise<PaginatedResponse<ExternalUserMappingItem>> {
		return bubuClient.get(`/api/v1/identity/providers/${id}/user-mappings/`, { params });
	},
	listSyncRuns(params?: Record<string, any>): Promise<PaginatedResponse<IdentitySyncRunItem>> {
		return bubuClient.get('/api/v1/identity/sync-runs/', { params });
	},
	getLoginPolicy(): Promise<SystemLoginPolicy> {
		return bubuClient.get('/api/v1/identity/login-policy/');
	},
	updateLoginPolicy(data: Partial<SystemLoginPolicy>): Promise<SystemLoginPolicy> {
		return bubuClient.patch('/api/v1/identity/login-policy/', data);
	},
	updateUserImBinding(
		userId: number,
		data: {
			external_identities?: Record<string, string>;
			wecom_userid?: string;
			feishu_userid?: string;
			dingtalk_userid?: string;
		}
	): Promise<any> {
		return bubuClient.post(`/api/system/user/${userId}/im-binding/`, data);
	},
};

export const publicAuthApi = {
	async getOptions(): Promise<PublicAuthOptions> {
		const res = await publicBubuClient.get('/api/v1/identity/auth/options/');
		return res.data;
	},
	async sendMobileCode(mobile: string, provider_id?: number | null): Promise<any> {
		const res = await publicBubuClient.post('/api/v1/identity/auth/send-code/', {
			mobile,
			...(provider_id ? { provider_id } : {}),
		});
		return res.data;
	},
	async mobileCodeLogin(mobile: string, code: string): Promise<any> {
		const res = await publicBubuClient.post('/api/v1/identity/auth/mobile-code-login/', { mobile, code });
		return res.data;
	},
	async getSsoAuthorize(providerId: number, redirectUri: string): Promise<{ authorize_url: string; state: string }> {
		const res = await publicBubuClient.get(`/api/v1/identity/auth/sso/${providerId}/authorize/`, {
			params: { redirect_uri: redirectUri },
		});
		return res.data;
	},
	async submitSsoCallback(providerId: number, payload: { code: string; state: string; redirect_uri: string }): Promise<any> {
		const res = await publicBubuClient.post(`/api/v1/identity/auth/sso/${providerId}/callback/`, payload);
		return res.data;
	},
};
