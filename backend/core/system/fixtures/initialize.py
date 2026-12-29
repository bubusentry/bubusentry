import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "application.settings")
django.setup()

from core.system.fixtures.initSerializer import (
    DeptInitSerializer,
    RoleInitSerializer,
    SystemConfigInitSerializer,
    UsersInitSerializer,
)
from core.utils.core_initialize import CoreInitialize


class Initialize(CoreInitialize):
    def init_dept(self):
        self.init_base(DeptInitSerializer, unique_fields=["name", "parent", "key"])

    def init_role(self):
        self.init_base(RoleInitSerializer, unique_fields=["key"])

    def init_users(self):
        self.init_base(UsersInitSerializer, unique_fields=["username"])

    def init_system_config(self):
        self.init_base(SystemConfigInitSerializer, unique_fields=["key", "parent"])

    def run(self):
        self.init_dept()
        self.init_role()
        self.init_users()
        self.init_system_config()


if __name__ == "__main__":
    Initialize(app="core.system").run()
