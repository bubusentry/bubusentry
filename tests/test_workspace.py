import pytest

from apps.workspace.models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole


@pytest.mark.django_db
class TestWorkspaceIsolationAndRBAC:
    def test_create_workspace_auto_assigns_owner(self, client_for, alice, superuser):
        # Non-superuser cannot create platform workspaces (Sprint 18.5 Decision #1 & A2)
        denied = client_for(alice).post(
            "/api/v1/workspaces/",
            {"name": "Trade Engine", "slug": "trade-engine", "description": "Core trading"},
            format="json",
        )
        assert denied.status_code == 403

        client = client_for(superuser)
        resp = client.post(
            "/api/v1/workspaces/",
            {"name": "Trade Engine", "slug": "trade-engine", "description": "Core trading"},
            format="json",
        )
        assert resp.status_code == 201
        ws_id = resp.data["id"]
        assert resp.data["my_role"] == WorkspaceRole.OWNER
        assert WorkspaceMember.objects.filter(
            workspace_id=ws_id, user=superuser, role_code=WorkspaceRole.OWNER
        ).exists()

    def test_cross_workspace_list_isolation(self, client_for, alice, bob, workspace_a, workspace_b):
        alice_resp = client_for(alice).get("/api/v1/workspaces/")
        assert alice_resp.status_code == 200
        alice_ids = [item["id"] for item in alice_resp.data["results"]]
        assert alice_ids == [workspace_a.id]

        bob_resp = client_for(bob).get("/api/v1/workspaces/")
        assert bob_resp.status_code == 200
        bob_ids = [item["id"] for item in bob_resp.data["results"]]
        assert bob_ids == [workspace_b.id]

    def test_viewer_can_read_but_cannot_mutate_workspace_or_teams(
        self, client_for, viewer_user, workspace_a
    ):
        client = client_for(viewer_user)
        assert client.get(f"/api/v1/workspaces/{workspace_a.id}/").status_code == 200
        assert (
            client.patch(
                f"/api/v1/workspaces/{workspace_a.id}/",
                {"name": "Hacked"},
                format="json",
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/workspaces/{workspace_a.id}/teams/",
                {"name": "Unauthorized Team"},
                format="json",
            ).status_code
            == 403
        )

    def test_non_member_blocked_from_other_workspace_resources(
        self, client_for, alice, workspace_b
    ):
        client = client_for(alice)
        assert client.get(f"/api/v1/workspaces/{workspace_b.id}/").status_code == 404
        assert client.get(f"/api/v1/workspaces/{workspace_b.id}/teams/").status_code == 403
        assert (
            client.post(
                f"/api/v1/workspaces/{workspace_b.id}/teams/",
                {"name": "Sneaky Team"},
                format="json",
            ).status_code
            == 403
        )

    def test_team_and_team_member_workflow_and_validation(
        self, client_for, alice, bob, viewer_user, workspace_a
    ):
        client = client_for(alice)
        team_resp = client.post(
            f"/api/v1/workspaces/{workspace_a.id}/teams/",
            {"name": "SRE OnCall", "description": "Primary responders"},
            format="json",
        )
        assert team_resp.status_code == 201
        team_id = team_resp.data["id"]

        # Adding a system user directly to a team auto-enrolls them into the workspace as MEMBER
        auto_member = client.post(
            f"/api/v1/workspaces/{workspace_a.id}/teams/{team_id}/members/",
            {"user_id": bob.id, "is_leader": False},
            format="json",
        )
        assert auto_member.status_code == 201
        assert WorkspaceMember.objects.filter(workspace=workspace_a, user=bob).exists()

        # Duplicate team member must fail with 400
        dup_member = client.post(
            f"/api/v1/workspaces/{workspace_a.id}/teams/{team_id}/members/",
            {"user_id": bob.id, "is_leader": False},
            format="json",
        )
        assert dup_member.status_code == 400

        # Direct single-user binding via PATCH /teams/{id}/ with member_user_ids works seamlessly
        patch_team = client.patch(
            f"/api/v1/workspaces/{workspace_a.id}/teams/{team_id}/",
            {"member_user_ids": [bob.id, viewer_user.id]},
            format="json",
        )
        assert patch_team.status_code == 200
        assert set(patch_team.data["direct_member_ids"]) == {bob.id, viewer_user.id}

        # Update leader flag on viewer_user
        tm_viewer = TeamMember.objects.get(team_id=team_id, user=viewer_user)
        tm_viewer.is_leader = True
        tm_viewer.save(update_fields=["is_leader"])
        assert TeamMember.objects.filter(team_id=team_id, user=viewer_user, is_leader=True).exists()

        # Check my-permissions includes workspace and team
        perms = client_for(viewer_user).get("/api/v1/workspaces/my-permissions/")
        assert perms.status_code == 200
        assert len(perms.data["workspaces"]) == 1
        assert perms.data["workspaces"][0]["workspace_id"] == workspace_a.id
        assert perms.data["workspaces"][0]["role_code"] == WorkspaceRole.VIEWER
        assert len(perms.data["teams"]) == 1
        assert perms.data["teams"][0]["team_id"] == team_id
        assert perms.data["teams"][0]["is_leader"] is True

    def test_nested_child_object_permission_resolves_parent_workspace(
        self, client_for, alice, bob, workspace_a, workspace_b
    ):
        """Regression test (BUG-004): nested child objects (e.g. StaticEnrichmentEntry)
        must resolve workspace_id via parent FK rather than falling back to obj.id."""
        from apps.enrichments.models import EnrichmentSource, EnrichmentSourceType, StaticEnrichmentEntry

        # Create a source & entry inside workspace_b (id=2), where entry.id (1) != workspace_b.id (2)
        src_b = EnrichmentSource.objects.create(
            workspace=workspace_b,
            name="WS-B Static CMDB",
            source_type=EnrichmentSourceType.STATIC_TABLE,
            match_label_key="host",
        )
        entry_b = StaticEnrichmentEntry.objects.create(
            source=src_b,
            lookup_key="10.0.0.1",
            extra_labels={"owner": "bob"},
        )
        assert entry_b.id != workspace_b.id

        # Bob (owner of workspace_b, NOT member of workspace_a) must be able to PATCH/DELETE entry_b
        bob_client = client_for(bob, workspace_b.id)
        r_patch = bob_client.patch(
            f"/api/v1/enrichments/sources/{src_b.id}/entries/{entry_b.id}/",
            {"extra_labels": {"owner": "bob-updated"}},
            format="json",
        )
        assert r_patch.status_code == 200
        assert r_patch.data["extra_labels"]["owner"] == "bob-updated"

        # Alice (owner of workspace_a only) must be denied (403/404) even if entry_b.id == workspace_a.id
        alice_client = client_for(alice, workspace_a.id)
        r_alice = alice_client.patch(
            f"/api/v1/enrichments/sources/{src_b.id}/entries/{entry_b.id}/",
            {"extra_labels": {"owner": "hijacked"}},
            format="json",
        )
        assert r_alice.status_code in (403, 404)
