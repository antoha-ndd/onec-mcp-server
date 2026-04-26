from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:  # pragma: no cover - optional dependency at import time
    import win32crypt
except ImportError:  # pragma: no cover - optional dependency at import time
    win32crypt = None

from .logging_utils import get_logger
from .models import Credentials, InfobaseAddress, SaveConnectionProfileRequest

logger = get_logger("profile_store")


class ProfileStoreError(RuntimeError):
    """Raised when a saved connection profile cannot be read or written."""


@dataclass(frozen=True, slots=True)
class StoredConnectionProfile:
    profile_name: str
    address: InfobaseAddress
    credentials: Credentials
    connector_version: str


class ConnectionProfileStore:
    def __init__(self, storage_path: Path | None = None) -> None:
        self.storage_path = storage_path or self._default_storage_path()

    def save(self, request: SaveConnectionProfileRequest) -> dict[str, Any]:
        logger.info(
            "Saving connection profile name=%s kind=%s storage=%s",
            request.profile_name,
            request.address.kind,
            self.storage_path,
        )
        payload = self._read_storage()
        payload["profiles"][request.profile_name] = {
            "address": request.address.model_dump(),
            "username": request.credentials.username,
            "password": self._encrypt(request.credentials.password),
            "connector_version": request.connector_version,
        }
        self._write_storage(payload)
        return {
            "profile_name": request.profile_name,
            "address": request.address.model_dump(),
            "username": request.credentials.username,
            "connector_version": request.connector_version,
            "storage_path": str(self.storage_path),
        }

    def list_profiles(self) -> dict[str, Any]:
        logger.debug("Listing connection profiles from %s", self.storage_path)
        payload = self._read_storage()
        profiles = []
        for profile_name, raw_profile in sorted(payload["profiles"].items()):
            address = raw_profile.get("address", {})
            profiles.append(
                {
                    "profile_name": profile_name,
                    "address": address,
                    "username": raw_profile.get("username"),
                    "connector_version": raw_profile.get("connector_version", "auto"),
                }
            )
        return {
            "profiles": profiles,
            "count": len(profiles),
            "storage_path": str(self.storage_path),
        }

    def delete(self, profile_name: str) -> dict[str, Any]:
        logger.info("Deleting connection profile name=%s storage=%s", profile_name, self.storage_path)
        payload = self._read_storage()
        if profile_name not in payload["profiles"]:
            raise ProfileStoreError(f"Profile '{profile_name}' was not found.")
        del payload["profiles"][profile_name]
        self._write_storage(payload)
        return {
            "profile_name": profile_name,
            "deleted": True,
            "storage_path": str(self.storage_path),
        }

    def resolve(self, profile_name: str) -> StoredConnectionProfile:
        logger.debug("Resolving connection profile name=%s", profile_name)
        payload = self._read_storage()
        raw_profile = payload["profiles"].get(profile_name)
        if raw_profile is None:
            raise ProfileStoreError(f"Profile '{profile_name}' was not found.")

        return StoredConnectionProfile(
            profile_name=profile_name,
            address=InfobaseAddress.model_validate(raw_profile["address"]),
            credentials=Credentials(
                username=raw_profile.get("username"),
                password=self._decrypt(raw_profile.get("password")),
            ),
            connector_version=raw_profile.get("connector_version", "auto"),
        )

    def _default_storage_path(self) -> Path:
        appdata = os.getenv("LOCALAPPDATA") or os.getenv("APPDATA")
        if appdata:
            return Path(appdata) / "onec-mcp-server" / "connection-profiles.json"
        return Path.home() / ".onec-mcp-server" / "connection-profiles.json"

    def _read_storage(self) -> dict[str, Any]:
        if not self.storage_path.exists():
            return {"profiles": {}}

        try:
            raw_text = self.storage_path.read_text(encoding="utf-8")
            payload = json.loads(raw_text)
        except (OSError, json.JSONDecodeError) as exc:
            raise ProfileStoreError(f"Cannot read profile storage: {exc!s}") from exc

        if not isinstance(payload, dict):
            raise ProfileStoreError("Profile storage is corrupted.")
        profiles = payload.get("profiles", {})
        if not isinstance(profiles, dict):
            raise ProfileStoreError("Profile storage is corrupted.")
        return {"profiles": profiles}

    def _write_storage(self, payload: dict[str, Any]) -> None:
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        self.storage_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def _encrypt(self, value: str | None) -> str | None:
        if value is None:
            return None
        data = value.encode("utf-8")
        if win32crypt is None:  # pragma: no cover - depends on local environment
            return "plain:" + base64.b64encode(data).decode("ascii")
        encrypted_blob = win32crypt.CryptProtectData(data, "onec-mcp-server", None, None, None, 0)
        return "dpapi:" + base64.b64encode(encrypted_blob).decode("ascii")

    def _decrypt(self, value: str | None) -> str | None:
        if value is None:
            return None
        if value.startswith("dpapi:"):
            if win32crypt is None:  # pragma: no cover - depends on local environment
                raise ProfileStoreError("pywin32 is required to decrypt saved passwords.")
            encrypted_blob = base64.b64decode(value.removeprefix("dpapi:"))
            return win32crypt.CryptUnprotectData(encrypted_blob, None, None, None, 0)[1].decode("utf-8")
        if value.startswith("plain:"):
            return base64.b64decode(value.removeprefix("plain:")).decode("utf-8")
        raise ProfileStoreError("Unknown password protection format in profile storage.")
