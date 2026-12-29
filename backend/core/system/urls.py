from django.urls import path
from rest_framework import routers

from core.system.views.clause import PrivacyView, TermsServiceView
from core.system.views.dept import DeptViewSet
from core.system.views.login_log import LoginLogViewSet
from core.system.views.operation_log import OperationLogViewSet
from core.system.views.role import RoleViewSet
from core.system.views.system_config import SystemConfigViewSet
from core.system.views.user import UserViewSet

system_url = routers.SimpleRouter()
system_url.register(r"role", RoleViewSet)
system_url.register(r"dept", DeptViewSet)
system_url.register(r"user", UserViewSet)
system_url.register(r"operation_log", OperationLogViewSet)
system_url.register(r"system_config", SystemConfigViewSet)
system_url.register(r"login_log", LoginLogViewSet)

urlpatterns = [
    path("user/export/", UserViewSet.as_view({"post": "export_data"})),
    path("user/import/", UserViewSet.as_view({"get": "import_data", "post": "import_data"})),
    path("system_config/save_content/", SystemConfigViewSet.as_view({"put": "save_content"})),
    path("clause/privacy.html", PrivacyView.as_view()),
    path("clause/terms_service.html", TermsServiceView.as_view()),
]
urlpatterns += system_url.urls
