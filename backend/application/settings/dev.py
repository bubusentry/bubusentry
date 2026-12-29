"""BubuSentry development settings."""
from .base import *  # noqa: F401, F403

DEBUG = env.bool("DEBUG", default=True)
LOGIN_NO_CAPTCHA_AUTH = env.bool("LOGIN_NO_CAPTCHA_AUTH", default=True)
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=not bool(REDIS_URL))
CELERY_TASK_EAGER_PROPAGATES = env.bool("CELERY_TASK_EAGER_PROPAGATES", default=True)
