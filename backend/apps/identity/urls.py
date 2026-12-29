from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .auth_views import (
    MobileCodeLoginView,
    MobileCodeSendView,
    PublicAuthOptionsView,
    SsoAuthorizeView,
    SsoCallbackView,
)
from .views import IdentityProviderViewSet, IdentitySyncRunViewSet, SystemLoginPolicyView

router = DefaultRouter()
router.register(r"providers", IdentityProviderViewSet, basename="identity-provider")
router.register(r"sync-runs", IdentitySyncRunViewSet, basename="identity-sync-run")

urlpatterns = [
    path("login-policy/", SystemLoginPolicyView.as_view(), name="identity-login-policy"),
    path("auth/options/", PublicAuthOptionsView.as_view(), name="identity-auth-options"),
    path("auth/send-code/", MobileCodeSendView.as_view(), name="identity-auth-send-code"),
    path("auth/mobile-code-login/", MobileCodeLoginView.as_view(), name="identity-auth-mobile-code-login"),
    path("auth/sso/<int:provider_id>/authorize/", SsoAuthorizeView.as_view(), name="identity-sso-authorize"),
    path("auth/sso/<int:provider_id>/callback/", SsoCallbackView.as_view(), name="identity-sso-callback"),
    path("", include(router.urls)),
]
