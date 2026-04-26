from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from .connection import OneCGateway
from .logging_utils import setup_logging
from .profile_store import ConnectionProfileStore
from .safety import SafetyPolicy
from .tools.analysis_tools import register_analysis_tools
from .tools.profile_tools import register_profile_tools
from .tools.read_tools import register_read_tools
from .tools.write_tools import register_write_tools


logger = setup_logging()
profile_store = ConnectionProfileStore()
gateway = OneCGateway(profile_store=profile_store)
safety = SafetyPolicy()
mcp = FastMCP(
    name="1C MCP Server",
    instructions=(
        "Use the provided tools to inspect or update 1C infobases over COM. "
        "Every tool call must include either a target infobase address or a saved profile_name."
    ),
)

register_profile_tools(mcp, profile_store)
register_read_tools(mcp, gateway, safety)
register_analysis_tools(mcp, gateway, safety)
register_write_tools(mcp, gateway, safety)


def _is_broken_resource_shutdown(exc: BaseException) -> bool:
    if isinstance(exc, BaseExceptionGroup):
        return all(_is_broken_resource_shutdown(child) for child in exc.exceptions)
    return exc.__class__.__name__ == "BrokenResourceError"


def main() -> None:
    """Run the MCP server over stdio for local desktop integrations."""
    logger.info("Starting 1C MCP server")
    try:
        mcp.run()
    except BaseExceptionGroup as exc:
        if _is_broken_resource_shutdown(exc):
            logger.info("MCP stdio client disconnected; shutting down server normally")
            return
        raise


if __name__ == "__main__":
    main()
