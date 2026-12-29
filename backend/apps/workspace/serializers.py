from django.contrib.auth import get_user_model
from rest_framework import serializers

from .grants import resolve_user_workspace_role
from .models import Team, TeamMember, Workspace, WorkspaceMember, WorkspaceRole
from .org_resolver import (
    get_dept_name_map,
    get_role_name_map,
    get_user_active_role_names,
    resolve_team_effective_users,
)

User = get_user_model()


class UserBriefSerializer(serializers.ModelSerializer):
    dept_name = serializers.CharField(source="dept.name", read_only=True, default="")
    role_names = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ("id", "username", "name", "email", "mobile", "dept_name", "role_names")
        read_only_fields = fields

    def get_role_names(self, obj) -> list[str]:
        return get_user_active_role_names(obj)


class UserCandidateSerializer(serializers.ModelSerializer):
    """Minimal non-sensitive candidate summary for non-superuser workspace invite/reassign selectors (B2)."""

    dept_name = serializers.CharField(source="dept.name", read_only=True, default="")
    role_names = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ("id", "username", "name", "dept_name", "role_names")
        read_only_fields = fields

    def get_role_names(self, obj) -> list[str]:
        return get_user_active_role_names(obj)


class WorkspaceSerializer(serializers.ModelSerializer):
    member_count = serializers.IntegerField(read_only=True)
    team_count = serializers.IntegerField(read_only=True)
    my_role = serializers.SerializerMethodField()

    class Meta:
        model = Workspace
        fields = (
            "id",
            "name",
            "slug",
            "description",
            "status",
            "settings",
            "member_count",
            "team_count",
            "my_role",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "created_at", "updated_at")

    def get_my_role(self, obj) -> str | None:
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return None
        from .permissions import is_effective_superuser

        if is_effective_superuser(request.user):
            return WorkspaceRole.OWNER
        role_map = self.context.get("user_role_map")
        if role_map is not None and obj.id in role_map:
            return role_map[obj.id]
        return resolve_user_workspace_role(request.user, obj.id)


class WorkspaceMemberSerializer(serializers.ModelSerializer):
    user_info = UserBriefSerializer(source="user", read_only=True)
    user_id = serializers.PrimaryKeyRelatedField(
        source="user",
        queryset=User.objects.all(),
        write_only=True,
    )

    class Meta:
        model = WorkspaceMember
        fields = ("id", "workspace", "user_id", "user_info", "role_code", "joined_at")
        read_only_fields = ("id", "workspace", "joined_at")

    def validate(self, attrs):
        workspace_id = self.context.get("workspace_id")
        user = attrs.get("user")
        if self.instance is None and workspace_id and user:
            if WorkspaceMember.objects.filter(workspace_id=workspace_id, user=user).exists():
                raise serializers.ValidationError({"user_id": "该用户已是当前协作空间成员。"})
        return attrs


class TeamSerializer(serializers.ModelSerializer):
    member_count = serializers.IntegerField(read_only=True)
    member_user_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        write_only=True,
    )
    direct_member_ids = serializers.SerializerMethodField()
    direct_members_info = serializers.SerializerMethodField()
    linked_depts_info = serializers.SerializerMethodField()
    linked_roles_info = serializers.SerializerMethodField()
    effective_member_count = serializers.SerializerMethodField()

    class Meta:
        model = Team
        fields = (
            "id",
            "workspace",
            "name",
            "description",
            "member_user_ids",
            "direct_member_ids",
            "direct_members_info",
            "linked_dept_ids",
            "linked_role_ids",
            "linked_depts_info",
            "linked_roles_info",
            "member_count",
            "effective_member_count",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "workspace",
            "direct_member_ids",
            "direct_members_info",
            "linked_depts_info",
            "linked_roles_info",
            "effective_member_count",
            "created_at",
            "updated_at",
        )

    def get_direct_member_ids(self, obj: Team) -> list[int]:
        return list(obj.members.order_by("-is_leader", "id").values_list("user_id", flat=True))

    def get_direct_members_info(self, obj: Team):
        tms = obj.members.select_related("user", "user__dept").order_by("-is_leader", "id")
        return [
            {
                "id": tm.user_id,
                "username": tm.user.username,
                "name": getattr(tm.user, "name", "") or tm.user.username,
                "is_leader": tm.is_leader,
            }
            for tm in tms
        ]

    def get_linked_depts_info(self, obj: Team):
        dmap = get_dept_name_map(obj.linked_dept_ids or [])
        return [dmap[int(did)] for did in (obj.linked_dept_ids or []) if str(did).isdigit() and int(did) in dmap]

    def get_linked_roles_info(self, obj: Team):
        rmap = get_role_name_map(obj.linked_role_ids or [])
        return [rmap[int(rid)] for rid in (obj.linked_role_ids or []) if str(rid).isdigit() and int(rid) in rmap]

    def get_effective_member_count(self, obj: Team) -> int:
        return len(resolve_team_effective_users(obj))

    def _sync_direct_members(self, team: Team, user_ids: list[int] | None):
        if user_ids is None:
            return
        valid_ids = list(
            User.objects.filter(id__in=set(user_ids), is_active=True).values_list("id", flat=True)
        )
        valid_set = set(valid_ids)
        # Remove unchecked members
        TeamMember.objects.filter(team=team).exclude(user_id__in=valid_set).delete()
        # Auto-ensure WorkspaceMember membership & create missing TeamMembers
        for uid in valid_ids:
            WorkspaceMember.objects.get_or_create(
                workspace_id=team.workspace_id,
                user_id=uid,
                defaults={"role_code": WorkspaceRole.MEMBER},
            )
            TeamMember.objects.get_or_create(team=team, user_id=uid)

    def create(self, validated_data):
        member_user_ids = validated_data.pop("member_user_ids", None)
        team = super().create(validated_data)
        self._sync_direct_members(team, member_user_ids)
        return team

    def update(self, instance, validated_data):
        member_user_ids = validated_data.pop("member_user_ids", None)
        team = super().update(instance, validated_data)
        self._sync_direct_members(team, member_user_ids)
        return team

    def validate_name(self, value):
        workspace_id = self.context.get("workspace_id")
        qs = Team.objects.filter(workspace_id=workspace_id, name=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("同一协作空间内团队名称不能重复。")
        return value


class TeamMemberSerializer(serializers.ModelSerializer):
    user_info = UserBriefSerializer(source="user", read_only=True)
    user_id = serializers.PrimaryKeyRelatedField(
        source="user",
        queryset=User.objects.all(),
        write_only=True,
    )

    class Meta:
        model = TeamMember
        fields = ("id", "team", "user_id", "user_info", "is_leader", "joined_at")
        read_only_fields = ("id", "team", "joined_at")

    def validate(self, attrs):
        team = self.context.get("team")
        user = attrs.get("user")
        if self.instance is None and team and user:
            if TeamMember.objects.filter(team=team, user=user).exists():
                raise serializers.ValidationError({"user_id": "该用户已是当前团队成员。"})
        return attrs

    def create(self, validated_data):
        team = validated_data["team"]
        user = validated_data["user"]
        WorkspaceMember.objects.get_or_create(
            workspace_id=team.workspace_id,
            user=user,
            defaults={"role_code": WorkspaceRole.MEMBER},
        )
        return super().create(validated_data)
