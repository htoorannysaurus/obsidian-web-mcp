"""Per-call usage log shared by Joe's MCP servers (Tasks, Notebook, Claude Code).

Canonical copy: ~/projects/mcp-usage/mcp_usage.py. Each server vendors an
identical copy inside its package; edit the canonical one and run sync.sh.

One row per tool call, in one SQLite database for all servers. A row records
who called (MCP client name and version, OAuth client id, session) and what
happened (tool, argument names, outcome, error type, duration, result size).
Argument values and results are never stored, so task text, note contents and
prompts stay out. Logging can never fail or slow a tool call beyond one local
insert; any problem is logged as a warning and dropped.
"""

import base64
import json
import logging
import os
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

DB_PATH = os.environ.get(
    "MCP_USAGE_DB", os.path.expanduser("~/.local/share/mcp-usage/usage.db")
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,              -- UTC, ISO 8601
    server TEXT NOT NULL,          -- tasks | notebook | claude-code
    tool TEXT NOT NULL,
    ok INTEGER NOT NULL,
    error_type TEXT,
    duration_ms INTEGER,
    client_name TEXT,              -- from MCP initialize, e.g. claude-ai
    client_version TEXT,
    client_id TEXT,                -- OAuth client id, or static-token
    session_id TEXT,               -- Mcp-Session-Id header
    arg_keys TEXT,                 -- JSON list of argument names, never values
    result_chars INTEGER,          -- size of the text returned to the model
    source TEXT NOT NULL DEFAULT 'live'  -- live | journald (backfilled)
);
CREATE INDEX IF NOT EXISTS calls_ts ON calls(ts);
CREATE INDEX IF NOT EXISTS calls_server_tool ON calls(server, tool);
"""


def connect(path: str | None = None) -> sqlite3.Connection:
    path = path or DB_PATH
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, mode=0o700, exist_ok=True)
    new = not os.path.exists(path)
    conn = sqlite3.connect(path, timeout=5)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    if new:
        os.chmod(path, 0o600)
    return conn


def _client_id(authorization: str) -> str | None:
    """Read the client id from an already-verified bearer token. Never stores the token."""
    if not authorization.startswith("Bearer "):
        return None
    parts = authorization[7:].split(".")
    if len(parts) != 3:
        return "static-token"
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        return str(json.loads(base64.urlsafe_b64decode(padded))["client_id"])
    except Exception:
        return "unknown-token"


def caller_info(mcp: Any) -> dict[str, Any]:
    """Client name, version, session and OAuth client for the current request."""
    info: dict[str, Any] = {}
    try:
        rc = mcp.get_context().request_context
    except Exception:  # not inside a request (tests, direct calls)
        return info
    try:
        client = rc.session.client_params.clientInfo
        info["client_name"] = client.name
        info["client_version"] = client.version
    except Exception:
        pass
    headers = getattr(getattr(rc, "request", None), "headers", None)
    if headers is not None:
        info["session_id"] = headers.get("mcp-session-id")
        info["client_id"] = _client_id(headers.get("authorization", ""))
    return info


def _error_type(structured: Any, content: Any) -> str | None:
    if isinstance(structured, dict) and "error" in structured:
        err = structured["error"]
        return (err.get("type") if isinstance(err, dict) else None) or "TOOL_ERROR"
    for block in content or []:
        try:
            err = json.loads(getattr(block, "text", "") or "").get("error")
            if isinstance(err, dict) and err.get("type"):
                return err["type"]
        except Exception:
            continue
    return None


def outcome(result: Any) -> tuple[bool, str | None, int | None]:
    """(ok, error_type, result_chars) for whatever ToolManager.call_tool returned."""
    structured = None
    is_error = False
    if hasattr(result, "isError") and hasattr(result, "content"):  # CallToolResult
        content, structured, is_error = result.content, result.structuredContent, result.isError
    elif isinstance(result, tuple) and len(result) == 2:
        content, structured = result
    elif isinstance(result, (list, tuple)):
        content = result
    else:  # convert_result=False: the tool's own return value
        content = []
        structured = result if isinstance(result, dict) else None
        try:
            chars = len(json.dumps(result, default=str))
        except Exception:
            chars = None
        err = _error_type(structured, [])
        return err is None, err, chars
    chars = sum(len(getattr(block, "text", "") or "") for block in content or [])
    err = _error_type(structured, content)
    if is_error and err is None:
        err = "TOOL_ERROR"
    return err is None, err, chars


def record(server: str, tool: str, ok: bool, *, path: str | None = None, **fields: Any) -> None:
    try:
        conn = connect(path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO calls (ts, server, tool, ok, error_type, duration_ms, "
                    "client_name, client_version, client_id, session_id, arg_keys, "
                    "result_chars, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        fields.get("ts") or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        server,
                        tool,
                        int(ok),
                        fields.get("error_type"),
                        fields.get("duration_ms"),
                        fields.get("client_name"),
                        fields.get("client_version"),
                        fields.get("client_id"),
                        fields.get("session_id"),
                        fields.get("arg_keys"),
                        fields.get("result_chars"),
                        fields.get("source", "live"),
                    ),
                )
        finally:
            conn.close()
    except Exception:
        logger.warning("Could not record MCP usage for %s", tool, exc_info=True)


def instrument(mcp: Any, server: str) -> None:
    """Log every tool call on a FastMCP server, whatever tool it is.

    Wraps the tool manager's call_tool, which FastMCP looks up on every
    request, so new tools are covered without touching them.
    """
    manager = mcp._tool_manager
    if getattr(manager.call_tool, "_mcp_usage", False):
        return
    original = manager.call_tool

    async def call_tool(name, arguments, *args, **kwargs):
        started = time.perf_counter()
        info = caller_info(mcp)
        keys = json.dumps(sorted(arguments)) if isinstance(arguments, dict) else None
        try:
            result = await original(name, arguments, *args, **kwargs)
        except Exception as exc:
            message = str(exc)
            kind = "UNKNOWN_TOOL" if message.startswith("Unknown tool") else type(exc).__name__
            record(
                server, name, False, error_type=kind, arg_keys=keys,
                duration_ms=round((time.perf_counter() - started) * 1000), **info,
            )
            raise
        ok, error_type, chars = outcome(result)
        record(
            server, name, ok, error_type=error_type, arg_keys=keys, result_chars=chars,
            duration_ms=round((time.perf_counter() - started) * 1000), **info,
        )
        return result

    call_tool._mcp_usage = True  # type: ignore[attr-defined]
    manager.call_tool = call_tool
