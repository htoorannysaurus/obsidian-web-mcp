"""End MCP sessions that have gone idle, so their memory is freed.

mcp 1.26 keeps every stateful streamable-HTTP session in
StreamableHTTPSessionManager._server_instances until the client sends an HTTP
DELETE. claude.ai, Claude Code and Muse never send one, so every session ever
opened (its transport, task groups, memory streams, lifespan state, and the
last response it sent, held by the transport's message router) stays in memory
for the life of the process.

SessionReaper ends a session after VAULT_MCP_SESSION_IDLE_TIMEOUT seconds with
no request, the same way mcp>=1.27's session_idle_timeout does. A client that
returns later gets 404 and opens a new session, as the MCP spec requires.
Once the SDK is upgraded, setting mcp.session_manager.session_idle_timeout can
replace this module.
"""

import contextlib
import logging
import os
import time
from typing import Any, Callable

import anyio

logger = logging.getLogger(__name__)

# Longest gap seen between calls in one Notebook session was 16 hours
# (Claude Code, Nov 2026), so a day keeps every real session alive.
SESSION_IDLE_TIMEOUT = float(
    os.environ.get("VAULT_MCP_SESSION_IDLE_TIMEOUT", str(24 * 60 * 60))
)
SWEEP_INTERVAL = min(300.0, SESSION_IDLE_TIMEOUT / 4)

_SESSION_HEADER = b"mcp-session-id"


class SessionReaper:
    """Track per-session activity and terminate sessions idle past a timeout."""

    def __init__(
        self,
        manager: Any,
        idle_timeout: float = SESSION_IDLE_TIMEOUT,
        sweep_interval: float = SWEEP_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._manager = manager
        self._idle_timeout = idle_timeout
        self._sweep_interval = sweep_interval
        self._clock = clock
        self._last_seen: dict[str, float] = {}
        self._in_flight: dict[str, int] = {}

    @property
    def _sessions(self) -> dict[str, Any]:
        return self._manager._server_instances

    def install(self, app: Any) -> None:
        """Record activity on every MCP request and sweep while the app runs."""
        original_handle = self._manager.handle_request

        async def handle_request(scope, receive, send):
            sid = _session_id(scope)
            # Only track ids the server issued, so made-up or expired ids
            # cannot add entries.
            if sid is None or sid not in self._sessions:
                return await original_handle(scope, receive, send)
            self._in_flight[sid] = self._in_flight.get(sid, 0) + 1
            self._last_seen[sid] = self._clock()
            try:
                return await original_handle(scope, receive, send)
            finally:
                remaining = self._in_flight.get(sid, 1) - 1
                if remaining > 0:
                    self._in_flight[sid] = remaining
                else:
                    self._in_flight.pop(sid, None)
                if sid in self._sessions:
                    self._last_seen[sid] = self._clock()

        self._manager.handle_request = handle_request

        original_lifespan = app.router.lifespan_context

        @contextlib.asynccontextmanager
        async def lifespan(starlette_app):
            async with original_lifespan(starlette_app) as state:
                async with anyio.create_task_group() as tg:
                    tg.start_soon(self.run)
                    try:
                        yield state
                    finally:
                        tg.cancel_scope.cancel()

        app.router.lifespan_context = lifespan

    async def run(self) -> None:
        while True:
            await anyio.sleep(self._sweep_interval)
            try:
                await self.sweep()
            except Exception:
                logger.exception("Idle MCP session sweep failed")

    async def sweep(self) -> int:
        """Terminate idle sessions. Returns how many were ended."""
        now = self._clock()
        sessions = self._sessions
        for sid in [s for s in self._last_seen if s not in sessions]:
            self._last_seen.pop(sid, None)

        reaped = 0
        for sid, transport in list(sessions.items()):
            # A session first noticed here (created by its initialize request,
            # before it had an id) starts its idle clock now.
            last_seen = self._last_seen.setdefault(sid, now)
            if self._in_flight.get(sid) or now - last_seen < self._idle_timeout:
                continue
            sessions.pop(sid, None)
            self._last_seen.pop(sid, None)
            try:
                await transport.terminate()
            except Exception:
                logger.warning("Could not terminate idle session %s", sid, exc_info=True)
            reaped += 1
        if reaped:
            logger.info(
                "Ended %d idle MCP sessions; %d still open", reaped, len(sessions)
            )
        return reaped


def _session_id(scope) -> str | None:
    for key, value in scope.get("headers", ()):
        if key == _SESSION_HEADER:
            return value.decode("latin-1")
    return None
