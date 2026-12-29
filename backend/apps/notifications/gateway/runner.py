"""
Unified Long-Connection IM Gateway Runner (`bubusentry-gateway`).

A single AsyncIO daemon hosting all active `long_connection` channel plugins across all workspaces:
  - Hot-reloads channel additions, credential updates, and disables every `poll_interval` seconds
  - Isolates each channel into its own managed coroutine with graceful stop on config change / shutdown
  - Works uniformly for WeCom AI Bot now, and future Feishu WS / DingTalk Stream / Telegram / custom plugins
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import signal
from dataclasses import dataclass
from typing import Any

from apps.notifications.models import GatewayConnectionStatus, NotificationChannel
from apps.notifications.plugins.base import BaseLongConnectionPlugin
from apps.notifications.plugins.inbound import update_gateway_state
from apps.notifications.plugins.registry import channel_plugin_registry

logger = logging.getLogger(__name__)


@dataclass
class _RunningChannelTask:
    channel_id: int
    channel_type: str
    config_hash: str
    stop_event: asyncio.Event
    task: asyncio.Task


def _hash_config(channel_type: str, config: dict[str, Any]) -> str:
    raw = json.dumps({"type": channel_type, "cfg": config}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class IMGatewayRunner:
    def __init__(self, *, poll_interval: float = 5.0, only_channel_id: int | None = None):
        self.poll_interval = max(1.0, poll_interval)
        self.only_channel_id = only_channel_id
        self._running: dict[int, _RunningChannelTask] = {}
        self._shutdown = asyncio.Event()

    def request_shutdown(self) -> None:
        self._shutdown.set()

    def _fetch_active_long_conn_channels(self) -> list[tuple[int, str, dict[str, Any]]]:
        lc_types = channel_plugin_registry.long_connection_types()
        if not lc_types:
            return []
        qs = NotificationChannel.objects.filter(is_active=True, channel_type__in=lc_types)
        if self.only_channel_id is not None:
            qs = qs.filter(pk=self.only_channel_id)
        rows = []
        for ch in qs:
            rows.append((ch.id, ch.channel_type, ch.get_decrypted_config()))
        return rows

    async def _reconcile_once(self) -> None:
        desired_rows = await asyncio.to_thread(self._fetch_active_long_conn_channels)
        desired_map = {cid: (ctype, cfg, _hash_config(ctype, cfg)) for cid, ctype, cfg in desired_rows}

        # 1. Stop channels that were deleted, disabled, or had credentials/config changed
        for cid in list(self._running.keys()):
            running = self._running[cid]
            target = desired_map.get(cid)
            if target is None or target[2] != running.config_hash or running.task.done():
                logger.info("[IMGateway] Stopping channel #%s (%s) for reconcile", cid, running.channel_type)
                running.stop_event.set()
                running.task.cancel()
                try:
                    await asyncio.wait_for(running.task, timeout=3.0)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    logger.debug("[IMGateway] Channel %s task stopped after cancellation/timeout", cid)
                except Exception:
                    logger.warning("[IMGateway] Channel %s task raised error during shutdown", cid, exc_info=True)
                self._running.pop(cid, None)
                if target is None:
                    await asyncio.to_thread(
                        update_gateway_state,
                        cid,
                        status=GatewayConnectionStatus.OFFLINE,
                    )

        # 2. Start new or restarted channels
        for cid, (ctype, cfg, cfg_hash) in desired_map.items():
            if cid in self._running:
                continue
            plugin = channel_plugin_registry.get_or_none(ctype)
            if not isinstance(plugin, BaseLongConnectionPlugin):
                continue
            stop_ev = asyncio.Event()
            logger.info("[IMGateway] Launching long-connection plugin '%s' for channel #%s", ctype, cid)
            task = asyncio.create_task(
                plugin.run_channel_loop(cid, cfg, stop_ev),
                name=f"im-gw-{ctype}-{cid}",
            )
            self._running[cid] = _RunningChannelTask(
                channel_id=cid,
                channel_type=ctype,
                config_hash=cfg_hash,
                stop_event=stop_ev,
                task=task,
            )

    async def run_forever(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.request_shutdown)
            except NotImplementedError:
                logger.debug("[IMGateway] Signal handler %s unsupported on current event loop", sig)

        logger.info(
            "[IMGateway] Starting unified BubuSentry IM Gateway (registered long-connection plugins: %s)",
            channel_plugin_registry.long_connection_types(),
        )
        try:
            while not self._shutdown.is_set():
                try:
                    await self._reconcile_once()
                except Exception as exc:
                    logger.exception("[IMGateway] Reconcile error: %s", exc)
                try:
                    await asyncio.wait_for(self._shutdown.wait(), timeout=self.poll_interval)
                except asyncio.TimeoutError:
                    continue
        finally:
            logger.info("[IMGateway] Shutting down %d active channel connection(s)...", len(self._running))
            for running in list(self._running.values()):
                running.stop_event.set()
                running.task.cancel()
            await asyncio.gather(*(r.task for r in self._running.values()), return_exceptions=True)
            self._running.clear()
            logger.info("[IMGateway] Stopped cleanly.")
