# -*- coding: utf-8 -*-
"""
Agent Reach MCP Server — expose doctor/status as MCP tool.

Run: python -m agent_reach.integrations.mcp_server

Agent Reach is an installer + doctor tool. For actual reading/searching,
agents should call upstream tools directly (twitter-cli, yt-dlp, mcporter, etc.).
"""

import asyncio
import json
import sys

from loguru import logger

from agent_reach.config import Config
from agent_reach.core import AgentReach
from agent_reach.x_fetch import (
    DEFAULT_FETCH_COUNT,
    DEFAULT_FOLLOW_FILE,
    MAX_FETCH_COUNT,
    XBoardError,
    account_result_to_dict,
    clamp_count,
    fetch_accounts,
    resolve_handles,
)

try:
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.types import TextContent, Tool
    HAS_MCP = True
except ImportError:
    HAS_MCP = False


def _run_fetch_follows(arguments: dict) -> dict:
    """Fetch recent original posts for a follow-list (or an ad-hoc handle list).

    Returns a stable envelope: ``{"ok": True, "count": N, "accounts": [...]}`` on
    success, or ``{"ok": False, "error": "..."}`` for a setup failure (no cookies,
    or no handles and an empty/missing follow-list). Per-handle failures are
    carried inside each account, not raised.
    """
    count = clamp_count(arguments.get("count"))
    try:
        handles = resolve_handles(arguments.get("handles"), DEFAULT_FOLLOW_FILE)
    except XBoardError as exc:
        return {"ok": False, "error": str(exc)}
    if not handles:
        return {
            "ok": False,
            "error": (
                "No handles given and the follow-list is empty. Pass 'handles', "
                f"or add one @handle per line to {DEFAULT_FOLLOW_FILE}."
            ),
        }
    try:
        accounts = fetch_accounts(handles, count)
    except XBoardError as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "count": len(accounts),
        "accounts": [account_result_to_dict(a) for a in accounts],
    }


def _run_fetch_user_posts(arguments: dict) -> dict:
    """Fetch recent original posts for a single handle.

    Returns ``{"ok": True, "account": {...}}`` or ``{"ok": False, "error": ...}``.
    """
    handle = (arguments.get("handle") or "").strip().lstrip("@").strip()
    if not handle:
        return {"ok": False, "error": "A 'handle' is required."}
    count = clamp_count(arguments.get("count"))
    try:
        accounts = fetch_accounts([handle], count)
    except XBoardError as exc:
        return {"ok": False, "error": str(exc)}
    if not accounts:
        # fetch_accounts returns one result per handle today, so this is an
        # internal invariant guard — surface it truthfully rather than letting
        # an IndexError fall through to the generic catch-all.
        return {"ok": False, "error": f"No result returned for handle '{handle}'."}
    return {"ok": True, "account": account_result_to_dict(accounts[0])}


def build_tool_list():
    """Build the MCP Tool list. Requires ``mcp`` to be installed (uses ``Tool``)."""
    return [
        Tool(name="get_status",
             description="Get Agent Reach status: which channels are installed and active.",
             inputSchema={"type": "object", "properties": {}}),
        Tool(
            name="fetch_follows",
            description=(
                "Fetch recent original X (Twitter) posts for a follow-list. "
                "Pass 'handles' to fetch specific accounts, or omit it to use the "
                f"saved follow-list at {DEFAULT_FOLLOW_FILE}. Returns original "
                "posts only (no replies/reposts) as JSON. Results land in your "
                f"context, so keep 'count' small (default {DEFAULT_FETCH_COUNT}, "
                f"max {MAX_FETCH_COUNT})."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "handles": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "X handles (with or without @). Omit to use the saved follow-list.",
                    },
                    "count": {
                        "type": "integer",
                        "description": f"Posts per account (default {DEFAULT_FETCH_COUNT}, max {MAX_FETCH_COUNT}).",
                        "minimum": 1,
                        "maximum": MAX_FETCH_COUNT,
                    },
                },
            },
        ),
        Tool(
            name="fetch_user_posts",
            description=(
                "Fetch recent original X (Twitter) posts for a single handle. "
                "Returns original posts only (no replies/reposts) as JSON."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "handle": {
                        "type": "string",
                        "description": "X handle (with or without @).",
                    },
                    "count": {
                        "type": "integer",
                        "description": f"Posts to fetch (default {DEFAULT_FETCH_COUNT}, max {MAX_FETCH_COUNT}).",
                        "minimum": 1,
                        "maximum": MAX_FETCH_COUNT,
                    },
                },
                "required": ["handle"],
            },
        ),
    ]


def create_server():
    if not HAS_MCP:
        print("MCP not installed. Install: pip install agent-reach[mcp]", file=sys.stderr)
        sys.exit(1)

    server = Server("agent-reach")
    config = Config()
    eyes = AgentReach(config)

    @server.list_tools()
    async def list_tools():
        return build_tool_list()

    @server.call_tool()
    async def call_tool(name: str, arguments: dict):
        try:
            arguments = arguments or {}
            if name == "get_status":
                result = eyes.doctor_report()
            elif name == "fetch_follows":
                # twitter-cli runs as a blocking subprocess; keep the stdio loop
                # responsive by running the fetch off the event loop.
                result = await asyncio.to_thread(_run_fetch_follows, arguments)
            elif name == "fetch_user_posts":
                result = await asyncio.to_thread(_run_fetch_user_posts, arguments)
            else:
                result = f"Unknown tool: {name}"

            text = json.dumps(result, ensure_ascii=False, indent=2) if isinstance(result, (dict, list)) else str(result)
            return [TextContent(type="text", text=text)]
        except Exception as e:
            # Last-resort net so one bad tool call can't crash the stdio loop.
            # Keep the JSON envelope (so a consumer parsing {"ok": ...} still
            # works on the failure path) and name the exception type so a real
            # bug is distinguishable from an ordinary operational error. The
            # traceback goes to stderr — never stdout, which carries the MCP
            # protocol.
            logger.exception(f"Unhandled error in MCP tool {name!r}")
            err = {"ok": False, "error": f"Internal error in tool '{name}': {type(e).__name__}: {e}"}
            return [TextContent(type="text", text=json.dumps(err, ensure_ascii=False, indent=2))]

    return server


async def main():
    server = create_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
