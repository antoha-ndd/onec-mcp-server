from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from onec_mcp_server.models import Credentials, InfobaseAddress, SaveConnectionProfileRequest
from onec_mcp_server.profile_store import ConnectionProfileStore


class ConnectionProfileStoreTests(unittest.TestCase):
    def test_save_list_resolve_and_delete_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            store = ConnectionProfileStore(
                storage_path=pathlib.Path(temp_dir) / "profiles.json"
            )

            saved = store.save(
                SaveConnectionProfileRequest(
                    profile_name="demo",
                    address=InfobaseAddress(kind="file", path=r"C:\Bases\Demo"),
                    credentials=Credentials(username="Admin", password="secret"),
                    connector_version="8.5",
                )
            )
            listed = store.list_profiles()
            resolved = store.resolve("demo")
            deleted = store.delete("demo")

        self.assertEqual(saved["profile_name"], "demo")
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["profiles"][0]["username"], "Admin")
        self.assertNotIn("password", listed["profiles"][0])
        self.assertEqual(resolved.address.path, r"C:\Bases\Demo")
        self.assertEqual(resolved.credentials.password, "secret")
        self.assertEqual(resolved.connector_version, "8.5")
        self.assertTrue(deleted["deleted"])


if __name__ == "__main__":
    unittest.main()
