"""
日志 django中间件
"""
import json
import logging

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse, HttpResponseServerError
from django.utils.deprecation import MiddlewareMixin

from core.system.models import OperationLog
from core.utils.request_util import get_request_user, get_request_ip, get_request_data, get_request_path, get_os, \
    get_browser, get_verbose_name


class ApiLoggingMiddleware(MiddlewareMixin):
    """
    用于记录API访问日志中间件
    """

    def __init__(self, get_response=None):
        super().__init__(get_response)
        self.enable = getattr(settings, 'API_LOG_ENABLE', None) or False
        self.methods = getattr(settings, 'API_LOG_METHODS', None) or set()
        self.exclude_prefixes = tuple(
            getattr(settings, 'API_LOG_EXCLUDE_PREFIXES', ('/api/v1/ingest/', '/healthz', '/readiness'))
        )
        self.operation_log_id = None

    def _is_excluded(self, request):
        return bool(self.exclude_prefixes and request.path.startswith(self.exclude_prefixes))

    @classmethod
    def __handle_request(cls, request):
        request.request_ip = get_request_ip(request)
        request.request_data = get_request_data(request)
        request.request_path = get_request_path(request)

    def __handle_response(self, request, response):

        # 判断有无log_id属性，使用All记录时，会出现此情况
        if request.request_data.get('log_id', None) is None:
            return
        
        # 移除log_id，不记录此ID
        log_id = request.request_data.pop('log_id')

        # request_data,request_ip由PermissionInterfaceMiddleware中间件中添加的属性
        raw_body = getattr(request, 'request_data', {})
        body = self._sanitize_audit_payload(
            raw_body,
            request_path=getattr(request, 'request_path', ''),
            resolver_match=getattr(request, 'resolver_match', None),
        )
        if not hasattr(response, 'data') or not isinstance(response.data, dict):
            response.data = {}
        try:
            if not response.data and response.content:
                content = json.loads(response.content.decode())
                response.data = content if isinstance(content, dict) else {}
        except Exception:
            return
        user = get_request_user(request)
        from apps.common.secrets import sanitize_secret_obj, sanitize_secret_text

        safe_msg = sanitize_secret_text(response.data.get('msg')) if response.data.get('msg') is not None else None
        safe_req_msg = (
            sanitize_secret_text(request.session.get('request_msg'))
            if request.session.get('request_msg') is not None
            else None
        )
        info = {
            'request_ip': getattr(request, 'request_ip', 'unknown'),
            'creator': user if not isinstance(user, AnonymousUser) else None,
            'dept_belong_id': getattr(request.user, 'dept_id', None),
            'request_method': request.method,
            'request_path': request.request_path,
            'request_body': body,
            'response_code': response.data.get('code'),
            'request_os': get_os(request),
            'request_browser': get_browser(request),
            'request_msg': safe_req_msg,
            'status': True if response.data.get('code') in [2000, ] else False,
            'json_result': sanitize_secret_obj({"code": response.data.get('code'), "msg": safe_msg}),
        }
        operation_log, creat = OperationLog.objects.update_or_create(defaults=info, id=log_id)
        if not operation_log.request_modular and settings.API_MODEL_MAP.get(request.request_path, None):
            operation_log.request_modular = settings.API_MODEL_MAP[request.request_path]
            operation_log.save()

    @staticmethod
    def _sanitize_audit_payload(raw_body, *, request_path: str = "", resolver_match=None, extra_secrets=None):
        import re
        from apps.common.secrets import is_sensitive_key_name, sanitize_secret_obj
        from core.system.models import SystemConfig

        def _try_int(val):
            if val is None or isinstance(val, bool):
                return None
            try:
                return int(val)
            except (TypeError, ValueError):
                return None

        sanitized = sanitize_secret_obj(raw_body, extra_secrets=extra_secrets)
        # Normalize SystemConfig IDs (int or string) and conservatively mask value when sensitivity cannot be ruled out
        if isinstance(sanitized, dict) and "system_config" in (request_path or ""):
            pk = None
            if resolver_match and getattr(resolver_match, "kwargs", None):
                pk = resolver_match.kwargs.get("pk")
            if pk is None:
                m = re.search(r"/system_config/([^/]+)/?", request_path or "")
                if m and m.group(1) not in ("save_content", "get_association_table", "get_table_data", "get_relation_info"):
                    pk = m.group(1)
            if pk is not None and "value" in sanitized and sanitized["value"] not in (None, ""):
                pk_int = _try_int(pk)
                cfg = None
                if pk_int is not None:
                    try:
                        cfg = SystemConfig.objects.filter(pk=pk_int).only("key", "parent_id", "form_item_type").first()
                    except Exception:
                        cfg = None
                # Mask if sensitive, unknown/unresolvable ID, or non-scalar value on unknown key
                if cfg is None or (cfg.parent_id is not None and is_sensitive_key_name(cfg.key)):
                    sanitized["value"] = "****"

            # Handle save_content batch payload: `{"data": [...]}` (with int OR string IDs)
            items = sanitized.get("data")
            if isinstance(items, list):
                candidate_ids: set[int] = set()
                for item in items:
                    if isinstance(item, dict) and "value" in item and item["value"] not in (None, ""):
                        iid = _try_int(item.get("id"))
                        if iid is not None:
                            candidate_ids.add(iid)
                known_safe_ids: set[int] = set()
                if candidate_ids:
                    try:
                        for c in SystemConfig.objects.filter(id__in=candidate_ids).only("id", "key", "parent_id", "form_item_type"):
                            if not (c.parent_id is not None and is_sensitive_key_name(c.key)):
                                known_safe_ids.add(c.id)
                    except Exception:
                        known_safe_ids = set()
                for item in items:
                    if not isinstance(item, dict) or "value" not in item or item["value"] in (None, ""):
                        continue
                    rec_key = item.get("key")
                    if isinstance(rec_key, str) and rec_key.strip():
                        if is_sensitive_key_name(rec_key):
                            item["value"] = "****"
                        continue
                    iid = _try_int(item.get("id"))
                    # Conservatively mask when ID cannot be proven non-sensitive
                    if iid is None or iid not in known_safe_ids:
                        item["value"] = "****"
        return sanitized

    def process_view(self, request, view_func, view_args, view_kwargs):
        if self._is_excluded(request):
            return
        if hasattr(view_func, 'cls') and hasattr(view_func.cls, 'queryset'):
            if self.enable:
                if self.methods == 'ALL' or request.method in self.methods:
                    log = OperationLog(request_modular=get_verbose_name(view_func.cls.queryset))
                    log.save()
                    # self.operation_log_id = log.id
                    request.request_data['log_id'] = log.id

        return

    def process_request(self, request):
        if self._is_excluded(request):
            return
        self.__handle_request(request)

    def process_response(self, request, response):
        """
        主要请求处理完之后记录
        :param request:
        :param response:
        :return:
        """
        if self._is_excluded(request):
            return response
        if self.enable:
            if self.methods == 'ALL' or request.method in self.methods:
                self.__handle_response(request, response)
        return response

logger = logging.getLogger("healthz")
class HealthCheckMiddleware(object):
    """
    存活检查中间件
    """
    def __init__(self, get_response):
        self.get_response = get_response
        # One-time configuration and initialization.

    def __call__(self, request):
        if request.method == "GET":
            if request.path == "/readiness":
                return self.readiness(request)
            elif request.path == "/healthz":
                return self.healthz(request)
        return self.get_response(request)

    def healthz(self, request):
        """
        Returns that the server is alive.
        """
        return HttpResponse("OK")

    def readiness(self, request):
        # Connect to each database and do a generic standard SQL query
        # that doesn't write any data and doesn't depend on any tables
        # being present.
        try:
            from django.db import connections
            for name in connections:
                cursor = connections[name].cursor()
                cursor.execute("SELECT 1;")
                row = cursor.fetchone()
                if row is None:
                    return HttpResponseServerError("db: invalid response")
        except Exception as e:
            logger.exception(e)
            return HttpResponseServerError("db: cannot connect to database.")

        # Call get_stats() to connect to each memcached instance and get it's stats.
        # This can effectively check if each is online.
        try:
            from django.core.cache import caches
            from django.core.cache.backends.memcached import BaseMemcachedCache
            for cache in caches.all():
                if isinstance(cache, BaseMemcachedCache):
                    stats = cache._cache.get_stats()
                    if len(stats) != len(cache._servers):
                        return HttpResponseServerError("cache: cannot connect to cache.")
        except Exception as e:
            logger.exception(e)
            return HttpResponseServerError("cache: cannot connect to cache.")

        return HttpResponse("OK")
