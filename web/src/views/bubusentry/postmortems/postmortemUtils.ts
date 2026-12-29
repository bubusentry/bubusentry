export interface SelectableUser {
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

export interface OrgTeamBrief {
	id: number;
	workspace_id: number;
	name: string;
	effective_user_ids: number[];
}

export function encodeAssigneeTarget(item: {
	assignee?: number | null;
	assignee_team?: number | null;
	assignee_dept?: number | null;
}): string {
	if (item.assignee) return `user:${item.assignee}`;
	if (item.assignee_team) return `team:${item.assignee_team}`;
	if (item.assignee_dept) return `dept:${item.assignee_dept}`;
	return '';
}

export function decodeAssigneeTarget(val: string): {
	assignee: number | null;
	assignee_team: number | null;
	assignee_dept: number | null;
} {
	if (!val) return { assignee: null, assignee_team: null, assignee_dept: null };
	const [kind, rawId] = val.split(':');
	const numId = Number(rawId);
	if (!numId) return { assignee: null, assignee_team: null, assignee_dept: null };
	if (kind === 'user') return { assignee: numId, assignee_team: null, assignee_dept: null };
	if (kind === 'team') return { assignee: null, assignee_team: numId, assignee_dept: null };
	if (kind === 'dept') return { assignee: null, assignee_team: null, assignee_dept: numId };
	return { assignee: null, assignee_team: null, assignee_dept: null };
}
