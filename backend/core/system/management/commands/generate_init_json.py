import json
import logging
import os

import django
from django.db.models import QuerySet

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "application.settings")
django.setup()
from django.core.management.base import BaseCommand

from application.settings import BASE_DIR
from core.system.fixtures.initSerializer import (
    DeptInitSerializer,
    RoleInitSerializer,
    SystemConfigInitSerializer,
    UsersInitSerializer,
)
from core.system.models import Dept, Role, SystemConfig, Users

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    """生成初始化 JSON 夹具：python3 manage.py generate_init_json [users|role|dept|system_config]"""

    def serializer_data(self, serializer, query_set: QuerySet):
        serializer = serializer(query_set, many=True)
        data = json.loads(json.dumps(serializer.data, ensure_ascii=False))
        with open(os.path.join(BASE_DIR, f"init_{query_set.model._meta.model_name}.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)

    def add_arguments(self, parser):
        parser.add_argument("generate_name", nargs="*", type=str, help="初始化生成的表名")

    def generate_users(self):
        self.serializer_data(UsersInitSerializer, Users.objects.all())

    def generate_role(self):
        self.serializer_data(RoleInitSerializer, Role.objects.all())

    def generate_dept(self):
        self.serializer_data(DeptInitSerializer, Dept.objects.filter(parent_id__isnull=True))

    def generate_system_config(self):
        self.serializer_data(SystemConfigInitSerializer, SystemConfig.objects.filter(parent_id__isnull=True))

    def handle(self, *args, **options):
        generate_names = options.get("generate_name")
        generate_name_dict = {
            "users": self.generate_users,
            "role": self.generate_role,
            "dept": self.generate_dept,
            "system_config": self.generate_system_config,
        }
        if not generate_names:
            for fn in generate_name_dict.values():
                fn()
            return

        for name in generate_names:
            if name not in generate_name_dict:
                raise Exception(f"该初始化方法尚未配置, 已配置项: {list(generate_name_dict.keys())}")
            generate_name_dict[name]()
