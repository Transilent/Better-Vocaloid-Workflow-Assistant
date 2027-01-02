"""Regression tests for Chorus harmony generation (U2), damage scanner/declick (U3), and unison/lane binding (U4)."""
from __future__ import annotations

import importlib.util as _importlib_util
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
_HAS_PYSIDE6 = _importlib_util.find_spec('PySide6') is not None


def _write_pcm_wav(path: Path, samples: np.ndarray, *, rate: int = 44100) -> Path:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm16 = np.rint(clipped * 32767.0).astype('<i2')
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm16.tobytes())
    return path


def _write_damaged_wav(path: Path, *, duration_s: float = 2.0, rate: int = 44100) -> Path:
    """Create a synthetic vocal WAV containing a flat-top clip, a 1-sample click impulse, and a low-freq pop."""
    t = np.arange(int(round(duration_s * rate)), dtype=np.float64) / rate
    x = 0.20 * np.sin(2.0 * np.pi * 261.63 * t)
    # 1) Clip plateau around 0.40s (12 samples pinned at 0.92)
    clip_i = int(0.40 * rate)
    x[clip_i:clip_i + 12] = 0.92
    # 2) Sharp impulse click around 0.95s
    click_i = int(0.95 * rate)
    x[click_i] += 0.72
    x[click_i + 1] -= 0.58
    # 3) Low-frequency plosive pop around 1.45s (55 Hz burst for 80 ms)
    pop_a, pop_b = int(1.42 * rate), int(1.50 * rate)
    env = np.hanning(pop_b - pop_a)
    x[pop_a:pop_b] += 0.85 * env * np.sin(2.0 * np.pi * 55.0 * (t[pop_a:pop_b] - t[pop_a]))
    return _write_pcm_wav(path, x, rate=rate)


def _write_clean_sine_wav(path: Path, *, freq_hz: float = 261.63, duration_s: float = 2.0, rate: int = 44100) -> Path:
    t = np.arange(int(round(duration_s * rate)), dtype=np.float64) / rate
    x = 0.22 * np.sin(2.0 * np.pi * freq_hz * t)
    return _write_pcm_wav(path, x, rate=rate)


def _varlen(value: int) -> bytes:
    buf = [value & 0x7F]
    value >>= 7
    while value:
        buf.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(buf))


def _write_two_lane_midi(path: Path, *, bpm: float = 120.0, ticks_per_beat: int = 480) -> Path:
    """Create a 2-lane MIDI (Lead + Harmony) spanning 0.0..2.0s in C major."""
    tempo = max(1, round(60_000_000.0 / bpm))

    def _track_chunk(name: str, notes: list[tuple[int, int, int]]) -> bytes:
        ev = bytearray()
        ev += _varlen(0) + b'\xFF\x51\x03' + tempo.to_bytes(3, 'big')
        raw_name = name.encode('utf-8')
        ev += _varlen(0) + b'\xFF\x03' + _varlen(len(raw_name)) + raw_name
        cursor = 0
        for onset, dur, pitch in notes:
            ev += _varlen(max(0, onset - cursor)) + bytes([0x90, pitch, 100])
            ev += _varlen(dur) + bytes([0x80, pitch, 0])
            cursor = onset + dur
        ev += _varlen(0) + b'\xFF\x2F\x00'
        return b'MTrk' + struct.pack('>I', len(ev)) + bytes(ev)

    # C major scale notes: C4 (60), D4 (62), E4 (64), G4 (67) across 0..2s
    lead_notes = [
        (0, 440, 64),       # E4: 0.00..0.46s
        (480, 440, 65),     # F4: 0.50..0.96s
        (960, 440, 67),     # G4: 1.00..1.46s
        (1440, 440, 64),    # E4: 1.50..1.96s
    ]
    harmony_notes = [
        (0, 440, 60),       # C4
        (480, 440, 62),     # D4
        (960, 440, 64),     # E4
        (1440, 440, 60),    # C4
    ]
    header = b'MThd' + struct.pack('>IHHH', 6, 1, 2, ticks_per_beat)
    path.write_bytes(header + _track_chunk('Lead', lead_notes) + _track_chunk('Harmony', harmony_notes))
    return path


class ChorusReviewServiceUnitTests(unittest.TestCase):
    """Qt-free unit tests for damage hit formatting and unison spread detection."""

    def test_format_damage_hits_sorts_by_time_and_labels(self):
        from vwa.chorus.chorus_review_service import format_damage_hits

        raw = [
            {'kind': 'depop', 'start': 1.4, 'end': 1.5, 'score': 18.2},
            {'kind': 'declick', 'start': 0.95, 'end': 0.9501, 'score': 24.5},
            {'kind': 'declip', 'start': 0.4, 'end': 0.4005, 'score': 12.0},
            {'kind': 'unknown', 'start': 0.1, 'end': 0.2, 'score': 99.0},
        ]
        rows = format_damage_hits(raw, track_id='trk-1')
        self.assertEqual([r['kind'] for r in rows], ['declip', 'declick', 'depop'])
        self.assertEqual([r['label'] for r in rows], ['爆音', '咔嗒', '喷麦'])
        self.assertEqual([r['index'] for r in rows], [0, 1, 2])
        self.assertTrue(all(r['trackId'] == 'trk-1' for r in rows))
        self.assertTrue(all(r['detail'] for r in rows))

    def test_detect_unison_spread_flags_divergent_and_skips_harmonized(self):
        from vwa.chorus.chorus_project import ChorusProject, Edit, Recording
        from vwa.chorus.chorus_review_service import detect_unison_spread

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            wa = _write_clean_sine_wav(root / 'singer_a.wav', duration_s=2.0)
            wb = _write_clean_sine_wav(root / 'singer_b.wav', duration_s=2.0)
            ta = Recording.read(wa, 'vocal', identity='a')
            tb = Recording.read(wb, 'vocal', identity='b')
            proj = ChorusProject.fresh('Unison').add((ta, tb))

            step = 0.01
            n = 200
            ma = np.full(n, 64.0, dtype=np.float32)
            mb = np.full(n, 64.0, dtype=np.float32)
            # Diverge by +95 cents from 0.50s to 1.20s (0.70s > 0.25s)
            mb[50:120] = 64.95
            curves = {'a': (ma, step), 'b': (mb, step)}

            issues = detect_unison_spread(proj, (ta, tb), curves)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0]['index'], 0)
            self.assertEqual(issues[0]['trackA'], 'a')
            self.assertEqual(issues[0]['trackB'], 'b')
            self.assertGreaterEqual(issues[0]['peakCents'], 85.0)
            self.assertAlmostEqual(issues[0]['start'], 0.50, delta=0.03)
            self.assertAlmostEqual(issues[0]['end'], 1.20, delta=0.03)

            # Adding a harmony pitch edit on track B over that span suppresses the unison alert
            harmonized = proj.replace_region(
                'b', 'pitch', 0.45, 1.25,
                (Edit('b', 'pitch', 0.45, 1.25, -300.0, manual=True, basis='harmony:lower_3rd'),),
            )
            self.assertEqual(detect_unison_spread(harmonized, (ta, tb), curves), ())


@unittest.skipUnless(_HAS_PYSIDE6, 'Qt 6 unavailable')
class ChorusHarmonyDamageAndUnisonQtTests(unittest.TestCase):
    """End-to-end Qt6 offscreen tests for U2, U3, and U4 in Chorus workbench."""

    @classmethod
    def _ensure_qt(cls):
        try:
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            os.environ.setdefault('QT_QUICK_BACKEND', 'software')
            from PySide6.QtGui import QGuiApplication
        except ImportError as exc:
            raise unittest.SkipTest('Qt 6 unavailable') from exc
        return QGuiApplication.instance() or QGuiApplication([])

    def test_u2_u3_u4_workflows_and_qml_controls(self):
        app = self._ensure_qt()
        from PySide6.QtCore import QObject, QUrl, qInstallMessageHandler
        from PySide6.QtTest import QTest
        from tests.qt_harness import wait_until
        from vwa.chorus.chorus_audio import recording_key, render_track
        from vwa.ui.quick_app import create_workspace

        warnings = []
        old = qInstallMessageHandler(lambda kind, ctx, msg: warnings.append(msg) if '.qml' in msg else None)
        self.addCleanup(qInstallMessageHandler, old)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            vocal_a = _write_damaged_wav(root / 'lead_a.wav', duration_s=2.0)
            vocal_b = _write_clean_sine_wav(root / 'choir_b.wav', duration_s=2.0)
            take_wav = _write_clean_sine_wav(root / 'alt_take.wav', duration_s=2.0)
            score_mid = _write_two_lane_midi(root / 'duet.mid')

            engine, window, bridge, _ = create_workspace(app, root=ROOT, show=True, viewport=(1280, 820), scale=100)
            try:
                bridge.navigate('chorus', skip_song_apply=True)
                chorus = bridge.chorus
                wait_until(
                    lambda: (p := window.findChild(QObject, 'chorusPage')) is not None and p.isVisible(),
                    10, 'chorus page load', fatal=warnings,
                )
                page = window.findChild(QObject, 'chorusPage')

                # Import vocal track A & 2-lane MIDI score
                chorus.importAudio('vocal', [QUrl.fromLocalFile(str(vocal_a))])
                wait_until(lambda: not chorus.worker.kind and len(chorus.project.tracks) == 1, 10, 'import vocal a', fatal=warnings)
                chorus.importScore(QUrl.fromLocalFile(str(score_mid)))
                wait_until(lambda: not chorus.worker.kind and chorus.project.score is not None, 10, 'import 2-lane score', fatal=warnings)

                track_a = chorus.project.tracks[0]
                lanes = chorus.project.score.lanes
                self.assertEqual(len(lanes), 2)

                # --- Verify QML controls exist ---
                for obj_name in (
                    'chorusHarmonySection', 'chorusHarmonyMode', 'chorusGenerateHarmonyBtn',
                    'chorusScanDamageBtn', 'chorusRepairDeclickBtn', 'chorusDamageHitsList',
                    'chorusAllLanesMatch', 'chorusRegionLaneCombo', 'chorusBindRegionLaneBtn',
                ):
                    self.assertIsNotNone(page.findChild(QObject, obj_name), f'Missing QML object: {obj_name}')

                # --- U2: DP Voice-Leading Harmony Generation ---
                # Inject deterministic F0 curve matching the 4 lead notes (E4, F4, G4, E4)
                step = 0.01
                curve_a = np.full(200, np.nan, dtype=np.float32)
                curve_a[2:44] = 64.0
                curve_a[52:94] = 65.0
                curve_a[102:144] = 67.0
                curve_a[152:194] = 64.0
                chorus._curves[recording_key(chorus.project, track_a)] = (curve_a, step)
                chorus.selectRange(0.0, 1.98)

                # Reject unsupported harmony mode
                self.assertFalse(chorus.generateHarmonyRegion('bad_mode'))

                # Generate lower_3rd harmony
                self.assertTrue(chorus.generateHarmonyRegion('lower_3rd'))
                pitch_edits = chorus.project.edits_for(track_a.id, 'pitch')
                self.assertGreaterEqual(len(pitch_edits), 3)
                self.assertTrue(all(e.basis == 'harmony:lower_3rd' for e in pitch_edits))
                self.assertIn('已生成和声', chorus.view['notice'])
                self.assertIn('调内率', chorus.view['notice'])

                # Undo reverts all generated harmony pitch edits
                chorus.undo()
                self.assertEqual(chorus.project.edits_for(track_a.id, 'pitch'), ())

                # Test closest_harmony mode as well
                self.assertTrue(chorus.generateHarmonyRegion('closest_harmony'))
                self.assertTrue(all(e.basis == 'harmony:closest_harmony' for e in chorus.project.edits_for(track_a.id, 'pitch')))
                chorus.undo()

                # --- U3: Auto Damage Scanner + Declick Repair ---
                # Wave U2 (CM-7): wide manual declick selections (> 1ms) auto-locate impulses instead of failing
                chorus.selectRange(0.20, 0.50)
                chorus.repairSelection('declick')
                self.assertEqual(len(chorus.project.edits_for(track_a.id, 'repair')), 1)
                self.assertFalse(chorus.view['error'])
                chorus.undo()
                self.assertEqual(chorus.project.edits_for(track_a.id, 'repair'), ())

                # Scan track for synthetic declip + declick + depop damage
                chorus.scanTrackDamage()
                wait_until(lambda: not chorus.worker.kind and len(chorus.view['damageHits']) > 0, 10, 'scan damage', fatal=warnings)
                hits = chorus.view['damageHits']
                detected_kinds = {h['kind'] for h in hits}
                self.assertIn('declick', detected_kinds)
                self.assertIn('declip', detected_kinds)
                self.assertIn('depop', detected_kinds)
                # Verify hits are sorted chronologically
                starts = [h['start'] for h in hits]
                self.assertEqual(starts, sorted(starts))

                # Focus first hit selects its span & centers viewport
                first_hit = hits[0]
                chorus.focusDamageHit(0)
                self.assertAlmostEqual(chorus.view['rangeFirst'], first_hit['start'], places=4)
                self.assertAlmostEqual(chorus.view['rangeLast'], first_hit['end'], places=4)

                # Apply declick hit in one click -> creates undoable 'declick' repair edit & renders cleanly
                declick_hit = next(h for h in hits if h['kind'] == 'declick')
                chorus.applyDamageHit(declick_hit['index'])
                repairs = chorus.project.edits_for(track_a.id, 'repair')
                self.assertEqual(len(repairs), 1)
                self.assertEqual(repairs[0].basis, 'declick')
                updated_declick = next(h for h in chorus.view['damageHits'] if h['index'] == declick_hit['index'])
                self.assertTrue(updated_declick['repaired'])
                rendered = render_track(chorus.project, chorus.project.track(track_a.id), 'processed')
                self.assertGreater(len(rendered), 0)

                # Undo reverts the declick repair
                chorus.undo()
                self.assertEqual(chorus.project.edits_for(track_a.id, 'repair'), ())
                reverted_declick = next(h for h in chorus.view['damageHits'] if h['index'] == declick_hit['index'])
                self.assertFalse(reverted_declick['repaired'])

                # --- U4a: Cross-Lane Auto Match (`all_lanes`) ---
                self.assertFalse(chorus.view['allLanesMatch'])
                chorus.setAllLanesMatch(True)
                self.assertTrue(chorus.view['allLanesMatch'])

                captured_lane_modes = []
                def _spy_proposals(*p_args, **p_kwargs):
                    captured_lane_modes.append(p_kwargs.get('lane_mode'))
                    return (), ()

                with patch('vwa.chorus.chorus_analysis.proposals', side_effect=_spy_proposals):
                    chorus.analyze('pitch', 'track', True, False, False, 88.0)
                    wait_until(lambda: not chorus.worker.kind and len(captured_lane_modes) == 1, 10, 'analyze all_lanes', fatal=warnings)
                self.assertEqual(captured_lane_modes, ['all_lanes'])

                chorus.setAllLanesMatch(False)
                self.assertFalse(chorus.view['allLanesMatch'])

                # --- U4b: Region Score-Lane Binding (`LaneBinding`) ---
                chorus.selectRange(0.50, 1.50)
                self.assertEqual(chorus.view['laneBindings'], [])
                self.assertTrue(chorus.bindSelectionScoreLane(lanes[1].id, 0))
                self.assertEqual(len(chorus.project.lane_bindings_for(track_a.id)), 1)
                self.assertEqual(len(chorus.view['laneBindings']), 1)
                self.assertEqual(chorus.view['laneBindings'][0]['lane'], lanes[1].id)
                chorus.undo()
                self.assertEqual(len(chorus.view['laneBindings']), 0)

                # --- U4c: Choir Unison Spread Check (`unison_spread`) ---
                chorus.importAudio('vocal', [QUrl.fromLocalFile(str(vocal_b))])
                wait_until(lambda: not chorus.worker.kind and len(chorus.project.tracks) == 2, 10, 'import vocal b', fatal=warnings)
                self.assertIsNotNone(page.findChild(QObject, 'chorusScanUnisonBtn'))
                self.assertIsNotNone(page.findChild(QObject, 'chorusUnisonIssuesList'))

                track_b = chorus.project.tracks[1]
                curve_b = curve_a.copy()
                # Diverge track B by +95 cents from 0.52s..1.44s (0.92s)
                curve_b[52:94] = 65.95
                curve_b[102:144] = 67.95
                chorus._curves[recording_key(chorus.project, track_a)] = (curve_a, step)
                chorus._curves[recording_key(chorus.project, track_b)] = (curve_b, step)

                chorus.scanUnisonIssues()
                unison_issues = chorus.view['unisonIssues']
                self.assertGreaterEqual(len(unison_issues), 1)
                self.assertGreaterEqual(unison_issues[0]['peakCents'], 85.0)

                chorus.focusUnisonIssue(0)
                self.assertEqual(chorus.view['selected'], unison_issues[0]['trackA'])
                self.assertAlmostEqual(chorus.view['rangeFirst'], unison_issues[0]['start'], places=3)
                self.assertAlmostEqual(chorus.view['rangeLast'], unison_issues[0]['end'], places=3)

                # --- U4d: findTakes passes confirmed selection lyric context ---
                chorus.importAudio('take', [QUrl.fromLocalFile(str(take_wav))])
                wait_until(lambda: not chorus.worker.kind and len(chorus.project.tracks) == 3, 10, 'import take', fatal=warnings)
                chorus.selectTrack(track_a.id)
                chorus.selectRange(0.20, 1.20)
                chorus.setLyrics('track', '春风吹又生', 'zh', True)

                captured_take_args = []
                def _spy_audition(proj, trk, takes, args, check):
                    captured_take_args.append(dict(args))
                    return []

                with patch('vwa.chorus.chorus_precision_ops.audition_takes', side_effect=_spy_audition):
                    chorus.findTakes()
                    wait_until(lambda: not chorus.worker.kind and len(captured_take_args) == 1, 10, 'findTakes lyric spy', fatal=warnings)
                self.assertEqual(captured_take_args[0].get('lyrics'), '春风吹又生')
                self.assertEqual(captured_take_args[0].get('language'), 'zh')

                self.assertEqual(warnings, [])
            finally:
                bridge.close()
                window.hide()
                engine.deleteLater()
                QTest.qWait(100)


if __name__ == '__main__':
    unittest.main(verbosity=2)
