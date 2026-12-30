"""
BubuSentry base Django settings.

Strictly driven by environment variables (django-environ) with dual-database
support (PostgreSQL 15+ and MySQL 8.0, plus SQLite fallback for local dev).
Zero hardcoded credentials.
"""
import os
import sys
from datetime import timedelta
from pathlib import Path

import environ

# backend/ directory
BASE_DIR = Path(__file__).resolve().parent.parent.parent
PROJECT_ROOT = BASE_DIR.parent

env = environ.Env(
    DEBUG=(bool, False),
    DJANGO_USE_TZ=(bool, True),
    API_LOG_ENABLE=(bool, True),
    ENABLE_LOGIN_ANALYSIS_LOG=(bool, False),
    LOGIN_NO_CAPTCHA_AUTH=(bool, False),
)

# Load .env from project root or backend/ if present
for _env_file in (PROJECT_ROOT / ".env", BASE_DIR / ".env"):
    if _env_file.exists():
        environ.Env.read_env(str(_env_file))

# Register plugins path for bubusentry compatibility
PLUGINS_PATH = os.path.join(BASE_DIR, "plugins")
if os.path.isdir(PLUGINS_PATH):
    if PLUGINS_PATH not in sys.path:
        sys.path.insert(0, PLUGINS_PATH)
    for _ele in os.listdir(PLUGINS_PATH):
        _sub = os.path.join(PLUGINS_PATH, _ele)
        if os.path.isdir(_sub) and not _ele.startswith("__") and _sub not in sys.path:
            sys.path.insert(0, _sub)

SECRET_KEY = env("DJANGO_SECRET_KEY", default="dev-only-insecure-secret-key-change-me")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["*"])

# Optional table prefix for bubusentry control-plane tables
TABLE_PREFIX = env("TABLE_PREFIX", default="bubu_")

COLUMN_EXCLUDE_APPS = ["channels", "captcha", "drf_spectacular"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_comment_migrate",
    "rest_framework",
    "django_filters",
    "corsheaders",
    "drf_spectacular",
    "drf_yasg",
    "captcha",
    "channels",
    # bubusentry control plane
    "core.system",
    # BubuSentry commercial domain apps
    "apps.common",
    "apps.workspace",
    "apps.alerts",
    "apps.integrations",
    "apps.enrichments",
    "apps.oncall",
    "apps.notifications",
    "apps.incidents",
    "apps.pipeline",
    "apps.analytics",
    "apps.openplatform",
    "apps.aiops",
    "apps.identity",
    "apps.statuspage",
    "apps.workflows",
]

MIDDLEWARE = [
    "apps.openplatform.middleware.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.utils.middleware.ApiLoggingMiddleware",
]

ROOT_URLCONF = "application.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [os.path.join(BASE_DIR, "templates")],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "application.wsgi.application"
ASGI_APPLICATION = "application.asgi.application"


# =============================================================================
# Dual-Database Configuration (PostgreSQL 15+ / MySQL 8.0 / SQLite dev fallback)
# =============================================================================
def _build_database_config():
    database_url = env("DATABASE_URL", default="")
    if database_url:
        cfg = env.db_url_config(database_url)
    else:
        db_engine = env("DB_ENGINE", default="sqlite3").lower()
        if db_engine in ("postgres", "postgresql", "pg"):
            cfg = {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": env("DB_NAME", default="bubusentry"),
                "USER": env("DB_USER", default="bubusentry"),
                "PASSWORD": env("DB_PASSWORD", default=""),
                "HOST": env("DB_HOST", default="127.0.0.1"),
                "PORT": env("DB_PORT", default="5432"),
            }
        elif db_engine == "mysql":
            cfg = {
                "ENGINE": "django.db.backends.mysql",
                "NAME": env("DB_NAME", default="bubusentry"),
                "USER": env("DB_USER", default="root"),
                "PASSWORD": env("DB_PASSWORD", default=""),
                "HOST": env("DB_HOST", default="127.0.0.1"),
                "PORT": env("DB_PORT", default="3306"),
            }
        else:
            cfg = {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": str(BASE_DIR / env("SQLITE_NAME", default="db.sqlite3")),
                "OPTIONS": {
                    "timeout": 30,
                },
            }

    engine = cfg.get("ENGINE", "")
    conn_max_age = env.int("DB_CONN_MAX_AGE", default=0)
    if "mysql" in engine:
        try:
            import pymysql

            pymysql.install_as_MySQLdb()
        except ImportError:
            pass
        cfg.setdefault("OPTIONS", {})
        cfg["OPTIONS"].setdefault("charset", "utf8mb4")
        cfg["OPTIONS"].setdefault("init_command", "SET sql_mode='STRICT_TRANS_TABLES'")
        cfg.setdefault("CONN_MAX_AGE", conn_max_age)
        cfg.setdefault("CONN_HEALTH_CHECKS", conn_max_age > 0)
    elif "postgresql" in engine:
        cfg.setdefault("CONN_MAX_AGE", conn_max_age)
        cfg.setdefault("CONN_HEALTH_CHECKS", conn_max_age > 0)

    return cfg


DATABASES = {"default": _build_database_config()}

AUTH_USER_MODEL = "system.Users"
USERNAME_FIELD = "username"
AUTHENTICATION_BACKENDS = ["core.utils.backends.CustomBackend"]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Internationalization & Timezone
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = env("DJANGO_USE_TZ")

# Static & Media
STATIC_URL = "/static/"
STATICFILES_DIRS = [os.path.join(BASE_DIR, "static")]
STATIC_ROOT = os.path.join(BASE_DIR, "staticfiles")
MEDIA_ROOT = os.path.join(BASE_DIR, "media")
MEDIA_URL = "/media/"
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

# CORS
from corsheaders.defaults import default_headers as _cors_default_headers

CORS_ALLOW_ALL_ORIGINS = env.bool("CORS_ALLOW_ALL_ORIGINS", default=True)
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOW_HEADERS = list(_cors_default_headers) + [
    "x-workspace-id",
    "x-bubusentry-token",
    "x-bubusentry-signature",
    "cache-control",
]

# =============================================================================
# Redis 7 Unified Cache, Rate-Limit, Channels & Celery Configuration
# =============================================================================
REDIS_URL = env("REDIS_URL", default="")

if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "bubusentry-local",
        }
    }

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels.layers.InMemoryChannelLayer",
    }
}

CELERY_BROKER_URL = env("CELERY_BROKER_URL", default=REDIS_URL or "memory://")
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default=REDIS_URL or "cache+memory://")
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 4
CELERY_TASK_DEFAULT_QUEUE = "bubusentry.default"
CELERY_TASK_ROUTES = {
    "apps.pipeline.tasks.process_raw_event": {"queue": "bubusentry.ingest"},
}
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=False)
CELERY_TASK_EAGER_PROPAGATES = env.bool("CELERY_TASK_EAGER_PROPAGATES", default=False)
DJANGO_CELERY_BEAT_TZ_AWARE = USE_TZ

from celery.schedules import crontab as _celery_crontab

CELERY_BEAT_SCHEDULE = {
    "bubusentry-auto-resolve-stale-alerts": {
        "task": "apps.pipeline.tasks.auto_resolve_stale_alerts",
        "schedule": 300.0,
    },
    "bubusentry-wake-expired-snoozed-incidents": {
        "task": "apps.pipeline.tasks.wake_expired_snoozed_incidents",
        "schedule": 60.0,
    },
    "bubusentry-sync-expired-silences": {
        "task": "apps.pipeline.tasks.sync_expired_silences",
        "schedule": 60.0,
    },
    "bubusentry-sync-expired-inhibits": {
        "task": "apps.pipeline.tasks.sync_expired_inhibits",
        "schedule": 60.0,
    },
    "bubusentry-check-missed-heartbeats": {
        "task": "apps.pipeline.tasks.check_missed_heartbeats",
        "schedule": 30.0,
    },
    "bubusentry-clear-expired-flapping": {
        "task": "apps.pipeline.tasks.clear_expired_flapping",
        "schedule": 60.0,
    },
    "bubusentry-recover-stalled-raw-events": {
        "task": "apps.pipeline.tasks.recover_stalled_raw_events",
        "schedule": 60.0,
    },
    "bubusentry-recover-due-escalations": {
        "task": "apps.pipeline.tasks.recover_due_escalations",
        "schedule": 30.0,
    },
    "bubusentry-archive-due-warrooms": {
        "task": "apps.pipeline.tasks.archive_due_warrooms",
        "schedule": 300.0,
    },
    "bubusentry-recover-pending-workflows": {
        "task": "apps.workflows.tasks.recover_pending_workflows",
        "schedule": 60.0,
    },
    "bubusentry-recover-pending-status-deliveries": {
        "task": "apps.statuspage.tasks.recover_pending_status_deliveries",
        "schedule": 60.0,
    },
    "bubusentry-recover-pending-outbound-deliveries": {
        "task": "apps.openplatform.tasks.recover_pending_outbound_deliveries",
        "schedule": 60.0,
    },
    "bubusentry-sync-scheduled-identity-providers": {
        "task": "apps.identity.tasks.sync_scheduled_identity_providers",
        "schedule": 300.0,
    },
    "bubusentry-sync-scheduled-cmdb-sources": {
        "task": "apps.enrichments.tasks.sync_scheduled_cmdb_sources",
        "schedule": 300.0,
    },
    "bubusentry-scan-postmortem-action-reminders": {
        "task": "apps.incidents.tasks.scan_postmortem_action_reminders",
        "schedule": 3600.0,
    },
    "bubusentry-dispatch-due-governance-reports": {
        "task": "apps.analytics.tasks.dispatch_due_governance_reports",
        "schedule": 1800.0,
    },
    "bubusentry-cleanup-historical-data": {
        "task": "apps.pipeline.tasks.cleanup_historical_data",
        "schedule": _celery_crontab(hour=3, minute=30),
    },
}

# =============================================================================
# DRF, SimpleJWT & OpenAPI 3.0 (drf-spectacular)
# =============================================================================
REST_FRAMEWORK = {
    "DEFAULT_PARSER_CLASSES": (
        "rest_framework.parsers.JSONParser",
        "rest_framework.parsers.MultiPartParser",
    ),
    "DATETIME_FORMAT": "%Y-%m-%d %H:%M:%S",
    "DATE_FORMAT": "%Y-%m-%d",
    "DEFAULT_FILTER_BACKENDS": (
        "core.utils.filters.CustomDjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_PAGINATION_CLASS": "core.utils.pagination.CustomPagination",
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "apps.openplatform.authentication.WorkspaceApiKeyAuthentication",
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "EXCEPTION_HANDLER": "core.utils.exception.CustomExceptionHandler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env.int("JWT_ACCESS_MINUTES", default=1440)),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env.int("JWT_REFRESH_DAYS", default=7)),
    "AUTH_HEADER_TYPES": ("JWT", "Bearer"),
    "ROTATE_REFRESH_TOKENS": True,
}

SPECTACULAR_SETTINGS = {
    "TITLE": "BubuSentry API",
    "DESCRIPTION": "商业级多源统一告警收敛与事件响应平台 OpenAPI 3.0 接口文档",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "SECURITY": [{"jwtAuth": []}, {"apiKeyAuth": []}],
    "APPEND_COMPONENTS": {
        "securitySchemes": {
            "jwtAuth": {
                "type": "apiKey",
                "in": "header",
                "name": "Authorization",
                "description": "JWT <access_token> or Bearer <access_token>",
            },
            "apiKeyAuth": {
                "type": "apiKey",
                "in": "header",
                "name": "X-BubuSentry-Api-Key",
                "description": "Workspace-scoped Access Key (bs_live_...)",
            },
        }
    },
}

# Captcha (bubusentry login)
CAPTCHA_IMAGE_SIZE = (160, 46)
CAPTCHA_LENGTH = 4
CAPTCHA_TIMEOUT = 1
CAPTCHA_OUTPUT_FORMAT = "%(image)s %(text_field)s %(hidden_field)s "
CAPTCHA_FONT_SIZE = 36
CAPTCHA_FOREGROUND_COLOR = "#64DAAA"
CAPTCHA_BACKGROUND_COLOR = "#F5F7F4"
CAPTCHA_NOISE_FUNCTIONS = ("captcha.helpers.noise_arcs",)
CAPTCHA_CHALLENGE_FUNCT = "captcha.helpers.math_challenge"

# Logging
LOGS_FILE = os.path.join(BASE_DIR, "logs")
os.makedirs(LOGS_FILE, exist_ok=True)
SERVER_LOGS_FILE = os.path.join(LOGS_FILE, "server.log")
ERROR_LOGS_FILE = os.path.join(LOGS_FILE, "error.log")

STANDARD_LOG_FORMAT = (
    "[%(asctime)s][%(name)s.%(funcName)s():%(lineno)d] [%(levelname)s] %(message)s"
)
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {"format": STANDARD_LOG_FORMAT, "datefmt": "%Y-%m-%d %H:%M:%S"},
    },
    "handlers": {
        "console": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
        "file": {
            "level": "INFO",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": SERVER_LOGS_FILE,
            "maxBytes": 1024 * 1024 * 50,
            "backupCount": 5,
            "formatter": "standard",
            "encoding": "utf-8",
        },
        "error": {
            "level": "ERROR",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": ERROR_LOGS_FILE,
            "maxBytes": 1024 * 1024 * 50,
            "backupCount": 3,
            "formatter": "standard",
            "encoding": "utf-8",
        },
    },
    "loggers": {
        "": {"handlers": ["console", "file", "error"], "level": "INFO"},
        "django": {"handlers": ["console", "file", "error"], "level": "INFO", "propagate": False},
        "apps": {"handlers": ["console", "file", "error"], "level": "INFO", "propagate": False},
    },
}

# bubusentry control-plane settings & middleware exclusions
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
API_LOG_ENABLE = env("API_LOG_ENABLE")
API_LOG_METHODS = ["POST", "UPDATE", "DELETE", "PUT", "PATCH"]
API_LOG_EXCLUDE_PREFIXES = (
    "/api/v1/ingest/",
    "/api/v1/callbacks/",
    "/api/v1/alerts/stream/",
    "/livez",
    "/healthz",
    "/readyz",
    "/readiness",
    "/metrics",
)
API_MODEL_MAP = {
    "/token/": "登录模块",
    "/api/login/": "登录模块",
}
ENABLE_LOGIN_ANALYSIS_LOG = env("ENABLE_LOGIN_ANALYSIS_LOG")
LOGIN_NO_CAPTCHA_AUTH = env("LOGIN_NO_CAPTCHA_AUTH")

# BubuSentry specific configuration
BUBUSENTRY_WEB_BASE_URL = env("BUBUSENTRY_WEB_BASE_URL", default="")
BUBUSENTRY_INGEST_BASE_URL = env("BUBUSENTRY_INGEST_BASE_URL", default="")
BUBUSENTRY_IP_ANALYSIS_URL = env("BUBUSENTRY_IP_ANALYSIS_URL", default="")
BUBUSENTRY_SECRET_ENCRYPTION_KEY = env("BUBUSENTRY_SECRET_ENCRYPTION_KEY", default="")
BUBUSENTRY_METRICS_TOKEN = env("BUBUSENTRY_METRICS_TOKEN", default="")
BUBUSENTRY_READINESS_MAX_PENDING_AGE_SECONDS = env.int(
    "BUBUSENTRY_READINESS_MAX_PENDING_AGE_SECONDS", default=0
)
BUBUSENTRY_RAWEVENT_LEASE_SECONDS = env.int("BUBUSENTRY_RAWEVENT_LEASE_SECONDS", default=120)
BUBUSENTRY_REDIS_CONNECT_TIMEOUT = env.float("BUBUSENTRY_REDIS_CONNECT_TIMEOUT", default=1.5)
BUBUSENTRY_REDIS_SOCKET_TIMEOUT = env.float("BUBUSENTRY_REDIS_SOCKET_TIMEOUT", default=2.0)
BUBUSENTRY_REDIS_RETRY_BACKOFF_SECONDS = env.float("BUBUSENTRY_REDIS_RETRY_BACKOFF_SECONDS", default=5.0)
BUBUSENTRY_ALLOW_LOCAL_LOCK_FALLBACK = env.bool("BUBUSENTRY_ALLOW_LOCAL_LOCK_FALLBACK", default=False)
BUBUSENTRY_ADAPTER_PLUGINS_DIR = env(
    "BUBUSENTRY_ADAPTER_PLUGINS_DIR",
    default=str(BASE_DIR / "plugins" / "inbound_adapters"),
)

# bubusentry runtime globals
ALL_MODELS_OBJECTS = []
INITIALIZE_LIST = []
INITIALIZE_RESET_LIST = []
SYSTEM_CONFIG = {}
DICTIONARY_CONFIG = {}
TENANT_SHARED_APPS = []
TENANT_EXCLUSIVE_APPS = []
PLUGINS_URL_PATTERNS = []
SHARED_APPS = []
