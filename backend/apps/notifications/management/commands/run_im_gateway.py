"""Management command to run BubuSentry's unified long-connection IM Gateway daemon."""
import asyncio
import logging

from django.core.management.base import BaseCommand

from apps.notifications.gateway import IMGatewayRunner


class Command(BaseCommand):
    help = (
        "Run BubuSentry unified long-connection IM Gateway (hosts WeCom AI Bot and future "
        "Feishu WS / DingTalk Stream / Telegram / custom plugins in a single process)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--poll-interval",
            type=float,
            default=5.0,
            help="Config hot-reload reconcile interval in seconds (default: 5.0)",
        )
        parser.add_argument(
            "--channel-id",
            type=int,
            default=None,
            help="Optional: run only a specific NotificationChannel ID for debugging",
        )

    def handle(self, *args, **options):
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        )
        runner = IMGatewayRunner(
            poll_interval=options["poll_interval"],
            only_channel_id=options["channel_id"],
        )
        self.stdout.write(self.style.SUCCESS("Starting BubuSentry Unified IM Gateway..."))
        asyncio.run(runner.run_forever())
