"""Idle MCP sessions are ended so they stop holding memory."""

import time

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.testclient import TestClient

from obsidian_vault_mcp.session_reaper import SessionReaper

HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}
LIST_TOOLS = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


def make_app(idle_timeout: float, sweep_interval: float = 0.05):
    # A fresh server per test: a session manager can only run once.
    server = FastMCP(
        "reaper-test",
        stateless_http=False,
        json_response=True,
        streamable_http_path="/",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )

    @server.tool()
    def ping() -> str:
        return "pong"

    app = server.streamable_http_app()
    reaper = SessionReaper(
        server.session_manager,
        idle_timeout=idle_timeout,
        sweep_interval=sweep_interval,
    )
    reaper.install(app)
    return app, server.session_manager, reaper


def open_session(client) -> str:
    response = client.post("/", json=INITIALIZE, headers=HEADERS)
    assert response.status_code == 200
    return response.headers["mcp-session-id"]


def wait_until(condition, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def test_idle_session_is_ended_and_returns_404():
    app, manager, reaper = make_app(idle_timeout=0.2)
    with TestClient(app) as client:
        sid = open_session(client)
        assert sid in manager._server_instances

        assert wait_until(lambda: not manager._server_instances)
        assert reaper._last_seen == {}

        stale = client.post(
            "/", json=LIST_TOOLS, headers={**HEADERS, "mcp-session-id": sid}
        )
        assert stale.status_code == 404


def test_active_session_is_kept():
    app, manager, _ = make_app(idle_timeout=0.5)
    with TestClient(app) as client:
        sid = open_session(client)
        for _ in range(10):
            response = client.post(
                "/", json=LIST_TOOLS, headers={**HEADERS, "mcp-session-id": sid}
            )
            assert response.status_code == 200
            time.sleep(0.1)
        assert sid in manager._server_instances


def test_unknown_session_ids_are_not_tracked():
    app, _, reaper = make_app(idle_timeout=60)
    with TestClient(app) as client:
        response = client.post(
            "/", json=LIST_TOOLS, headers={**HEADERS, "mcp-session-id": "made-up"}
        )
        assert response.status_code == 404
        assert reaper._last_seen == {}
        assert reaper._in_flight == {}
