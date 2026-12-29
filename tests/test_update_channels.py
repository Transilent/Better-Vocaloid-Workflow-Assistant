"""Tests for Strategy 1 dual-channel updates (static channels.json + natural forward graduation)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
SRC = APP / "src"
for entry in (str(APP), str(SRC)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from tools import build_update_catalog as catalog
from vwa.app import updater
from vwa.preparation import download_sources
from vwa.state.workspace_settings import SettingsState


class DualChannelUpdateTests(unittest.TestCase):
    def test_channels_url_is_mirror_eligible_github_release(self):
        self.assertEqual(download_sources.public_download_kind(updater.CHANNELS_URL), "github-release")
        routed = download_sources.download_urls(updater.CHANNELS_URL, "gh-proxy")
        self.assertTrue(routed and routed[0].startswith("https://"))
        self.assertIn("/releases/download/channels/channels.json", routed[0])

    def test_stable_to_beta_uses_static_channels_manifest_without_github_api(self):
        calls = []
        channels_doc = {
            "schema": 1,
            "channels": {
                "stable": {"version": "4.0.0", "tag": "v4.0.0", "channel": "stable", "notes": "stable notes"},
                "beta": {"version": "4.0.1-beta.2", "tag": "v4.0.1-beta.2", "channel": "beta", "notes": "beta notes"},
            },
        }
        beta_assets = {
            "version": "4.0.1-beta.2",
            "channel": "beta",
            "release_notes": "beta notes",
        }

        def reader(url, source):
            calls.append((url, source))
            if url == updater.CHANNELS_URL:
                return json.dumps(channels_doc).encode("utf-8")
            if url.endswith("/v4.0.1-beta.2/release-assets.json"):
                return json.dumps(beta_assets).encode("utf-8")
            raise AssertionError(f"Unexpected URL fetched: {url}")

        with patch.object(updater, "current_version", return_value="4.0.0"), \
             patch.object(updater, "current_channel", return_value="stable"), \
             patch.object(updater, "compatible_update", return_value={"name": updater.PROGRAM_UPDATE_NAME}):
            res = updater.check_release("gh-proxy", reader, channel="beta")

        self.assertTrue(res["available"])
        self.assertEqual(res["version"], "4.0.1-beta.2")
        self.assertEqual(res["channel"], "beta")
        self.assertEqual(res["requested_channel"], "beta")
        self.assertEqual(res["installed_channel"], "stable")
        self.assertFalse(res["awaiting_stable_graduation"])
        self.assertTrue(all("api.github.com" not in u for u, _ in calls))
        self.assertEqual(calls[0][0], updater.CHANNELS_URL)

    def test_beta_subscriber_graduates_automatically_when_stable_is_higher(self):
        channels_doc = {
            "schema": 1,
            "channels": {
                "stable": {"version": "4.0.1", "tag": "v4.0.1", "channel": "stable", "notes": "stable 4.0.1"},
                "beta": {"version": "4.0.1-beta.2", "tag": "v4.0.1-beta.2", "channel": "beta", "notes": "old beta"},
            },
        }

        def reader(url, source):
            if url in (updater.MODELSCOPE_CHANNELS_URL, updater.CHANNELS_URL):
                return json.dumps(channels_doc).encode("utf-8")
            if url.endswith("/v4.0.1/release-assets.json"):
                return json.dumps({"version": "4.0.1", "channel": "stable"}).encode("utf-8")
            raise AssertionError(f"Unexpected URL: {url}")

        with patch.object(updater, "current_version", return_value="4.0.1-beta.2"), \
             patch.object(updater, "current_channel", return_value="beta"), \
             patch.object(updater, "compatible_update", return_value={"name": updater.PROGRAM_UPDATE_NAME}):
            res = updater.check_release("auto", reader, channel="beta")

        self.assertTrue(res["available"])
        self.assertEqual(res["version"], "4.0.1")
        self.assertEqual(res["channel"], "stable")

    def test_beta_switched_to_stable_waits_for_higher_stable_without_downgrade(self):
        def reader(url, source):
            if url in (updater.MODELSCOPE_CHANNELS_URL, updater.CHANNELS_URL):
                raise OSError("channels unavailable")
            if url.endswith("/latest/download/release-assets.json"):
                return json.dumps({"version": "4.0.0", "channel": "stable", "release_notes": "stable"}).encode("utf-8")
            raise AssertionError(f"Unexpected URL: {url}")

        with patch.object(updater, "current_version", return_value="4.0.1-beta.1"), \
             patch.object(updater, "current_channel", return_value="beta"), \
             patch.object(updater, "compatible_update", return_value=None):
            res = updater.check_release("auto", reader, channel="stable")

        self.assertFalse(res["available"])
        self.assertEqual(res["version"], "4.0.0")
        self.assertTrue(res["awaiting_stable_graduation"])
        self.assertEqual(res["installed_channel"], "beta")
        self.assertEqual(res["requested_channel"], "stable")

        state = SettingsState(download_sources.update_source_options())
        state.values["update_channel"] = "stable"
        with patch.object(updater, "current_channel", return_value="beta"):
            state.set_release(res, startup=False)
        self.assertEqual(state.update["update_state"], "current")
        self.assertIn("正式版频道", state.update["message"])
        self.assertIn("自动并轨", state.update["message"])
        self.assertTrue(state.startup_view["awaiting_stable_graduation"])

    def test_beta_switched_to_stable_graduates_when_stable_ships(self):
        def reader(url, source):
            if url in (updater.MODELSCOPE_CHANNELS_URL, updater.CHANNELS_URL):
                raise OSError("channels unavailable")
            if url.endswith("/latest/download/release-assets.json"):
                return json.dumps({"version": "4.0.1", "channel": "stable", "release_notes": "stable"}).encode("utf-8")
            raise AssertionError(f"Unexpected URL: {url}")

        with patch.object(updater, "current_version", return_value="4.0.1-beta.2"), \
             patch.object(updater, "current_channel", return_value="beta"), \
             patch.object(updater, "compatible_update", return_value={"name": updater.PROGRAM_UPDATE_NAME}):
            res = updater.check_release("auto", reader, channel="stable")

        self.assertTrue(res["available"])
        self.assertFalse(res["awaiting_stable_graduation"])
        state = SettingsState(download_sources.update_source_options())
        state.values["update_channel"] = "stable"
        with patch.object(updater, "current_channel", return_value="beta"), \
             patch.object(SettingsState, "installed_quick_frontend", return_value=True):
            state.set_release(res, startup=False)
        self.assertEqual(state.update["update_state"], "available")
        self.assertIn("自动并轨回正式版", state.update["message"])

    def test_stable_falls_back_to_channels_manifest_when_latest_and_api_fail(self):
        channels_doc = {
            "schema": 1,
            "channels": {
                "stable": {"version": "4.0.2", "tag": "v4.0.2", "channel": "stable", "notes": "mirror stable"},
                "beta": {"version": "4.0.3-beta.1", "tag": "v4.0.3-beta.1", "channel": "beta"},
            },
        }

        def reader(url, source):
            if url.endswith("/latest/download/release-assets.json") or url == updater.API:
                raise OSError("rate limited")
            if url in (updater.MODELSCOPE_CHANNELS_URL, updater.CHANNELS_URL):
                return json.dumps(channels_doc).encode("utf-8")
            if url.endswith("/v4.0.2/release-assets.json"):
                return json.dumps({"version": "4.0.2", "channel": "stable"}).encode("utf-8")
            raise AssertionError(f"Unexpected URL: {url}")

        with patch.object(updater, "current_version", return_value="4.0.0"), \
             patch.object(updater, "current_channel", return_value="stable"), \
             patch.object(updater, "compatible_update", return_value=None):
            res = updater.check_release("auto", reader, channel="stable")

        self.assertTrue(res["available"])
        self.assertEqual(res["version"], "4.0.2")
        self.assertEqual(res["channel"], "stable")

    def test_build_update_catalog_creates_and_updates_channels_manifest(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp)
            runtime = folder / "manifest.json"
            runtime.write_text('{"entries":[]}', encoding="utf-8")
            channels_path = folder / "channels.json"

            cat_stable = catalog.build(
                folder,
                "4.0.0",
                notes="stable 4.0.0",
                target_manifest=runtime,
                channels_manifest=channels_path,
            )
            self.assertEqual(cat_stable["channel"], "stable")

            cat_beta = catalog.build(
                folder,
                "4.0.1-beta.1",
                notes="beta 4.0.1-beta.1",
                target_manifest=runtime,
                channels_manifest=channels_path,
            )
            self.assertEqual(cat_beta["channel"], "beta")

            manifest = json.loads(channels_path.read_text(encoding="utf-8"))
            catalog.verify_channels_manifest(manifest)
            self.assertEqual(manifest["channels"]["stable"]["version"], "4.0.0")
            self.assertEqual(manifest["channels"]["beta"]["version"], "4.0.1-beta.1")

            # Prerelease version cannot be published under --channel stable
            with self.assertRaises(ValueError):
                catalog.build(
                    folder,
                    "4.0.1-beta.2",
                    channel="stable",
                    target_manifest=runtime,
                    channels_manifest=channels_path,
                )

    def test_defer_clears_update_open_even_when_preferences_save_fails(self):
        from unittest.mock import patch
        from vwa.state.workspace_settings import SettingsState

        state = SettingsState([('自动', 'auto')])
        state.release = {'version': '4.0.0-beta.3', 'available': True}
        state.update['update_open'] = True
        with patch('vwa.state.workspace_settings.appearance_state.defer_reminder',
                   side_effect=OSError('read-only dir')):
            with self.assertRaises(OSError):
                state.defer(0)
        self.assertFalse(state.update['update_open'])

    def test_release_page_url_prefers_modelscope_for_non_direct_routes(self):
        self.assertEqual(
            updater.release_page_url('4.0.0-beta.3', 'auto'),
            updater.MODELSCOPE_RELEASES,
        )
        self.assertEqual(
            updater.release_page_url('4.0.0-beta.3', 'modelscope'),
            updater.MODELSCOPE_RELEASES,
        )
        self.assertEqual(
            updater.release_page_url('4.0.0-beta.3', 'direct'),
            updater.RELEASES + '/tag/v4.0.0-beta.3',
        )
        self.assertEqual(
            updater.release_page_url('', 'direct'),
            updater.RELEASES + '/latest',
        )


if __name__ == "__main__":
    unittest.main()
