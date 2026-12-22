"""Regression tests for VWA 4.1.0 Issue C: taskbar attention and quiet lanes.

The tests never touch a real taskbar: ``TaskbarProgress`` is constructed with
``enabled=False`` and ``flash_attention`` / ``_is_foreground`` are patched.
Windows-only FlashWindowEx payload assertions are skipped on other platforms.

Covered policy (see ``vwa.ui.win_taskbar`` module docstring):
* finite ``FLASHW_TRAY`` only, never timer/persistent flags;
* quiet scan/detail/catalog lanes never drive progress or flashes;
* ``bind`` prefers ``taskbarOperations`` with a filtered ``activeOperations``
  fallback for old controllers;
* attention only for errors after a busy transition or user tasks busy for at
  least 3.0s, only when not foreground, with a 4.0s cooldown;
* ``VWA_TASKBAR_FLASH=0|false|off|no`` disables attention, not progress.
"""
from __future__ import annotations

import ctypes
import inspect
import os
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'src'))

import vwa.ui.win_taskbar as wt
from vwa.ui.win_taskbar import TaskbarProgress

LONG_OP = {'kind': 'delivery-export', 'done': 1, 'total': 4, 'elapsed': 5.0}
SHORT_OP = {'kind': 'delivery-export', 'done': 1, 'total': 4, 'elapsed': 1.0}
QUIET_OPS = [
    {'kind': 'scan', 'elapsed': 30},
    {'kind': 'detail', 'elapsed': 30},
    {'kind': 'catalog', 'elapsed': 30},
    {'kind': 'component-scan', 'elapsed': 30},
    {'kind': 'preparation-log', 'elapsed': 30},
    {'kind': 'preset-inspect', 'elapsed': 30},
]


class _Signal:
    """Minimal stand-in for a Qt signal with connect/disconnect/emit."""

    def __init__(self, *, fail_disconnect: bool = False):
        self.slots = []
        self._fail_disconnect = fail_disconnect

    def connect(self, slot):
        self.slots.append(slot)

    def disconnect(self, slot):
        if self._fail_disconnect:
            raise RuntimeError('cannot disconnect')
        self.slots.remove(slot)

    def emit(self):
        for slot in list(self.slots):
            slot()


class _FakeController:
    """Controller exposing the filtered taskbarOperations property."""

    def __init__(self, taskbar_operations=(), active_operations=None, issue=None):
        self.taskbarOperations = list(taskbar_operations)
        self.activeOperations = list(
            taskbar_operations if active_operations is None else active_operations
        )
        self.latestOperationIssue = {} if issue is None else issue
        self.operationActivityChanged = _Signal()

    def emit(self):
        self.operationActivityChanged.emit()


class _LegacyFakeController:
    """Old controller without taskbarOperations (must fall back to activeOperations)."""

    def __init__(self, active_operations=(), issue=None):
        self.activeOperations = list(active_operations)
        self.latestOperationIssue = {} if issue is None else issue
        self.operationActivityChanged = _Signal()

    def emit(self):
        self.operationActivityChanged.emit()


class _TaskbarTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        # Keep the host's VWA_TASKBAR_FLASH out of policy tests.
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('VWA_TASKBAR_FLASH', None)

    def make_progress(self, *, foreground=False, hwnd=4242, **kwargs):
        """Build a no-op TaskbarProgress with foreground + flash mocked out."""
        progress = TaskbarProgress(hwnd=hwnd, enabled=False, **kwargs)
        fg_patch = patch.object(progress, '_is_foreground', return_value=foreground)
        flash_patch = patch.object(progress, 'flash_attention')
        fg_mock = fg_patch.start()
        flash_mock = flash_patch.start()
        self.addCleanup(fg_patch.stop)
        self.addCleanup(flash_patch.stop)
        return progress, fg_mock, flash_mock


class TaskbarFlashPayloadTests(_TaskbarTestCase):
    def test_flash_payload_is_finite_tray_only(self):
        progress = TaskbarProgress(hwnd=4242, enabled=False)
        info = progress._build_flash_info(3)
        self.assertEqual(info.hwnd, 4242)
        self.assertEqual(info.cbSize, ctypes.sizeof(wt._FLASHWINFO))
        self.assertEqual(info.dwFlags, wt.FLASHW_TRAY)
        self.assertEqual(info.dwFlags & wt.FLASHW_TIMERNOFG, 0)
        self.assertEqual(info.dwFlags & 0x4, 0)  # FLASHW_TIMER (0x4) is never set
        self.assertEqual(info.uCount, 3)
        self.assertEqual(info.dwTimeout, 0)

    def test_u_count_is_always_at_least_one(self):
        progress = TaskbarProgress(hwnd=4242, enabled=False)
        self.assertEqual(progress._build_flash_info(0).uCount, 1)
        self.assertEqual(progress._build_flash_info(-3).uCount, 1)
        self.assertEqual(progress._build_flash_info(1).uCount, 1)
        self.assertEqual(progress._build_flash_info('4').uCount, 4)
        self.assertEqual(progress._build_flash_info().uCount, wt.ATTENTION_FLASH_COUNT)

    def test_legacy_constant_remains_defined_but_is_not_used_by_flash_helpers(self):
        self.assertEqual(wt.FLASHW_TIMERNOFG, 0x0000000C)
        for method in (
            TaskbarProgress.flash_attention,
            TaskbarProgress._build_flash_info,
            TaskbarProgress._request_attention,
            TaskbarProgress.sync_operations,
        ):
            source = inspect.getsource(method)
            self.assertNotIn('FLASHW_TIMERNOFG', source, method.__name__)
            self.assertNotIn('FLASHW_TIMER', source, method.__name__)

    @unittest.skipUnless(os.name == 'nt', 'Windows FlashWindowEx only')
    def test_flash_attention_passes_the_finite_payload_to_flash_window_ex(self):
        progress = TaskbarProgress(hwnd=4242, enabled=False)
        progress._enabled = True
        built = []
        original = progress._build_flash_info

        def capture(count=2):
            info = original(count)
            built.append(info)
            return info

        with patch.object(progress, '_build_flash_info', side_effect=capture) as builder, \
                patch.object(wt.ctypes.windll.user32, 'FlashWindowEx') as flash:
            self.assertTrue(progress.flash_attention(3))

        builder.assert_called_once_with(3)
        flash.assert_called_once()
        self.assertEqual(len(built), 1)
        info = built[0]
        self.assertEqual(info.dwFlags, wt.FLASHW_TRAY)
        self.assertEqual(info.dwFlags & wt.FLASHW_TIMERNOFG, 0)
        self.assertEqual(info.uCount, 3)
        self.assertEqual(info.dwTimeout, 0)
        self.assertEqual(info.hwnd, 4242)

    @unittest.skipUnless(os.name == 'nt', 'Windows FlashWindowEx only')
    def test_disabled_or_handleless_flash_never_calls_win32(self):
        with patch.object(wt.ctypes.windll.user32, 'FlashWindowEx') as flash:
            self.assertFalse(TaskbarProgress(hwnd=4242, enabled=False).flash_attention(2))
            self.assertFalse(TaskbarProgress(hwnd=0, enabled=False).flash_attention(2))
            closed = TaskbarProgress(hwnd=4242, enabled=False)
            closed.close()
            self.assertFalse(closed.flash_attention(2))
        flash.assert_not_called()


class TaskbarForegroundTests(_TaskbarTestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows GetForegroundWindow only')
    def test_is_foreground_compares_get_foreground_window_with_hwnd(self):
        progress = TaskbarProgress(hwnd=4242, enabled=False)
        with patch.object(wt.ctypes.windll.user32, 'GetForegroundWindow', return_value=4242):
            self.assertTrue(progress._is_foreground())
        with patch.object(wt.ctypes.windll.user32, 'GetForegroundWindow', return_value=9999):
            self.assertFalse(progress._is_foreground())
        self.assertFalse(TaskbarProgress(hwnd=0, enabled=False)._is_foreground())

    def test_foreground_window_skips_attention_but_keeps_progress(self):
        progress, fg_mock, flash = self.make_progress(foreground=True)
        with patch.object(progress, '_set_state') as state, \
                patch.object(progress, '_set_value') as value:
            progress.sync_operations([LONG_OP])
            progress.sync_operations([])
        flash.assert_not_called()
        fg_mock.assert_called()
        state.assert_any_call(wt.TBPF_NORMAL)
        state.assert_any_call(wt.TBPF_NOPROGRESS)
        value.assert_called_once_with(1, 4)
        self.assertIsNone(progress._last_flash_at)

    def test_error_while_foreground_also_skips_flash(self):
        progress, fg_mock, flash = self.make_progress(foreground=True)
        progress.sync_operations([SHORT_OP])
        progress.sync_operations([], has_recent_error=True)
        flash.assert_not_called()
        self.assertEqual(progress._last_state, ('error', 0, 0))


class TaskbarAttentionPolicyTests(_TaskbarTestCase):
    def test_long_successful_user_task_flashes_once_when_not_foreground(self):
        progress, fg_mock, flash = self.make_progress()
        with patch.object(progress, '_set_state') as state, \
                patch.object(progress, '_set_value') as value:
            progress.sync_operations([LONG_OP])
            progress.sync_operations([LONG_OP])  # identical snapshot: deduped
            self.assertEqual(value.call_count, 1)
            progress.sync_operations([])
            progress.sync_operations([])
        flash.assert_called_once_with(2)
        fg_mock.assert_called()
        state.assert_any_call(wt.TBPF_NORMAL)
        state.assert_any_call(wt.TBPF_NOPROGRESS)
        self.assertEqual(value.call_count, 1)
        self.assertFalse(progress._was_busy)
        self.assertIsNotNone(progress._last_flash_at)

    def test_short_successful_user_task_does_not_flash(self):
        progress, fg_mock, flash = self.make_progress()
        with patch.object(progress, '_set_state') as state, \
                patch.object(progress, '_set_value') as value:
            progress.sync_operations([SHORT_OP])
            progress.sync_operations([])
        flash.assert_not_called()
        state.assert_any_call(wt.TBPF_NORMAL)
        state.assert_any_call(wt.TBPF_NOPROGRESS)
        value.assert_called_once_with(1, 4)
        self.assertIsNone(progress._last_flash_at)

    def test_monotonic_busy_duration_threshold(self):
        operation = {'kind': 'delivery-export', 'done': 1, 'total': 2}
        for delta, expect_flash in ((0.0, False), (2.99, False), (3.0, True), (5.0, True)):
            with self.subTest(delta=delta):
                clock = [50.0]
                progress, fg_mock, flash = self.make_progress()
                with patch.object(wt, 'monotonic', side_effect=lambda: clock[0]):
                    progress.sync_operations([operation])
                    clock[0] = 50.0 + delta
                    progress.sync_operations([])
                self.assertEqual(flash.call_count, 1 if expect_flash else 0)

    def test_time_monotonic_patch_is_honoured_for_busy_duration(self):
        clock = [10.0]
        operation = {'kind': 'delivery-export', 'done': 1, 'total': 2}
        progress, fg_mock, flash = self.make_progress()
        with patch('time.monotonic', side_effect=lambda: clock[0]):
            progress.sync_operations([operation])
            clock[0] = 14.0
            progress.sync_operations([])
        flash.assert_called_once_with(2)

    def test_activity_elapsed_hint_counts_toward_busy_duration(self):
        cases = ((0.0, False), (2.9, False), (3.0, True), (5.0, True), ('4', True), (None, False))
        for elapsed, expect_flash in cases:
            with self.subTest(elapsed=elapsed):
                operation = {'kind': 'delivery-export', 'done': 1, 'total': 2}
                if elapsed is not None:
                    operation['elapsed'] = elapsed
                progress, fg_mock, flash = self.make_progress()
                progress.sync_operations([operation])
                progress.sync_operations([])
                self.assertEqual(flash.call_count, 1 if expect_flash else 0)

    def test_elapsed_hint_is_kept_when_busy_state_is_deduped(self):
        # Indeterminate work emits the same row; the elapsed hint still grows.
        progress, fg_mock, flash = self.make_progress()
        with patch.object(progress, '_set_state') as state:
            progress.sync_operations([{'kind': 'delivery-export', 'elapsed': 1.0}])
            progress.sync_operations([{'kind': 'delivery-export', 'elapsed': 4.0}])
            progress.sync_operations([])
        state.assert_any_call(wt.TBPF_INDETERMINATE)
        state.assert_any_call(wt.TBPF_NOPROGRESS)
        self.assertEqual(state.call_count, 2)  # deduped, not four state writes
        flash.assert_called_once_with(2)

    def test_error_after_busy_flashes_once_even_for_short_work(self):
        progress, fg_mock, flash = self.make_progress()
        with patch.object(progress, '_set_state') as state:
            progress.sync_operations([SHORT_OP])
            progress.sync_operations([], has_recent_error=True)
            progress.sync_operations([], has_recent_error=True)
        flash.assert_called_once_with(2)
        state.assert_any_call(wt.TBPF_ERROR)
        self.assertEqual(progress._last_state, ('error', 0, 0))
        self.assertFalse(progress._was_busy)

    def test_stale_error_without_busy_transition_does_not_flash(self):
        progress, fg_mock, flash = self.make_progress()
        with patch.object(progress, '_set_state') as state:
            progress.sync_operations([], has_recent_error=True)
            progress.sync_operations([], has_recent_error=True)
        state.assert_called_once_with(wt.TBPF_ERROR)
        flash.assert_not_called()
        self.assertFalse(progress._was_busy)

    def test_quiet_operation_kinds_are_ignored_by_sync_operations(self):
        progress, fg_mock, flash = self.make_progress()
        with patch.object(progress, '_set_state') as state:
            for operation in QUIET_OPS:
                progress.sync_operations([operation])
                progress.sync_operations([])
            progress.sync_operations([
                {'kind': 'export', 'background': True, 'elapsed': 60},
                {'kind': 'export', 'userFacing': False, 'elapsed': 60},
                {'kind': 'export', 'quietLane': True, 'elapsed': 60},
            ])
            progress.sync_operations([])
        state.assert_not_called()
        flash.assert_not_called()
        self.assertFalse(progress._was_busy)

    def test_quiet_filter_helper_respects_kinds_and_explicit_flags(self):
        self.assertTrue(wt._is_quiet_operation({'kind': 'SCAN'}))
        self.assertTrue(wt._is_quiet_operation({'kind': ' detail '}))
        self.assertTrue(wt._is_quiet_operation({'kind': 'catalog'}))
        self.assertTrue(wt._is_quiet_operation({'kind': 'export', 'userFacing': False}))
        self.assertTrue(wt._is_quiet_operation({'kind': 'export', 'background': True}))
        self.assertTrue(wt._is_quiet_operation({'kind': 'export', 'quietLane': True}))
        # ``quiet`` on an activity row is seconds since the last progress, not a lane.
        self.assertFalse(wt._is_quiet_operation({'kind': 'export', 'quiet': 99}))
        self.assertFalse(wt._is_quiet_operation({'kind': 'preparation'}))
        self.assertFalse(wt._is_quiet_operation('bogus'))

    def test_identical_operation_snapshots_update_com_once(self):
        progress, fg_mock, flash = self.make_progress()
        with patch.object(progress, '_set_state') as state, \
                patch.object(progress, '_set_value') as value:
            progress.sync_operations([{'done': 1, 'total': 3}])
            progress.sync_operations([{'done': 1, 'total': 3}])
            progress.sync_operations([{'done': 1, 'total': 3}, {'done': 9, 'total': 10}])
        state.assert_called_once_with(wt.TBPF_NORMAL)
        value.assert_called_once_with(1, 3)
        flash.assert_not_called()

    def test_cooldown_suppresses_repeats_until_four_seconds(self):
        clock = [100.0]
        progress, fg_mock, flash = self.make_progress()

        def cycle(now):
            clock[0] = now
            progress.sync_operations([LONG_OP])
            progress.sync_operations([])

        with patch.object(wt, 'monotonic', side_effect=lambda: clock[0]):
            cycle(100.0)
            self.assertEqual(flash.call_count, 1)
            cycle(102.0)
            self.assertEqual(flash.call_count, 1)
            cycle(103.99)
            self.assertEqual(flash.call_count, 1)
            cycle(104.0)
            self.assertEqual(flash.call_count, 2)
            cycle(105.0)
            self.assertEqual(flash.call_count, 2)
            cycle(108.1)
            self.assertEqual(flash.call_count, 3)

    def test_error_flashes_also_respect_cooldown(self):
        clock = [10.0]
        progress, fg_mock, flash = self.make_progress()
        with patch.object(wt, 'monotonic', side_effect=lambda: clock[0]):
            progress.sync_operations([SHORT_OP])
            progress.sync_operations([], has_recent_error=True)
            self.assertEqual(flash.call_count, 1)

            clock[0] = 12.0
            progress.sync_operations([SHORT_OP])
            progress.sync_operations([], has_recent_error=True)
            self.assertEqual(flash.call_count, 1)

            clock[0] = 14.1
            progress.sync_operations([SHORT_OP])
            progress.sync_operations([], has_recent_error=True)
            self.assertEqual(flash.call_count, 2)

    def test_custom_threshold_and_cooldown_are_supported(self):
        progress, fg_mock, flash = self.make_progress(
            min_busy_seconds=1.0, cooldown_seconds=0.0, flash_count=3,
        )
        progress.sync_operations([{'kind': 'delivery-export', 'elapsed': 1.0}])
        progress.sync_operations([])
        flash.assert_called_once_with(3)
        progress.sync_operations([{'kind': 'delivery-export', 'elapsed': 1.0}])
        progress.sync_operations([])
        self.assertEqual(flash.call_count, 2)

    def test_env_disable_turns_off_attention_but_keeps_progress(self):
        for value in ('0', 'false', 'off', 'no', 'FALSE', ' Off '):
            with self.subTest(value=value), patch.dict(os.environ, {'VWA_TASKBAR_FLASH': value}):
                progress, fg_mock, flash = self.make_progress()
                with patch.object(progress, '_set_state') as state, \
                        patch.object(progress, '_set_value') as value_mock:
                    progress.sync_operations([LONG_OP])
                    progress.sync_operations([], has_recent_error=True)
                    progress.sync_operations([])
                flash.assert_not_called()
                state.assert_any_call(wt.TBPF_NORMAL)
                state.assert_any_call(wt.TBPF_ERROR)
                state.assert_any_call(wt.TBPF_NOPROGRESS)
                value_mock.assert_called_once_with(1, 4)

    def test_attention_is_enabled_by_default_or_truthy_env(self):
        for value in (None, '', '1', 'true', 'on', 'yes'):
            with self.subTest(value=value), patch.dict(os.environ):
                os.environ.pop('VWA_TASKBAR_FLASH', None)
                if value is not None:
                    os.environ['VWA_TASKBAR_FLASH'] = value
                progress, fg_mock, flash = self.make_progress()
                progress.sync_operations([LONG_OP])
                progress.sync_operations([])
                flash.assert_called_once_with(2)

    def test_instance_override_can_disable_attention(self):
        progress, fg_mock, flash = self.make_progress(attention_enabled=False)
        progress.sync_operations([LONG_OP])
        progress.sync_operations([])
        flash.assert_not_called()


class TaskbarBindTests(_TaskbarTestCase):
    def test_bind_quiet_lanes_busy_to_idle_do_not_flash(self):
        controller = _FakeController(
            taskbar_operations=[],
            active_operations=[dict(row) for row in QUIET_OPS],
        )
        progress, fg_mock, flash = self.make_progress()
        progress.bind(controller)
        controller.emit()  # activeOperations say busy; taskbarOperations says idle
        self.assertFalse(progress._was_busy)
        self.assertEqual(progress._last_state, ('none', 0, 0))
        controller.activeOperations = []
        controller.emit()
        flash.assert_not_called()
        self.assertFalse(progress._was_busy)
        progress.close()

    def test_bind_prefers_taskbar_operations_over_active_operations(self):
        # User op only in the unfiltered legacy property: it must be ignored.
        controller = _FakeController(taskbar_operations=[], active_operations=[dict(LONG_OP)])
        progress, fg_mock, flash = self.make_progress()
        progress.bind(controller)
        controller.emit()
        controller.activeOperations = []
        controller.emit()
        flash.assert_not_called()
        self.assertFalse(progress._was_busy)
        progress.close()

        # The filtered property is authoritative in the other direction too.
        controller = _FakeController(taskbar_operations=[dict(LONG_OP)], active_operations=[])
        progress2, fg_mock2, flash2 = self.make_progress()
        progress2.bind(controller)
        controller.emit()
        self.assertTrue(progress2._was_busy)
        controller.taskbarOperations = []
        controller.emit()
        flash2.assert_called_once_with(2)
        progress2.close()

    def test_bind_falls_back_to_filtered_active_operations_for_old_controllers(self):
        quiet_controller = _LegacyFakeController(
            active_operations=[dict(row) for row in QUIET_OPS],
        )
        self.assertFalse(hasattr(quiet_controller, 'taskbarOperations'))
        progress, fg_mock, flash = self.make_progress()
        progress.bind(quiet_controller)
        quiet_controller.emit()
        self.assertFalse(progress._was_busy)
        quiet_controller.activeOperations = []
        quiet_controller.emit()
        flash.assert_not_called()
        progress.close()

        legacy = _LegacyFakeController(active_operations=[dict(LONG_OP)])
        progress2, fg_mock2, flash2 = self.make_progress()
        progress2.bind(legacy)
        legacy.emit()
        self.assertTrue(progress2._was_busy)
        legacy.activeOperations = []
        legacy.emit()
        flash2.assert_called_once_with(2)
        progress2.close()

    def test_bind_reads_latest_operation_issue_for_error_attention(self):
        controller = _FakeController(taskbar_operations=[dict(SHORT_OP)], issue={})
        progress, fg_mock, flash = self.make_progress()
        progress.bind(controller)
        controller.emit()
        controller.taskbarOperations = []
        controller.latestOperationIssue = {
            'id': 'fail-1', 'kind': 'delivery-export', 'state': 'failed',
        }
        controller.emit()
        flash.assert_called_once_with(2)
        progress.close()

    def test_bind_ignores_issue_without_busy_transition(self):
        controller = _FakeController(
            taskbar_operations=[],
            issue={'id': 'old-issue', 'kind': 'delivery-export'},
        )
        progress, fg_mock, flash = self.make_progress()
        progress.bind(controller)
        controller.emit()
        self.assertEqual(progress._last_state, ('error', 0, 0))
        flash.assert_not_called()
        progress.close()

    def test_bind_foreground_window_skips_flash(self):
        controller = _FakeController(taskbar_operations=[dict(LONG_OP)])
        progress, fg_mock, flash = self.make_progress(foreground=True)
        progress.bind(controller)
        controller.emit()
        controller.taskbarOperations = []
        controller.emit()
        flash.assert_not_called()
        progress.close()

    def test_bind_handles_missing_attributes_gracefully(self):
        class _SignalOnly:
            def __init__(self):
                self.operationActivityChanged = _Signal()

        controller = _SignalOnly()
        progress = TaskbarProgress(hwnd=0, enabled=False)
        progress.bind(controller)
        controller.operationActivityChanged.emit()  # no ops/issue attributes
        progress.close()

        progress2 = TaskbarProgress(hwnd=0, enabled=False)
        progress2.bind(SimpleNamespace())  # no signal at all
        progress2.close()

    def test_close_disconnects_and_is_idempotent(self):
        controller = _FakeController(taskbar_operations=[dict(LONG_OP)])
        progress, fg_mock, flash = self.make_progress()
        progress.bind(controller)
        self.assertEqual(len(controller.operationActivityChanged.slots), 1)
        progress.close()
        self.assertEqual(controller.operationActivityChanged.slots, [])
        controller.emit()
        controller.taskbarOperations = []
        controller.emit()
        flash.assert_not_called()
        progress.close()  # idempotent

    def test_close_tolerates_signal_disconnect_failure(self):
        controller = _FakeController(taskbar_operations=[])
        controller.operationActivityChanged = _Signal(fail_disconnect=True)
        progress = TaskbarProgress(hwnd=0, enabled=False)
        progress.bind(controller)
        progress.close()  # must not raise

    def test_rebind_while_disabled_or_closed_is_safe(self):
        progress = TaskbarProgress(hwnd=0, enabled=False)
        self.assertFalse(progress.rebind())
        progress.close()
        self.assertFalse(progress.rebind(4242))

    def test_disabled_taskbar_never_reaches_flash_window_ex(self):
        progress = TaskbarProgress(hwnd=0, enabled=False)
        with patch.object(progress, '_is_foreground', return_value=False):
            if os.name == 'nt':
                with patch.object(wt.ctypes.windll.user32, 'FlashWindowEx') as flash:
                    progress.sync_operations([LONG_OP])
                    progress.sync_operations([])
                flash.assert_not_called()
            else:
                progress.sync_operations([LONG_OP])
                progress.sync_operations([])
            self.assertFalse(progress._was_busy)
            progress.close()
            # Closed objects are also safe no-ops for further snapshots.
            progress.sync_operations([LONG_OP])
            progress.sync_operations([])
        if os.name == 'nt':
            with patch.object(wt.ctypes.windll.user32, 'FlashWindowEx') as flash:
                direct = TaskbarProgress(hwnd=4242, enabled=False)
                direct.sync_operations([LONG_OP])
                direct.sync_operations([])
            flash.assert_not_called()


class TaskbarStateReducerTests(unittest.TestCase):
    def test_compute_taskbar_state_is_unchanged(self):
        self.assertEqual(wt.compute_taskbar_state([]), ('none', 0, 0))
        self.assertEqual(wt.compute_taskbar_state([], has_recent_error=True), ('error', 0, 0))
        self.assertEqual(
            wt.compute_taskbar_state([{'kind': 'preparation'}]), ('indeterminate', 0, 0),
        )
        self.assertEqual(
            wt.compute_taskbar_state([{'fraction': 0.425}]), ('progress', 425, 1000),
        )
        self.assertEqual(
            wt.compute_taskbar_state([{'done': 3, 'total': 10}]), ('progress', 3, 10),
        )
        self.assertEqual(
            wt.compute_taskbar_state([{'done': 99, 'total': 10}]), ('progress', 10, 10),
        )
        self.assertEqual(
            wt.compute_taskbar_state([{'done': 2, 'total': 5}], has_recent_error=True),
            ('progress', 2, 5),
        )
        self.assertEqual(wt.ATTENTION_MIN_BUSY_SECONDS, 3.0)
        self.assertEqual(wt.ATTENTION_COOLDOWN_SECONDS, 4.0)


if __name__ == '__main__':
    unittest.main()
