"""Unit tests for the declarative QuickDelivery.edit() field dispatch table."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

_HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


@unittest.skipUnless(_HAS_PYSIDE6, 'PySide6 unavailable')
class DeliveryFieldDispatchTests(unittest.TestCase):
    def _make_panel(self):
        from vwa.ui.quick_delivery import QuickDelivery

        class _FakeDelivery:
            _mark_reference_edited = QuickDelivery._mark_reference_edited
            _reset_frame_probe = QuickDelivery._reset_frame_probe
            _reset_cover_preview = QuickDelivery._reset_cover_preview
            _reset_video_probe = QuickDelivery._reset_video_probe
            edit = QuickDelivery.edit

            def __init__(self):
                self.changes: list[dict] = []
                self._reference_edited = False
                self._frame_info = {'duration': 10.0}
                self._frame_probed = 'old.mp4'
                self.cover_preview = 'file:///cover.png'
                self.info = {'duration': 12.0}
                self._probed = 'old_video.mp4'
                self._probe_error = 'err'

            def _change(self, **values):
                self.changes.append(values)

        return _FakeDelivery()

    def test_spec_table_side_effects_exist_on_controller(self):
        from vwa.ui.quick_delivery import QuickDelivery, _DELIVERY_EDIT_SPECS

        self.assertGreaterEqual(len(_DELIVERY_EDIT_SPECS), 45)
        for key, spec in _DELIVERY_EDIT_SPECS.items():
            if spec.side_effect:
                self.assertTrue(
                    callable(getattr(QuickDelivery, spec.side_effect, None)),
                    f'{key} references missing side_effect {spec.side_effect}',
                )

    def test_string_and_reference_bv_dispatch(self):
        panel = self._make_panel()
        panel.edit('title', 123)
        panel.edit('description', 'hello')
        panel.edit('reference_bv', '  BV1xx411c7mD  ')
        self.assertTrue(panel._reference_edited)
        self.assertEqual(panel.changes, [
            {'title': '123'},
            {'description': 'hello'},
            {'reference_bv': 'BV1xx411c7mD'},
        ])

    def test_tags_and_offset_ms_coercion_and_rejection(self):
        panel = self._make_panel()
        panel.edit('tags', ' #翻唱, 调音，#翻唱；VWA、 测试  ')
        panel.edit('tags', [' #A ', '', 'B', 'A'])
        panel.edit('tags', 42)  # invalid type ignored
        panel.edit('offset_ms', '125.6')
        panel.edit('offset_ms', 9_999_999)
        panel.edit('offset_ms', -9_999_999)
        for bad in ('abc', None, float('nan'), float('inf')):
            panel.edit('offset_ms', bad)
        self.assertEqual(panel.changes, [
            {'tags': ['翻唱', '调音', 'VWA', '测试']},
            {'tags': ['A', 'B']},
            {'offset_ms': 126},
            {'offset_ms': 3600000},
            {'offset_ms': -3600000},
        ])

    def test_choice_fields_and_coupled_pv_fields(self):
        panel = self._make_panel()
        panel.edit('platform', 'bilibili')
        panel.edit('platform', 'invalid_platform')
        panel.edit('platform', ['unhashable'])
        panel.edit('delivery_task', 'handoff')
        panel.edit('delivery_task', 'invalid')
        panel.edit('handoff_alpha_fps', 60.0)
        panel.edit('handoff_alpha_fps', 15)
        panel.edit('handoff_alpha_fps', '60')
        panel.edit('pv_template', 'chorus_vertical')
        panel.edit('pv_template', 'no_such_template')
        panel.edit('pv_audio_visual', 'spectrum')
        panel.edit('pv_audio_visual', 'none')
        panel.edit('pv_audio_visual', 'bogus')
        panel.edit('pv_pianoroll_engine', 'midivisualizer')
        panel.edit('pv_jizura_restore_mode', 'resume')
        panel.edit('pv_mode', 'still')
        panel.edit('pv_aspect', '9:16')
        self.assertEqual(panel.changes, [
            {'platform': 'bilibili'},
            {'delivery_task': 'handoff'},
            {'handoff_alpha_fps': 60},
            {'pv_template': 'chorus_vertical', 'pv_aspect': '9:16', 'pv_lyric_style': 'karaoke'},
            {'pv_audio_visual': 'spectrum', 'pv_still_spectrum': True},
            {'pv_audio_visual': 'none', 'pv_still_spectrum': False},
            {'pv_pianoroll_engine': 'midivisualizer'},
            {'pv_jizura_restore_mode': 'resume'},
            {'pv_mode': 'still'},
            {'pv_aspect': '9:16'},
        ])

    def test_bool_and_mutually_exclusive_toggles(self):
        from vwa.ui.quick_delivery import _BOOL_EDIT_FIELDS

        panel = self._make_panel()
        for key in _BOOL_EDIT_FIELDS:
            panel.edit(key, 1)
            panel.edit(key, 0)
        self.assertEqual(len(panel.changes), len(_BOOL_EDIT_FIELDS) * 2)
        for i, key in enumerate(_BOOL_EDIT_FIELDS):
            self.assertEqual(panel.changes[i * 2], {key: True})
            self.assertEqual(panel.changes[i * 2 + 1], {key: False})

        panel.changes.clear()
        panel.edit('pv_clip_enabled', True)
        panel.edit('pv_clip_enabled', False)
        panel.edit('pv_sprite_enabled', True)
        panel.edit('pv_sprite_enabled', False)
        panel.edit('pv_pianoroll_enabled', True)
        panel.edit('pv_pianoroll_enabled', False)
        self.assertEqual(panel.changes, [
            {'pv_clip_enabled': True, 'pv_sprite_enabled': False, 'pv_pianoroll_enabled': False},
            {'pv_clip_enabled': False},
            {'pv_sprite_enabled': True, 'pv_clip_enabled': False},
            {'pv_sprite_enabled': False},
            {'pv_pianoroll_enabled': True, 'pv_clip_enabled': False},
            {'pv_pianoroll_enabled': False},
        ])

    def test_clear_only_paths_and_unknown_fields(self):
        from vwa.ui.quick_delivery import _CLEAR_ONLY_PATH_FIELDS

        panel = self._make_panel()
        # Non-empty values on clear-only fields must NOT trigger changes or side effects
        for key in ('last_mp4_path', 'cover_path', 'video_path', *_CLEAR_ONLY_PATH_FIELDS):
            panel.edit(key, '/some/path.ext')
        self.assertEqual(panel.changes, [])
        self.assertEqual(panel._frame_probed, 'old.mp4')
        self.assertEqual(panel.cover_preview, 'file:///cover.png')
        self.assertEqual(panel._probed, 'old_video.mp4')

        # Clearing resets probe/preview state and emits expected updates
        panel.edit('last_mp4_path', '')
        self.assertEqual(panel._frame_info, {})
        self.assertEqual(panel._frame_probed, '')
        panel.edit('cover_path', '')
        self.assertEqual(panel.cover_preview, '')
        panel.edit('video_path', '')
        self.assertEqual(panel.info, {})
        self.assertEqual(panel._probed, '')
        self.assertEqual(panel._probe_error, '')
        for key in _CLEAR_ONLY_PATH_FIELDS:
            panel.edit(key, '')

        expected = [
            {'last_mp4_path': '', 'export_provenance': None},
            {'cover_path': ''},
            {'video_path': ''},
            *[{key: ''} for key in _CLEAR_ONLY_PATH_FIELDS],
        ]
        self.assertEqual(panel.changes, expected)

        # Unknown fields are silently ignored
        panel.changes.clear()
        panel.edit('unknown_delivery_key', 'value')
        panel.edit('', 'value')
        self.assertEqual(panel.changes, [])


if __name__ == '__main__':
    unittest.main()
