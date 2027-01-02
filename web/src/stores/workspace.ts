import { defineStore } from 'pinia';
import { Local } from '/@/utils/storage';
import { clearRuleDraftPrefill } from '/@/utils/ruleDraftPrefill';
import { WORKSPACE_STORAGE_KEY } from '/@/api/bubusentry/client';
import {
	workspaceApi,
	type WorkspaceAlertCapabilities,
	type WorkspaceAlertPolicy,
	type WorkspacePermissionItem,
} from '/@/api/bubusentry/workspace';

const DEFAULT_POLICY: WorkspaceAlertPolicy = {
	require_comment_actions: ['process', 'close'],
	min_comment_length: 0,
	comment_exempt_roles: ['owner', 'admin'],
	comment_exempt_rbac_role_ids: [],
	edit_comment_roles: ['owner', 'admin'],
	edit_comment_rbac_role_ids: [],
	allow_author_edit_own_comment: false,
	batch_close_roles: ['owner', 'admin'],
	batch_close_rbac_role_ids: [],
	flapping_enabled: false,
	flapping_window_minutes: 15,
	flapping_threshold: 4,
	flapping_cooldown_minutes: 30,
	flapping_suppress_notifications: true,
};

/**
 * Fail-closed fallback capabilities used while loading, on fetch failure,
 * or when the signed-in user belongs to zero workspaces — prevents any
 * unauthorized write/handle/configure button from flashing before server confirmation.
 */
export const FALLBACK_CAPABILITIES: WorkspaceAlertCapabilities = {
	role_code: null,
	can_view: false,
	can_handle: false,
	can_manage_labels: false,
	can_configure: false,
	can_batch_close: false,
	can_edit_action_comment: false,
	allow_author_edit_own_comment: false,
	is_comment_exempt: false,
	required_comment_actions: ['process', 'close'],
	min_comment_length: 0,
	policy: DEFAULT_POLICY,
};

export const useWorkspaceStore = defineStore('bubusentryWorkspace', {
	state: () => ({
		currentUser: null as { id: number; username: string; name: string; is_superuser: boolean } | null,
		workspaces: [] as WorkspacePermissionItem[],
		activeWorkspaceId: (Local.get(WORKSPACE_STORAGE_KEY) as number | null) ?? null,
		loaded: false,
		error: false,
		revokedSelection: false,
		_fetchSeq: 0,
	}),
	getters: {
		/**
		 * Fail-closed active workspace lookup (R6):
		 * Never silently falls back to `workspaces[0]` when `activeWorkspaceId` is invalid,
		 * unauthorized, revoked, or when permissions have not loaded / failed to refresh.
		 */
		activeWorkspace(state): WorkspacePermissionItem | null {
			if (state.error || !state.loaded || state.activeWorkspaceId === null) {
				return null;
			}
			return state.workspaces.find((w) => w.workspace_id === state.activeWorkspaceId) ?? null;
		},
		activeCapabilities(): WorkspaceAlertCapabilities {
			return this.activeWorkspace?.capabilities ?? FALLBACK_CAPABILITIES;
		},
		isPlatformSuperuser(state): boolean {
			if (state.error || !state.loaded) return false;
			return Boolean(state.currentUser?.is_superuser);
		},
	},
	actions: {
		reset() {
			this._fetchSeq += 1;
			clearRuleDraftPrefill();
			this.currentUser = null;
			this.workspaces = [];
			this.activeWorkspaceId = null;
			this.loaded = false;
			this.error = false;
			this.revokedSelection = false;
			Local.remove(WORKSPACE_STORAGE_KEY);
		},
		async fetchPermissions() {
			const seq = ++this._fetchSeq;
			const prevActiveId = this.activeWorkspaceId;
			try {
				const res = await workspaceApi.myPermissions();
				if (seq !== this._fetchSeq) return;
				this.currentUser = res.user || null;
				this.workspaces = Array.isArray(res.workspaces) ? res.workspaces : [];
				this.error = false;
				this.loaded = true;
				if (this.workspaces.length > 0) {
					const prevExists = prevActiveId !== null && this.workspaces.some((w) => w.workspace_id === prevActiveId);
					if (prevExists) {
						this.activeWorkspaceId = prevActiveId;
						this.revokedSelection = false;
					} else if (prevActiveId !== null) {
						// Active or persisted workspace was revoked (mid-session OR after full-page reload):
						// NEVER silently switch to another workspace (R6)
						this.activeWorkspaceId = null;
						this.revokedSelection = true;
						Local.remove(WORKSPACE_STORAGE_KEY);
					} else {
						// Clean initial session bootstrap (no prior persisted or loaded selection): pick first authorized workspace
						this.activeWorkspaceId = this.workspaces[0].workspace_id;
						this.revokedSelection = false;
						Local.set(WORKSPACE_STORAGE_KEY, this.activeWorkspaceId);
					}
				} else {
					this.activeWorkspaceId = null;
					this.revokedSelection = prevActiveId !== null;
					Local.remove(WORKSPACE_STORAGE_KEY);
				}
			} catch {
				if (seq !== this._fetchSeq) return;
				this.currentUser = null;
				this.workspaces = [];
				this.activeWorkspaceId = null;
				this.error = true;
				this.loaded = true;
				this.revokedSelection = false;
				Local.remove(WORKSPACE_STORAGE_KEY);
			}
		},
		setActiveWorkspace(workspaceId: number | null): boolean {
			const prevId = this.activeWorkspaceId;
			if (workspaceId === null || workspaceId === undefined) {
				if (prevId !== null) clearRuleDraftPrefill();
				this.activeWorkspaceId = null;
				Local.remove(WORKSPACE_STORAGE_KEY);
				return false;
			}
			if (this.loaded && !this.workspaces.some((w) => w.workspace_id === workspaceId)) {
				clearRuleDraftPrefill();
				this.activeWorkspaceId = null;
				Local.remove(WORKSPACE_STORAGE_KEY);
				return false;
			}
			if (prevId !== workspaceId) {
				clearRuleDraftPrefill();
			}
			this.activeWorkspaceId = workspaceId;
			this.revokedSelection = false;
			Local.set(WORKSPACE_STORAGE_KEY, workspaceId);
			return true;
		},
	},
});
