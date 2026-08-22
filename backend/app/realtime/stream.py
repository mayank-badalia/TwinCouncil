"""Redis-to-WebSocket relay for the live event feed.

Every agent step, tool call, calculation and error already flows into a Redis
stream through `logging_setup.log_event`. This module is the only reader: it
tails that stream and fans each event out to connected browsers, which is what
makes the site show what is happening under the hood rather than only the final
answer.

Redis rather than an in-process list because the API and the Celery worker are
separate processes. The FastAPI WebSocket documentation's in-memory connection
manager works for one process; a tournament running in a worker would be
invisible to it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import redis.asyncio as aioredis
from fastapi import WebSocket

from app.config import settings
from app.logging_setup import EVENT_STREAM, log_event

# How many recent events a newly connected browser receives, so an operator
# opening the page mid-incident sees context rather than an empty panel.
BACKLOG = 150


class EventHub:
    """Fans Redis stream events out to every connected WebSocket.

    One Redis reader serves all clients. Opening a stream read per browser
    would multiply load on the same data for no benefit.
    """

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._task: asyncio.Task[None] | None = None
        self._redis: Any = None

    async def start(self) -> None:
        """Begin tailing the event stream."""
        if self._task is not None:
            return
        self._redis = aioredis.from_url(settings.redis_url, decode_responses=True)
        self._task = asyncio.create_task(self._pump())
        log_event("system", "EventHub", "live event relay started")

    async def stop(self) -> None:
        """Stop tailing and release the connection."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None

    async def connect(self, websocket: WebSocket) -> None:
        """Accept a browser and send it the recent backlog."""
        await websocket.accept()
        self._clients.add(websocket)
        try:
            entries = await self._redis.xrevrange(EVENT_STREAM, count=BACKLOG)
            for _entry_id, fields in reversed(entries):
                payload = fields.get("payload")
                if payload:
                    await websocket.send_text(payload)
        except Exception:
            # A missing backlog is not a reason to refuse the connection; live
            # events still arrive.
            pass

    def disconnect(self, websocket: WebSocket) -> None:
        """Forget a browser that has gone away."""
        self._clients.discard(websocket)

    async def _pump(self) -> None:
        """Tail the Redis stream and broadcast, reconnecting on failure."""
        last_id = "$"
        while True:
            try:
                response = await self._redis.xread(
                    {EVENT_STREAM: last_id}, block=5000, count=50
                )
                if not response:
                    continue
                for _stream, entries in response:
                    for entry_id, fields in entries:
                        last_id = entry_id
                        payload = fields.get("payload")
                        if payload:
                            await self._broadcast(payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Redis restarted or the connection dropped. Wait and resume
                # from live rather than crashing the relay.
                await asyncio.sleep(2.0)
                last_id = "$"

    async def _broadcast(self, payload: str) -> None:
        """Send one event to every client, dropping those that have closed."""
        dead: list[WebSocket] = []
        for client in list(self._clients):
            try:
                await client.send_text(payload)
            except Exception:
                dead.append(client)
        for client in dead:
            self._clients.discard(client)

    @property
    def client_count(self) -> int:
        """How many browsers are currently attached."""
        return len(self._clients)


hub = EventHub()


def summarise(event: dict[str, Any]) -> str:
    """One-line rendering of an event, used by the terminal-style UI panel."""
    return json.dumps({
        "ts": event.get("ts"),
        "kind": event.get("kind"),
        "actor": event.get("actor"),
        "message": event.get("message"),
        "incident_id": event.get("incident_id"),
    })
