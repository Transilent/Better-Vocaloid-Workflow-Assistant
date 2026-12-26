"""Wave 3B verification: primitives/errors/cache, Pydantic v2 config & job specs, SQLite WAL presets, single job lock, ComponentSpec engine, and ScoreProject IR."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from vwa.analysis import audio_primitives
from vwa.app import cache_manager, component_engine, error_recovery, runtime_deps, vwa_errors, vwa_schemas
from vwa.formats import midi_bridge, score_model
from vwa.state import preset_sqlite_store, project_state, task_contract
from vwa.tuning import curve_follow


class Wave3BPrimitivesErrorsAndCacheTest(unittest.TestCase):
    def test_vwa_error_bridges_error_recovery_and_dynamic_telemetry_allowlist(self):
        err = vwa_errors.VwaError(
            "gpu_oom",
            "显存不足，请切换 CPU 重试。",
            {"device": "dml"},
            title="显存不足",
            stage="separate",
            action="cpu",
        )
        explained = error_recovery.explain(err)
        self.assertEqual(explained["code"], "gpu_oom")
        self.assertEqual(explained["action"], "cpu")
        self.assertEqual(explained["title"], "显存不足")

        allowlist = vwa_errors.dynamic_telemetry_allowlist(root=ROOT)
        self.assertIn("roformer_onnx", allowlist)
        self.assertIn("component:chinese", allowlist)
        clean = vwa_errors.sanitize_telemetry_payload(
            {"stage": "mixdown", "roformer_onnx": "ready", "secret_user_path": "C:/Users/secret"},
            root=ROOT,
        )
        self.assertIn("stage", clean)
        self.assertIn("roformer_onnx", clean)
        self.assertNotIn("secret_user_path", clean)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            handler = vwa_errors.configure_rotating_file_handler(Path(tmp) / "logs" / "vwa.log")
            try:
                self.assertEqual(handler.backupCount, vwa_errors.DEFAULT_LOG_BACKUP_COUNT)
            finally:
                handler.close()

    def test_cache_manager_enforces_ttl_and_lru_and_respects_protected(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            mgr = cache_manager.CacheManager(data_root=tmp)
            ns = mgr.namespace_dir("analysis")
            ns.mkdir(parents=True, exist_ok=True)
            now = time.time()

            old_file = ns / "expired.npz"
            mid_file = ns / "mid.npz"
            new_file = ns / "fresh.npz"
            lock_file = ns / "active.lock"
            for p, size, age in (
                (old_file, 1000, 40 * 86400),
                (mid_file, 1000, 100),
                (new_file, 1000, 10),
                (lock_file, 16, 40 * 86400),
            ):
                p.write_bytes(b"x" * size)
                os.utime(p, (now - age, now - age))

            report = mgr.enforce("analysis", now=now, max_bytes=1200, max_age_seconds=30 * 86400)
            self.assertFalse(old_file.exists(), "TTL expired file must be evicted")
            self.assertFalse(mid_file.exists(), "Oldest LRU file must be evicted to meet quota")
            self.assertTrue(new_file.exists(), "Newest file should remain within budget")
            self.assertTrue(lock_file.exists(), "Active .lock sidecar must never be evicted")
            self.assertEqual(report["removed_files"], 2)

    def test_audio_primitives_and_curve_follow_mixed_list_tuple(self):
        self.assertAlmostEqual(audio_primitives.midi_to_hz(69.0), 440.0, places=6)
        self.assertAlmostEqual(audio_primitives.hz_to_midi(440.0), 69.0, places=6)
        self.assertAlmostEqual(audio_primitives.hz_to_midi(audio_primitives.midi_to_hz(60.5)), 60.5, places=6)

        # Regression test for launcher.log bug: mixed list/tuple points in follow_points
        pts = [[0.0, 1.0], (10.0, 2.0), [5.0, 1.5]]
        res = curve_follow.follow_points(pts, [])
        self.assertEqual(res, [(0.0, 1.0), (5.0, 1.5), (10.0, 2.0)])


class Wave3BSchemasSqliteAndSingleLockTest(unittest.TestCase):
    def test_pydantic_v2_config_and_create_job_spec(self):
        if not runtime_deps.runtime_dependency_report(root=ROOT)["pydantic_v2_available"]:
            self.skipTest("Pydantic v2 export runtime unavailable in minimal CI")
        cfg = vwa_schemas.validate_config_model({
            "schema_version": 4,
            "general": {"language": "ja", "ui_scale": 1.25},
            "future_unknown_flag": True,
        })
        self.assertEqual(cfg["general"]["language"], "ja")
        self.assertTrue(cfg["future_unknown_flag"], "Unknown future keys must be preserved")

        schema = vwa_schemas.export_config_json_schema()
        self.assertIn("properties", schema)
        self.assertIn("general", schema["properties"])
        example = vwa_schemas.export_config_example()
        self.assertEqual(example["schema_version"], 4)

        spec = vwa_schemas.build_create_job_spec(source="BV1xx411c7mD", language="yue", midi_steps=24)
        self.assertEqual(spec.language, "yue")
        self.assertEqual(spec.midi_steps, 24)
        with self.assertRaises(Exception):
            vwa_schemas.build_create_job_spec(unknown_field_xyz=1)

    def test_preset_sqlite_store_wal_and_lossless_migration(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            legacy_entries = [
                {
                    "id": "user.vocal-bright",
                    "version": "1.0.0",
                    "type": "mixdown",
                    "name": "清亮人声",
                    "alias": "bright",
                    "sha256": "a" * 64,
                    "tags": ["pop", "vocal"],
                },
                {
                    "id": "user.tuning-soft",
                    "version": "1.2.0",
                    "type": "tuning",
                    "name": "柔和调音",
                    "alias": "soft",
                    "sha256": "b" * 64,
                    "tags": ["ballad"],
                },
            ]
            (root / "library.json").write_text(json.dumps({"entries": legacy_entries}), encoding="utf-8")

            store = preset_sqlite_store.PresetSqliteStore(root)
            mig = store.ensure_migrated_from_legacy_json()
            self.assertTrue(mig["migrated"])
            self.assertEqual(mig["count"], 2)
            # Idempotent second call
            mig2 = store.ensure_migrated_from_legacy_json()
            self.assertFalse(mig2["migrated"])
            self.assertEqual(mig2["reason"], "already_migrated")

            # Verify WAL journal mode
            conn = sqlite3.connect(str(store.db_path))
            try:
                mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")
            finally:
                conn.close()

            self.assertEqual(len(store.list_entries(kind="mixdown")), 1)
            self.assertEqual(len(store.list_entries(query="ballad")), 1)
            self.assertEqual(store.get_entry("user.vocal-bright", "1.0.0")["name"], "清亮人声")
            self.assertTrue(store.delete_entry("user.vocal-bright", "1.0.0"))
            self.assertEqual(store.count(), 1)

    def test_single_reentrant_job_state_lock_unifies_project_and_contract(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            job = Path(tmp) / "song-1"
            job.mkdir()
            # Nested project_state + task_contract locking on the same thread must NOT deadlock
            with project_state.job_state_lock(job):
                with task_contract._locked(job):
                    self.assertTrue((job / "project.vwa.json.lock").is_file())
                    self.assertFalse((job / "contract.lock").exists(), "Legacy separate contract.lock must not be created")


class Wave3BComponentEngineAndScoreIRTest(unittest.TestCase):
    def test_component_catalog_pydantic_validation_and_strategy_mapping(self):
        if not runtime_deps.runtime_dependency_report(root=ROOT)["pydantic_v2_available"]:
            self.skipTest("Pydantic v2 export runtime unavailable in minimal CI")
        cat = component_engine.load_component_catalog(root=ROOT)
        self.assertEqual(len(cat.components), 16)
        self.assertEqual(cat.components["builtin"].strategy, "repair_archive")
        self.assertEqual(cat.components["chinese"].strategy, "raw_files")
        self.assertEqual(cat.components["jizura_pv"].strategy, "raw_files")
        self.assertEqual(cat.components["roformer"].strategy, "wheel_venv")
        self.assertNotIn("pedalboard", cat.components)

    def test_score_ir_pydantic_roundtrip_and_conversion_service(self):
        if not runtime_deps.runtime_dependency_report(root=ROOT)["pydantic_v2_available"]:
            self.skipTest("Pydantic v2 export runtime unavailable in minimal CI")
        proj = score_model.score_project_from_notes(
            [
                {"start_tick": 0, "duration_tick": 480, "pitch": 60, "lyric": "la"},
                {"start_tick": 480, "duration_tick": 480, "pitch": 64, "lyric": "mi"},
            ],
            title="Demo",
            source_format="svp",
        )
        self.assertEqual(proj.total_notes(), 2)
        dumped = proj.model_dump_json()
        restored = score_model.score_project_from_json(dumped)
        self.assertEqual(restored.tracks[0].notes[1].lyric, "mi")
        self.assertEqual(score_model.spec_for_format_id("svp").short_label, "SVP")
        self.assertEqual(score_model.spec_for_path("song.ustx").id, "ustx")
        with self.assertRaises(Exception):
            score_model.score_project_from_dict({
                "tracks": [{"notes": [{"start_tick": 0, "duration_tick": 480, "pitch": 200}]}]
            })

    def test_midi_bridge_configparser_qsettings_reader(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ini = Path(tmp) / "vocal2midi.ini"
            ini.write_text("device=cuda\nLanguage=zh\n[Other]\nignored=1\n", encoding="utf-8")
            parsed = midi_bridge._read_qsettings_ini(ini)
            self.assertEqual(parsed["device"], "cuda")
            self.assertEqual(parsed["Language"], "zh")
            self.assertNotIn("ignored", parsed)


if __name__ == "__main__":
    unittest.main()
