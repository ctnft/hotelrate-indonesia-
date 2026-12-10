"""FastMCP server for hotelrate — exposes hotel price comparison as MCP tools.

Supports three transports: stdio (default), SSE, and streamable-http.
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from mcp.server.fastmcp import FastMCP

from hotelrate.apps.mcp.preflight import check_environment
from hotelrate.config import get_settings, project_root
from hotelrate.services import LiveQuoteService

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(server: FastMCP) -> AsyncIterator[dict]:
    """Initialize a shared LiveQuoteService instance for the server lifetime."""
    settings = get_settings()
    issues = check_environment(settings)

    # Log error-level issues to stderr so operators see them immediately.
    for issue in issues:
        if issue["level"] == "error":
            logger.warning(
                "Preflight: %s — fix: %s",
                issue["message"],
                issue["fix_command"],
            )

    service = LiveQuoteService(settings)
    yield {"service": service, "settings": settings, "preflight_issues": issues}


mcp = FastMCP(
    "hotelrate",
    instructions=(
        "Real-time multi-platform hotel price comparison. "
        "Query hotel rates across Trip.com, Booking.com, Agoda, and Google Hotels. "
        "Use hotel_quote for single-hotel lookups, hotel_quote_batch for bulk queries, "
        "list_platforms to see supported OTAs, and health_check to verify the system."
    ),
    lifespan=_lifespan,
)

# Register tools from the tools module — import here to trigger @mcp.tool() decorators
from hotelrate.apps.mcp.tools import register_tools  # noqa: E402

register_tools(mcp)


def _add_serve_args(parser: argparse.ArgumentParser) -> None:
    """Add --transport / --host / --port flags to *parser*."""
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport (default: stdio)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host for SSE/HTTP transport (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port for SSE/HTTP transport (default: 8080)",
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="hotelrate-mcp",
        description="Hotel rate MCP server & CLI tools",
    )
    sub = parser.add_subparsers(dest="command")

    # ── serve ──────────────────────────────────────────────────────────
    serve = sub.add_parser("serve", help="Run the MCP server (default)")
    _add_serve_args(serve)

    # ── setup ──────────────────────────────────────────────────────────
    setup = sub.add_parser("setup", help="Interactive first-time setup wizard")
    setup.add_argument(
        "--platforms",
        nargs="*",
        choices=["trip", "booking", "agoda", "traveloka", "tiket"],
        help="Platforms to configure (default: interactive prompt)",
    )
    setup.add_argument(
        "--skip-login",
        action="store_true",
        help="Skip browser login steps (useful for CI)",
    )
    setup.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="Seconds to wait for manual login per platform (default: 300)",
    )

    # ── doctor ─────────────────────────────────────────────────────────
    doctor = sub.add_parser("doctor", help="Check environment health")
    doctor.add_argument(
        "--probe",
        action="store_true",
        help="Also run live session probes (needs browser profiles)",
    )
    doctor.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Output machine-readable JSON to stdout",
    )

    # ── Top-level flags for backward compat ────────────────────────────
    # ``hotelrate-mcp --transport sse`` still works (command = None → serve)
    _add_serve_args(parser)

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """CLI entry point for ``hotelrate-mcp``."""
    args = _parse_args(argv)

    # MCP clients (Claude Code, Claude Desktop) may start the server from any
    # folder: work from the project folder so .env, reports/ and .playwright/
    # resolve the same way as when run by hand.
    root = project_root()
    if root is not None and root.is_dir():
        os.chdir(root)
    # Same as scripts/live_meta_quote.py: drive Playwright with the system
    # Node.js when available (the bundled driver can stall on Google Hotels).
    if not os.environ.get("PLAYWRIGHT_NODEJS_PATH"):
        node = shutil.which("node")
        if node:
            os.environ["PLAYWRIGHT_NODEJS_PATH"] = node

    if args.command == "setup":
        from hotelrate.apps.mcp.cli import run_setup

        run_setup(args)
    elif args.command == "doctor":
        from hotelrate.apps.mcp.cli import run_doctor

        run_doctor(args)
    else:
        # None (bare flags) or "serve" — run the MCP server.
        run_kwargs: dict = {"transport": args.transport}
        if args.transport in ("sse", "streamable-http"):
            run_kwargs["host"] = args.host
            run_kwargs["port"] = args.port
        mcp.run(**run_kwargs)


if __name__ == "__main__":
    main()
