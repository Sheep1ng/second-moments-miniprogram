from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.app.dev_sync import (
    _parse_ipconfig_adapters,
    _select_preferred_lan_ipv4,
    sync_miniprogram_api_base_url,
)


class DevSyncTests(unittest.TestCase):
    def test_selects_physical_lan_and_ignores_vpn(self) -> None:
        adapters = _parse_ipconfig_adapters(
            """
Windows IP Configuration

Ethernet adapter Radmin VPN:
   IPv4 Address. . . . . . . . . . . : 26.167.134.142

Ethernet adapter Ethernet:
   IPv4 Address. . . . . . . . . . . : 192.168.5.14
"""
        )
        self.assertEqual(
            _select_preferred_lan_ipv4(adapters),
            "192.168.5.14",
        )

    def test_updates_only_api_base_url(self) -> None:
        original = (
            "// comment\n"
            "module.exports = {\n"
            "  apiBaseUrl: 'http://10.0.0.8:8000',\n"
            "  requestTimeout: 10000\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.js"
            config_path.write_text(original, encoding="utf-8", newline="")
            with patch(
                "backend.app.dev_sync.detect_lan_ipv4",
                return_value="192.168.5.14",
            ):
                result = sync_miniprogram_api_base_url(config_path)
            updated = config_path.read_text(encoding="utf-8")

        self.assertIsNotNone(result)
        assert result is not None
        self.assertTrue(result.changed)
        self.assertEqual(result.current_url, "http://192.168.5.14:8000")
        self.assertEqual(
            updated,
            original.replace("10.0.0.8", "192.168.5.14"),
        )


if __name__ == "__main__":
    unittest.main()
