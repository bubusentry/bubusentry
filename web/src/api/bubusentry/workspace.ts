import bubuClient from './client';

export interface WorkspaceItem {
	id: number;
	name: string;
	slug: string;
	description: string;
	status: 'active' | 'disabled';
	settings: Record<string, any>;
	member_count: number;
	team_count: number;
	my_role: 'owner' | 'admin' | 'member' | 'viewer' | null;
	created_at: string;
	updated_at: string;
}

export type AlertHandleActionCode = 'process' | 'observe' | 'ignore' | 'close' | 'reopen' | 'batch_close';
export type WorkspaceRoleCode = 'owner' | 'admin' | 'member' | 'viewer';

export interface WorkspaceAlertPolicy {
	require_comment_actions: AlertHandleActionCode[];
	min_comment_length: number;
	comment_exempt_roles: WorkspaceRoleCode[];
	comment_exempt_rbac_role_ids: number[];
	edit_comment_roles: WorkspaceRoleCode[];
	edit_comment_rbac_role_ids: number[];
	allow_author_edit_own_comment: boolean;
	batch_close_roles: WorkspaceRoleCode[];
	batch_close_rbac_role_ids: number[];
	flapping_enabled?: boolean;
	flapping_window_minutes?: number;
	flapping_threshold?: number;
	flapping_cooldown_minutes?: number;
	flapping_suppress_notifications?: boolean;
}

export interface WorkspaceAlertCapabilities {
	role_code: WorkspaceRoleCode | null;
	can_view: boolean;
	can_handle: boolean;
	can_manage_labels: boolean;
	can_configure: boolean;
	can_batch_close: boolean;
	can_edit_action_comment: boolean;
	allow_author_edit_own_comment: boolean;
	is_comment_exempt: boolean;
	required_comment_actions: AlertHandleActionCode[];
	min_comment_length: number;
	policy: WorkspaceAlertPolicy;
}

export type ImCardActionCode =
	| 'ack'
	| 'resolve'
	| 'snooze'
	| 'reassign'
	| 'severity'
	| 'create_warroom'
	| 'ai_triage';

export interface WorkspaceImCardPolicy {
	show_cmdb_summary: boolean;
	show_recent_change: boolean;
	show_ai_summary: boolean;
	show_warroom_link: boolean;
	change_window_minutes: number;
	enabled_actions: ImCardActionCode[];
}

export interface WorkspaceWarRoomPolicy {
	auto_sync_members_on_reassign: boolean;
	auto_sync_members_on_escalate: boolean;
	rename_on_resolve: boolean;
	resolved_name_prefix: string;
	auto_archive_after_days: number;
}

export interface WorkspaceImCollabPolicyResponse {
	workspace_id: number;
	im_card_policy: WorkspaceImCardPolicy;
	warroom_policy: WorkspaceWarRoomPolicy;
	defaults: {
		im_card_policy: WorkspaceImCardPolicy;
		warroom_policy: WorkspaceWarRoomPolicy;
	};
	allowed_card_actions: ImCardActionCode[];
	capabilities: {
		can_configure: boolean;
	};
}

export interface WorkspaceRbacGrantItem {
	id?: string;
	subject_type: 'role' | 'dept';
	subject_id: number;
	role_code: 'viewer' | 'member' | 'admin';
	include_children?: boolean;
	note?: string;
	subject_name?: string;
	subject_key?: string;
	user_count?: number;
}

export interface WorkspacePermissionItem {
	workspace_id: number;
	name: string;
	slug: string;
	status: string;
	role_code: WorkspaceRoleCode;
	grant_source?: 'direct' | 'rbac_role' | 'rbac_dept' | 'superuser';
	capabilities?: WorkspaceAlertCapabilities;
}

export interface OrgDeptItem {
	id: number;
	name: string;
	key: string;
	parent: number | null;
	full_name: string;
	user_count: number;
	linked_teams: Array<{ id: number; name: string; workspace_id: number; workspace_name: string }>;
}

export interface OrgRoleItem {
	id: number;
	name: string;
	key: string;
	user_count: number;
	linked_teams: Array<{ id: number; name: string; workspace_id: number; workspace_name: string }>;
}

export interface OrgUserItem {
	id: number;
	username: string;
	name: string;
	email: string;
	mobile: string;
	dept_id: number | null;
	dept_name: string;
	role_ids: number[];
	role_names: string[];
}

export interface OrgSubjectMemberItem {
	id: number;
	username: string;
	name: string;
	email: string;
	mobile: string;
	dept_id: number | null;
	dept_name: string;
	is_direct: boolean;
	is_superuser: boolean;
	role_names: string[];
}

export interface OrgSubjectMembersResponse {
	subject_type: 'dept' | 'role';
	subject_id: number;
	subject_name: string;
	can_manage: boolean;
	members: OrgSubjectMemberItem[];
}

export interface OrgDirectoryResponse {
	depts: OrgDeptItem[];
	roles: OrgRoleItem[];
	users: OrgUserItem[];
	teams: Array<{
		id: number;
		workspace_id: number;
		name: string;
		linked_dept_ids: number[];
		linked_role_ids: number[];
		effective_user_ids: number[];
	}>;
}

export interface TeamItem {
	id: number;
	workspace: number;
	name: string;
	description: string;
	direct_member_ids?: number[];
	direct_members_info?: Array<{ id: number; username: string; name: string; is_leader: boolean }>;
	linked_dept_ids?: number[];
	linked_role_ids?: number[];
	linked_depts_info?: Array<{ id: number; name: string; full_name: string }>;
	linked_roles_info?: Array<{ id: number; name: string; key: string }>;
	member_count: number;
	effective_member_count?: number;
	created_at: string;
}

export interface WorkspaceMemberItem {
	id: number;
	workspace: number;
	role_code: 'owner' | 'admin' | 'member' | 'viewer';
	joined_at: string;
	user_info: {
		id: number;
		username: string;
		name: string;
		email: string | null;
		mobile: string | null;
	};
}

export interface TeamMemberItem {
	id: number;
	team: number;
	is_leader: boolean;
	joined_at: string;
	user_info: {
		id: number;
		username: string;
		name: string;
		email: string | null;
		mobile: string | null;
	};
}

export interface AvailableUserItem {
	id: number;
	username: string;
	name: string;
	email: string | null;
	mobile: string | null;
}

export interface PaginatedResponse<T> {
	count: number;
	next: string | null;
	previous: string | null;
	results: T[];
}

export const workspaceApi = {
	list(params?: Record<string, any>): Promise<PaginatedResponse<WorkspaceItem>> {
		return bubuClient.get('/api/v1/workspaces/', { params });
	},
	create(data: Partial<WorkspaceItem>): Promise<WorkspaceItem> {
		return bubuClient.post('/api/v1/workspaces/', data);
	},
	update(id: number, data: Partial<WorkspaceItem>): Promise<WorkspaceItem> {
		return bubuClient.patch(`/api/v1/workspaces/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/workspaces/${id}/`);
	},
	myPermissions(): Promise<{
		user: { id: number; username: string; name: string; is_superuser: boolean };
		workspaces: WorkspacePermissionItem[];
		teams: Array<{ team_id: number; workspace_id: number; name: string; is_leader: boolean }>;
	}> {
		return bubuClient.get('/api/v1/workspaces/my-permissions/');
	},
	listMembers(workspaceId: number, params?: Record<string, any>): Promise<PaginatedResponse<WorkspaceMemberItem>> {
		return bubuClient.get(`/api/v1/workspaces/${workspaceId}/members/`, { params });
	},
	addMember(workspaceId: number, data: { user_id: number; role_code: string }) {
		return bubuClient.post(`/api/v1/workspaces/${workspaceId}/members/`, data);
	},
	batchImportMembers(
		workspaceId: number,
		data: { dept_ids?: number[]; role_ids?: number[]; user_ids?: number[]; role_code: string }
	): Promise<{ added: number; skipped: number; total_matched: number }> {
		return bubuClient.post(`/api/v1/workspaces/${workspaceId}/members/batch-import/`, data);
	},
	updateMember(workspaceId: number, memberId: number, data: { role_code: string }) {
		return bubuClient.patch(`/api/v1/workspaces/${workspaceId}/members/${memberId}/`, data);
	},
	removeMember(workspaceId: number, memberId: number) {
		return bubuClient.delete(`/api/v1/workspaces/${workspaceId}/members/${memberId}/`);
	},
	listTeams(workspaceId: number, params?: Record<string, any>): Promise<PaginatedResponse<TeamItem>> {
		return bubuClient.get(`/api/v1/workspaces/${workspaceId}/teams/`, { params });
	},
	createTeam(
		workspaceId: number,
		data: {
			name: string;
			description?: string;
			member_user_ids?: number[];
			linked_dept_ids?: number[];
			linked_role_ids?: number[];
		}
	): Promise<TeamItem> {
		return bubuClient.post(`/api/v1/workspaces/${workspaceId}/teams/`, data);
	},
	updateTeam(
		workspaceId: number,
		teamId: number,
		data: {
			name?: string;
			description?: string;
			member_user_ids?: number[];
			linked_dept_ids?: number[];
			linked_role_ids?: number[];
		}
	): Promise<TeamItem> {
		return bubuClient.patch(`/api/v1/workspaces/${workspaceId}/teams/${teamId}/`, data);
	},
	removeTeam(workspaceId: number, teamId: number) {
		return bubuClient.delete(`/api/v1/workspaces/${workspaceId}/teams/${teamId}/`);
	},
	availableUsers(search = '', workspaceId?: number | null): Promise<{ results: AvailableUserItem[] }> {
		const params: Record<string, any> = {};
		if (search) params.search = search;
		if (workspaceId) params.workspace_id = workspaceId;
		return bubuClient.get('/api/v1/workspaces/available-users/', { params });
	},
	orgDirectory(workspaceId?: number | null): Promise<OrgDirectoryResponse> {
		return bubuClient.get('/api/v1/workspaces/org-directory/', {
			params: workspaceId ? { workspace_id: workspaceId } : {},
		});
	},
	listOrgSubjectMembers(
		subjectType: 'dept' | 'role',
		subjectId: number,
		workspaceId?: number | null
	): Promise<OrgSubjectMembersResponse> {
		const params: Record<string, any> = { subject_type: subjectType, subject_id: subjectId };
		if (workspaceId) params.workspace_id = workspaceId;
		return bubuClient.get('/api/v1/workspaces/org-directory/members/', { params });
	},
	addOrgSubjectMembers(
		subjectType: 'dept' | 'role',
		subjectId: number,
		userIds: number[]
	): Promise<OrgSubjectMembersResponse & { updated_count: number }> {
		return bubuClient.post('/api/v1/workspaces/org-directory/members/', {
			subject_type: subjectType,
			subject_id: subjectId,
			user_ids: userIds,
		});
	},
	removeOrgSubjectMember(
		subjectType: 'dept' | 'role',
		subjectId: number,
		userId: number
	): Promise<OrgSubjectMembersResponse & { removed: boolean }> {
		return bubuClient.delete('/api/v1/workspaces/org-directory/members/', {
			params: { subject_type: subjectType, subject_id: subjectId, user_id: userId },
		});
	},
	listTeamMembers(workspaceId: number, teamId: number): Promise<PaginatedResponse<TeamMemberItem>> {
		return bubuClient.get(`/api/v1/workspaces/${workspaceId}/teams/${teamId}/members/`);
	},
	addTeamMember(workspaceId: number, teamId: number, data: { user_id: number; is_leader?: boolean }) {
		return bubuClient.post(`/api/v1/workspaces/${workspaceId}/teams/${teamId}/members/`, data);
	},
	updateTeamMember(workspaceId: number, teamId: number, memberId: number, data: { is_leader: boolean }) {
		return bubuClient.patch(`/api/v1/workspaces/${workspaceId}/teams/${teamId}/members/${memberId}/`, data);
	},
	removeTeamMember(workspaceId: number, teamId: number, memberId: number) {
		return bubuClient.delete(`/api/v1/workspaces/${workspaceId}/teams/${teamId}/members/${memberId}/`);
	},
	getAlertPolicy(workspaceId: number): Promise<{
		workspace_id: number;
		policy: WorkspaceAlertPolicy;
		capabilities: WorkspaceAlertCapabilities;
	}> {
		return bubuClient.get(`/api/v1/workspaces/${workspaceId}/alert-policy/`);
	},
	updateAlertPolicy(
		workspaceId: number,
		policy: Partial<WorkspaceAlertPolicy>
	): Promise<{
		workspace_id: number;
		policy: WorkspaceAlertPolicy;
		capabilities: WorkspaceAlertCapabilities;
	}> {
		return bubuClient.patch(`/api/v1/workspaces/${workspaceId}/alert-policy/`, { policy });
	},
	getImCollabPolicy(workspaceId: number): Promise<WorkspaceImCollabPolicyResponse> {
		return bubuClient.get(`/api/v1/workspaces/${workspaceId}/im-collab-policy/`);
	},
	updateImCollabPolicy(
		workspaceId: number,
		payload: {
			im_card_policy?: Partial<WorkspaceImCardPolicy>;
			warroom_policy?: Partial<WorkspaceWarRoomPolicy>;
		}
	): Promise<WorkspaceImCollabPolicyResponse> {
		return bubuClient.patch(`/api/v1/workspaces/${workspaceId}/im-collab-policy/`, payload);
	},
	getRbacGrants(workspaceId: number): Promise<{
		workspace_id: number;
		grants: WorkspaceRbacGrantItem[];
		can_configure: boolean;
	}> {
		return bubuClient.get(`/api/v1/workspaces/${workspaceId}/rbac-grants/`);
	},
	updateRbacGrants(
		workspaceId: number,
		grants: WorkspaceRbacGrantItem[]
	): Promise<{
		workspace_id: number;
		grants: WorkspaceRbacGrantItem[];
		can_configure: boolean;
	}> {
		return bubuClient.put(`/api/v1/workspaces/${workspaceId}/rbac-grants/`, { grants });
	},
};

export type SavedViewPageType = 'alerts' | 'incidents';
export type SavedViewScope = 'personal' | 'workspace';

export interface SavedFilterViewItem {
	id: number;
	workspace: number;
	page_type: SavedViewPageType;
	scope: SavedViewScope;
	owner: number | null;
	owner_name: string;
	name: string;
	filters_json: Record<string, any>;
	is_pinned: boolean;
	can_edit: boolean;
	created_at: string;
	updated_at: string;
}

export const savedViewApi = {
	list(pageType: SavedViewPageType): Promise<SavedFilterViewItem[]> {
		return bubuClient.get('/api/v1/workspaces/saved-views/', {
			params: { page_type: pageType },
		});
	},
	create(data: {
		page_type: SavedViewPageType;
		scope: SavedViewScope;
		name: string;
		filters_json: Record<string, any>;
		is_pinned?: boolean;
	}): Promise<SavedFilterViewItem> {
		return bubuClient.post('/api/v1/workspaces/saved-views/', data);
	},
	update(
		id: number,
		data: Partial<{
			scope: SavedViewScope;
			name: string;
			filters_json: Record<string, any>;
			is_pinned: boolean;
		}>
	): Promise<SavedFilterViewItem> {
		return bubuClient.patch(`/api/v1/workspaces/saved-views/${id}/`, data);
	},
	remove(id: number): Promise<void> {
		return bubuClient.delete(`/api/v1/workspaces/saved-views/${id}/`);
	},
};
