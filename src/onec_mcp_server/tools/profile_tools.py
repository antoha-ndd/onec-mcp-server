from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from ..models import DeleteConnectionProfileRequest, SaveConnectionProfileRequest
from ..profile_store import ConnectionProfileStore


def register_profile_tools(mcp: FastMCP, store: ConnectionProfileStore) -> None:
    @mcp.tool()
    def save_connection_profile(request: SaveConnectionProfileRequest) -> dict:
        """Save a reusable 1C connection profile with encrypted password storage."""
        return store.save(request)

    @mcp.tool()
    def list_connection_profiles() -> dict:
        """List saved 1C connection profiles without exposing passwords."""
        return store.list_profiles()

    @mcp.tool()
    def delete_connection_profile(request: DeleteConnectionProfileRequest) -> dict:
        """Delete a saved 1C connection profile."""
        return store.delete(request.profile_name)
