"""BubuSentry test settings (SQLite :memory: by default; supports real PostgreSQL 15 & MySQL 8.0 via env)."""
import os

from .base import *  # noqa: F401, F403

DEBUG = False
SECRET_KEY = "test-only-bubusentry-secret-key-not-for-production"

_test_db_url = os.environ.get("TEST_DATABASE_URL", "").strip()
_test_db_engine = os.environ.get("TEST_DB_ENGINE", "").strip().lower()

if _test_db_url:
    _cfg = env.db_url_config(_test_db_url)
    if "mysql" in _cfg.get("ENGINE", ""):
        try:
            import pymysql

            pymysql.install_as_MySQLdb()
        except ImportError:
            pass
        _cfg.setdefault("OPTIONS", {})
        _cfg["OPTIONS"].setdefault("charset", "utf8mb4")
        _cfg["OPTIONS"].setdefault("init_command", "SET sql_mode='STRICT_TRANS_TABLES'")
        _cfg["TEST"] = {"CHARSET": "utf8mb4", "COLLATION": "utf8mb4_unicode_ci"}
    DATABASES = {"default": _cfg}
elif _test_db_engine in ("postgres", "postgresql", "pg"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("TEST_DB_NAME", "bubusentry_test"),
            "USER": os.environ.get("TEST_DB_USER", "bubusentry"),
            "PASSWORD": os.environ.get("TEST_DB_PASSWORD", "bubusentry_test_pass"),
            "HOST": os.environ.get("TEST_DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("TEST_DB_PORT", "5432"),
        }
    }
elif _test_db_engine == "mysql":
    try:
        import pymysql

        pymysql.install_as_MySQLdb()
    except ImportError:
        pass
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.mysql",
            "NAME": os.environ.get("TEST_DB_NAME", "bubusentry_test"),
            "USER": os.environ.get("TEST_DB_USER", "root"),
            "PASSWORD": os.environ.get("TEST_DB_PASSWORD", "bubusentry_root_pass"),
            "HOST": os.environ.get("TEST_DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("TEST_DB_PORT", "3306"),
            "OPTIONS": {
                "charset": "utf8mb4",
                "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
            },
            "TEST": {
                "CHARSET": "utf8mb4",
                "COLLATION": "utf8mb4_unicode_ci",
            },
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        }
    }

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "bubusentry-test-cache",
    }
}

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
REDIS_URL = ""
API_LOG_ENABLE = True
LOGIN_NO_CAPTCHA_AUTH = True
