import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.test import APIClient

from apps.workspace.models import Workspace, WorkspaceMember, WorkspaceRole

User = get_user_model()


@pytest.fixture(autouse=True)
def clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def make_user(db):
    def _make(username: str, is_superuser: bool = False, email: str = ""):
        user = User.objects.create(
            username=username,
            name=username.capitalize(),
            email=email or f"{username}@example.com",
            is_superuser=is_superuser,
            is_staff=is_superuser,
        )
        user.set_password("TestPass123!")
        user.save()
        return user

    return _make


@pytest.fixture
def alice(make_user):
    return make_user("alice")


@pytest.fixture
def bob(make_user):
    return make_user("bob")


@pytest.fixture
def viewer_user(make_user):
    return make_user("viewer")


@pytest.fixture
def superuser(make_user):
    return make_user("rootadmin", is_superuser=True)


@pytest.fixture
def workspace_a(db, alice, viewer_user):
    ws = Workspace.objects.create(name="Payment Core", slug="payment-core")
    WorkspaceMember.objects.create(workspace=ws, user=alice, role_code=WorkspaceRole.OWNER)
    WorkspaceMember.objects.create(workspace=ws, user=viewer_user, role_code=WorkspaceRole.VIEWER)
    return ws


@pytest.fixture
def workspace_b(db, bob):
    ws = Workspace.objects.create(name="Data Platform", slug="data-platform")
    WorkspaceMember.objects.create(workspace=ws, user=bob, role_code=WorkspaceRole.OWNER)
    return ws


@pytest.fixture
def client_for():
    def _build(user, workspace_id: int | None = None) -> APIClient:
        client = APIClient()
        if user is not None:
            client.force_authenticate(user=user)
        if workspace_id is not None:
            client.credentials(HTTP_X_WORKSPACE_ID=str(workspace_id))
        return client

    return _build
