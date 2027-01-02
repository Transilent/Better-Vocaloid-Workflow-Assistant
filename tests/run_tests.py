"""Unified single-source-of-truth test discovery and isolated L0/Qt6/L1 runner."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import inspect
import json
import os
from pathlib import Path
import shutil
import sys
import time

TESTS_DIR = Path(__file__).resolve().parent
APP = TESTS_DIR.parent
for _entry in (str(TESTS_DIR), str(APP), str(APP / 'src')):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from isolation import application_copy, reset_state
from runner_contract import classify_output, run_bounded_process

# Explicit classification metadata only. Every tests/test_*.py file is discovered
# automatically from disk; unregistered files default to pure-Python L0 shared.
EXCLUDED_TESTS: frozenset[str] = frozenset()
# Both helpers can be imported by L0. Qt bindings must stay lazy in the harness.
SHARED_TEST_MODULES = ('factories.py', 'qt_harness.py')

# Hybrid Qt6 tests retain pure-Python coverage in L0 and exercise Qt in full runs.
CI_L0_HYBRID_TESTS: frozenset[str] = frozenset({
    'test_amd_gpu_foundation.py',
    'test_chorus_convert_support_dispatch.py',
    'test_delivery_field_dispatch.py',
    'test_delivery_handoff.py',
    'test_delivery_wave_p1.py',
    'test_delivery_p3_split.py',
    'test_delivery_p3_sprite.py',
    'test_delivery_p3_clips.py',
    'test_delivery_p3_pianoroll.py',
    'test_delivery_optional_components.py',
    'test_feedback_channel.py',
    'test_feedback_v2_client.py',
    'test_perf_p0p1_startup_and_nav.py',
    'test_qml_zero_warning_gate.py',
    'test_tuning_modularization.py',
    'test_ui_dispatch_and_facades.py',
    'test_ui_navigation_and_controls.py',
    'test_ui_tuning_phrases_preparation_sources.py',
    'test_ux_contradictions_p0_p2.py',
})

# Qt 6 tests enter through tests/qt6_bootstrap.py against the verified Qt runtime.
QT6_TESTS: frozenset[str] = frozenset({
    *CI_L0_HYBRID_TESTS,
    'test_chorus_user_journeys.py',
    'test_core_timeline_canvas.py',
    'test_delivery_history_presentation.py',
    'test_delivery_preflight_presentation.py',
    'test_prepared_style_integration.py',
    'test_process_recovery.py',
    'test_qml_loader_and_dialog_matrix.py',
    'test_setup_import_component_presentation.py',
    'test_startup_storage_perf_regressions.py',
    'test_tuning_harmony_dialog.py',
    'test_tuning_lyric_panel.py',
    'test_tuning_modularization.py',
    'test_tuning_tone_review.py',
    'test_ui_experience_regressions.py',
    'test_ui_gpu_and_workers.py',
    'test_ui_modal_and_atom_guards.py',
    'test_ui_piano_roll_and_review.py',
    'test_ui_prep_and_results.py',
    'test_ui_shell_and_lifecycle.py',
    'test_ui_slider_numeric_input.py',
    'test_ui_user_journeys.py',
    'test_workflow_handoff_wiring.py',
})

CI_QT6_TESTS = frozenset({
    'test_amd_gpu_foundation.py',
    'test_chorus_convert_support_dispatch.py',
    'test_core_timeline_canvas.py',
    'test_delivery_field_dispatch.py',
    'test_delivery_handoff.py',
    'test_delivery_optional_components.py',
    'test_delivery_p3_clips.py',
    'test_delivery_p3_pianoroll.py',
    'test_delivery_p3_split.py',
    'test_delivery_p3_sprite.py',
    'test_delivery_preflight_presentation.py',
    'test_delivery_wave_p1.py',
    'test_feedback_channel.py',
    'test_feedback_v2_client.py',
    'test_perf_p0p1_startup_and_nav.py',
    'test_prepared_style_integration.py',
    'test_process_recovery.py',
    'test_qml_loader_and_dialog_matrix.py',
    'test_qml_zero_warning_gate.py',
    'test_setup_import_component_presentation.py',
    'test_startup_storage_perf_regressions.py',
    'test_tuning_harmony_dialog.py',
    'test_tuning_lyric_panel.py',
    'test_tuning_modularization.py',
    'test_tuning_tone_review.py',
    'test_ui_dispatch_and_facades.py',
    'test_ui_gpu_and_workers.py',
    'test_ui_modal_and_atom_guards.py',
    'test_ui_navigation_and_controls.py',
    'test_ui_piano_roll_and_review.py',
    'test_ui_shell_and_lifecycle.py',
    'test_ui_slider_numeric_input.py',
    'test_ui_tuning_phrases_preparation_sources.py',
    'test_ui_user_journeys.py',
    'test_ux_contradictions_p0_p2.py',
    'test_workflow_handoff_wiring.py',
})

# L1 integration tests that depend on external multi-GB runtime packages/binaries
# omitted from the L0 --light sandbox. In --light / --ci-l0 mode these are reported
# as SKIP (L1 requires: ...) instead of crashing with false reds.
L1_RUNTIME_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    # External ffmpeg binary
    'test_local_music.py': ('ffmpeg',),
    'test_core.py': ('ffmpeg',),
    'test_mixdown_graph.py': ('ffmpeg',),
    'test_video_mixdown.py': ('ffmpeg',),
    'test_reproducible_fixes.py': ('ffmpeg',),
    'test_launchers.py': ('portable_python', 'qt6'),
    # vocal2midi2 / Qwen3-ASR / ONNX inference runtime
    'test_manual_bpm.py': ('vocal2midi2',),
    'test_task_contract.py': ('vocal2midi2',),
    'test_cache_integrity.py': ('vocal2midi2',),
    'test_dependency_profiles.py': ('vocal2midi2',),
    'test_v2_backend.py': ('vocal2midi2',),
    'test_english_lyric_accuracy.py': ('vocal2midi2',),
    'test_preparation_english.py': ('vocal2midi2',),
    'test_transcription_quality.py': ('vocal2midi2',),
    'test_chinese_lyrics.py': ('vocal2midi2',),
    'test_slicing_bounds.py': ('vocal2midi2',),
    'test_pitch_accuracy.py': ('vocal2midi2',),
    'test_vocal_expression.py': ('vocal2midi2',),
    'test_project_exports.py': ('vocal2midi2', 'export_runtime'),
    'test_japanese_midi.py': ('vocal2midi2',),
    # LibreSVIP / wanakana / pypinyin export runtime
    'test_format_matrix_and_pitch.py': ('export_runtime',),
    'test_tuning_audit_fixes.py': ('export_runtime',),
    'test_preparation_vsqx_pitch.py': ('export_runtime',),
    'test_vocal_timbre.py': ('export_runtime',),
    'test_vpr_tuning.py': ('export_runtime',),
    'test_vsqx_tuning.py': ('export_runtime',),
    'test_ustx_tuning.py': ('export_runtime',),
    'test_project_convert_e2e.py': ('export_runtime',),
    # yt-dlp Bilibili downloader
    'test_bilibili_login.py': ('yt_dlp',),
    'test_bilibili_network.py': ('yt_dlp',),
    'test_output_directory.py': ('yt_dlp', 'ffmpeg'),
    # backports.zstd codec for ACEP/UFData
    'test_ace_tuning.py': ('backports_zstd',),
    # Native chorus pitch DLL + requests HTTP pool
    'test_backend_runtime_integration.py': ('requests', 'chorus_native_dll'),
}
L1_OPTIONAL_TESTS: frozenset[str] = frozenset(L1_RUNTIME_REQUIREMENTS)


def discover_tests(tests_dir: Path = TESTS_DIR) -> tuple[str, ...]:
    """Discover test modules only. Shared factories and the Qt harness run via their consumers."""
    return tuple(
        sorted(
            p.name
            for p in Path(tests_dir).glob('test_*.py')
            if p.is_file() and p.name not in EXCLUDED_TESTS
        )
    )


def classify_tests(tests_dir: Path = TESTS_DIR) -> dict[str, tuple[str, ...]]:
    """Return validated discovery and tier classification buckets."""
    all_tests = discover_tests(tests_dir)
    all_set = set(all_tests)
    stale_qt6 = sorted(QT6_TESTS - all_set)
    stale_l1 = sorted(L1_OPTIONAL_TESTS - all_set)
    overlap = sorted(QT6_TESTS & L1_OPTIONAL_TESTS)
    if stale_qt6 or stale_l1 or overlap:
        parts = []
        if stale_qt6:
            parts.append('stale QT6_TESTS: ' + ', '.join(stale_qt6))
        if stale_l1:
            parts.append('stale L1_OPTIONAL_TESTS: ' + ', '.join(stale_l1))
        if overlap:
            parts.append('overlapping QT6/L1: ' + ', '.join(overlap))
        raise ValueError('Invalid test classification metadata: ' + '; '.join(parts))

    qt6 = tuple(n for n in all_tests if n in QT6_TESTS)
    l1_optional = tuple(n for n in all_tests if n in L1_OPTIONAL_TESTS)
    l0_shared = tuple(n for n in all_tests if n not in QT6_TESTS and n not in L1_OPTIONAL_TESTS)
    return {
        'all': all_tests,
        'l0_shared': l0_shared,
        'qt6': qt6,
        'l1_optional': l1_optional,
    }


def _detect_fixture_resources(*, ci_l0: bool = False) -> tuple[set[str], Path | None, str | None]:
    fixture_ffmpeg = os.environ.get('VWA_TEST_FFMPEG')
    ffmpeg_path: Path | None = None
    if fixture_ffmpeg:
        ffmpeg_path = Path(fixture_ffmpeg).resolve(strict=True)
        if not ffmpeg_path.is_file():
            raise ValueError('VWA_TEST_FFMPEG must name the installed FFmpeg executable')
    fixture_export = os.environ.get('VWA_EXPORT_RUNTIME')
    resources: set[str] = set()
    if ffmpeg_path:
        resources.add('ffmpeg')
    if fixture_export and (Path(fixture_export) / 'libresvip').is_dir():
        resources.add('export_runtime')
    if fixture_export and (Path(fixture_export) / 'backports' / 'zstd').is_dir():
        resources.add('backports_zstd')
    fixture_vendor = os.environ.get('VWA_TEST_VENDOR')
    if fixture_vendor and (Path(fixture_vendor) / 'yt_dlp' / '__init__.py').is_file():
        resources.add('yt_dlp')
    fixture_inference = os.environ.get('VWA_TEST_V2M_ROOT')
    if fixture_inference and (Path(fixture_inference) / 'inference' / 'API' / 'game_api.py').is_file():
        resources.add('vocal2midi2')
    if Path(sys.executable).with_name('pythonw.exe').is_file():
        resources.add('portable_python')
    if not ci_l0:
        qt6_root = Path(os.environ.get('VWA_TEST_QT6_ROOT') or str(APP / 'runtime/qt6'))
        if (qt6_root / 'PySide6').is_dir():
            resources.add('qt6')
    return resources, ffmpeg_path, fixture_inference


def _build_env() -> dict[str, str]:
    runtime = Path(sys.executable).parent
    env = dict(
        os.environ,
        PYTHONUTF8='1',
        PYTHONDONTWRITEBYTECODE='1',
        PYTHONNOUSERSITE='1',
        QT_QPA_PLATFORM='offscreen',
        VWA_TESTING='1',
        BVWA_TESTING='1',
        NUMBA_CACHE_DIR=str(APP / 'work/test-numba-cache'),
    )
    env['PATH'] = os.pathsep.join([str(runtime), str(runtime / 'DLLs'), str(Path(os.environ['WINDIR']) / 'System32')])
    for key in ('QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'QML2_IMPORT_PATH', 'QML_IMPORT_PATH'):
        env.pop(key, None)
    env.setdefault('QT_QPA_FONTDIR', str(Path(os.environ['WINDIR']) / 'Fonts'))
    env.setdefault('VWA_TEST_QT6_ROOT', str(APP / 'runtime/qt6'))
    return env


def _run_one(
    sandbox: Path,
    name: str,
    *,
    env: dict[str, str],
    folder: Path,
    light_mode: bool,
    ci_l0: bool,
    fixture_ffmpeg: Path | None,
    fixture_inference: str | None,
):
    from vwa.app.common import native_path

    started = time.monotonic()
    output, code = b'', 1
    try:
        reset_state(sandbox)
        if fixture_ffmpeg or fixture_inference:
            config = sandbox / 'config.json'
            settings = json.loads(config.read_text(encoding='utf-8-sig'))
            if fixture_ffmpeg:
                settings['ffmpeg'] = str(fixture_ffmpeg)
                settings['python'] = sys.executable
            if fixture_inference and 'vocal2midi2' in L1_RUNTIME_REQUIREMENTS.get(name, ()):
                settings['vocal2midi'] = str(Path(fixture_inference).resolve())
            config.write_text(json.dumps(settings, ensure_ascii=False), encoding='utf-8')
        test_env = dict(
            env,
            TEMP=str(sandbox / 'work/temp'),
            TMP=str(sandbox / 'work/temp'),
            NUMBA_CACHE_DIR=native_path(sandbox / 'cache/numba'),
            BVWA_TEST_CI_L0='1' if ci_l0 else env.get('BVWA_TEST_CI_L0', '0'),
            QV4_GC_TIMELIMIT=env.get('QV4_GC_TIMELIMIT', '0'),
        )
        test_file = str(sandbox / 'tests' / name)
        bootstrap = (
            'import os, runpy, sys; from pathlib import Path; '
            'test = Path(sys.argv.pop(1)); root = test.parents[1]; '
            'sys.path[:0] = [str(root / "src"), str(root), str(test.parent)]; '
            'sys.path.extend(os.environ[k] for k in ("VWA_TEST_VENDOR", "VWA_EXPORT_RUNTIME") if os.environ.get(k)); '
            'runpy.run_path(str(test), run_name="__main__")'
        )
        command = [sys.executable, '-B', '-u', '-c', bootstrap, test_file]
        use_qt6 = name in QT6_TESTS and not (ci_l0 and name in CI_L0_HYBRID_TESTS)
        if use_qt6:
            command = [sys.executable, '-B', '-u', str(sandbox / 'tests/qt6_bootstrap.py'), test_file]
        result = run_bounded_process(command, cwd=sandbox, env=test_env, timeout=180)
        output = result.stdout + result.stderr
        code = 1 if result.timed_out or result.returncode is None else result.returncode
        if result.timed_out:
            output += b'\nTest subprocess timed out; owned process tree reclaimed.\n'
        else:
            for artifact in (sandbox / 'work/test-results').iterdir():
                if artifact.is_file():
                    shutil.copy2(artifact, folder / (name.removesuffix('.py') + '-' + artifact.name))
    except Exception:
        import traceback
        output += traceback.format_exc().encode('utf-8')
    (folder / (name + '.log')).write_bytes(output)
    classification = classify_output(code, output)
    entry = {
        'exit_code': code,
        'seconds': round(time.monotonic() - started, 2),
        'isolated': True,
        'light': light_mode,
        **classification,
    }
    label = {
        'skipped': 'SKIP',
        'passed': 'PASS',
        'passed_with_skips': 'PASS WITH SKIP',
        'failed': 'FAIL',
    }[classification['status']]
    return name, entry, label, code, output


def _sandbox_kwargs(light_mode: bool) -> dict[str, bool]:
    sig = inspect.signature(application_copy)
    return {'include_runtime': not light_mode} if 'include_runtime' in sig.parameters else {}


def _skip_entry(reason: str, light_mode: bool) -> dict:
    return {
        'exit_code': 0,
        'seconds': 0.0,
        'isolated': True,
        'light': light_mode,
        'status': 'skipped',
        'outcome': 'passed',
        'skip_count': 1,
        'skip_source': 'light_env_filter',
        'skip_reasons_complete': True,
        'skips': [{'line': None, 'reason': reason, 'message': reason, 'source': 'light_env_filter'}],
        'skip_messages': [reason],
        'pass_markers': [],
        'unittest': {'ran': None, 'summary': None, 'skipped': None},
    }


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        embedded = (
            os.environ.get('BVWA_TEST_RUNNER_EMBEDDED') == '1'
            or (len(sys.argv) > 1 and sys.argv[1] in ('test', 'quick-check'))
        )
        argv = [] if embedded else sys.argv[1:]
    parser = argparse.ArgumentParser(prog='run_tests.py', description=__doc__)
    parser.add_argument('--light', action='store_true', help='L0 light sandbox without multi-GB runtime payloads')
    ci = parser.add_mutually_exclusive_group()
    ci.add_argument('--ci-qt6', action='store_true', help='Run the CI offscreen suite in light sandboxes')
    ci.add_argument('--ci-l0', action='store_true', help='Run all pure-Python L0 tests (skip Qt6-only and L1)')
    parser.add_argument('--jobs', type=int, default=None, help='Parallel worker sandboxes')
    parser.add_argument('--tests', default='', help='Comma-separated test filenames to run')
    parser.add_argument('--list', action='store_true', help='Print discovered test classification as JSON and exit')
    args = parser.parse_args(argv)

    buckets = classify_tests(TESTS_DIR)
    if args.list:
        summary = {
            'total': len(buckets['all']),
            'l0_shared_count': len(buckets['l0_shared']),
            'qt6_count': len(buckets['qt6']),
            'l1_optional_count': len(buckets['l1_optional']),
            'excluded_count': len(EXCLUDED_TESTS),
            **buckets,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    from tools.verify_source_layout import verify as verify_source_layout
    verify_source_layout(APP)

    env = _build_env()
    folder = APP / 'work/test-results'
    folder.mkdir(parents=True, exist_ok=True)

    env_sel = set(os.environ.get('BVWA_TEST_SELECTION', '').split(',')) - {''}
    cli_sel = set(args.tests.split(',')) - {''}
    selected = CI_QT6_TESTS if args.ci_qt6 else cli_sel or env_sel
    if args.ci_qt6 and not selected <= QT6_TESTS:
        raise ValueError('CI offscreen tests must use qt6_bootstrap')
    names = buckets['all']
    if selected - set(names):
        raise ValueError('Unknown selected tests: ' + ', '.join(sorted(selected - set(names))))

    target_names = [name for name in names if not selected or name in selected]
    ci_l0 = not args.ci_qt6 and bool(args.ci_l0 or os.environ.get('BVWA_TEST_CI_L0', '0') == '1')
    light_mode = bool(args.ci_qt6 or args.light or ci_l0 or os.environ.get('BVWA_TEST_LIGHT', '0') == '1')
    fixture_resources, fixture_ffmpeg, fixture_inference = _detect_fixture_resources(ci_l0=ci_l0)
    jobs = max(1, int(args.jobs if args.jobs is not None else (os.environ.get('BVWA_TEST_JOBS', '1') or '1')))
    sandbox_root = Path(os.environ.get('BVWA_TEST_SANDBOX_ROOT', str(APP / 'work/test-sandboxes')))

    reports: dict[str, dict] = {}
    if light_mode:
        runnable_names = []
        for name in target_names:
            if ci_l0 and name in QT6_TESTS and name not in CI_L0_HYBRID_TESTS:
                reason = 'Qt6 test deferred from --ci-l0 (no PySide6 in minimal CI)'
                reports[name] = _skip_entry(reason, light_mode)
                print(f'{name}: SKIP ({reason})', flush=True)
                continue
            reqs = L1_RUNTIME_REQUIREMENTS.get(name, ())
            missing_reqs = tuple(req for req in reqs if req not in fixture_resources)
            if missing_reqs:
                reason = f"L1 requires: {', '.join(missing_reqs)} (run without --light for full runtime)"
                reports[name] = _skip_entry(reason, light_mode)
                print(f'{name}: SKIP ({reason})', flush=True)
            else:
                runnable_names.append(name)
        target_names = runnable_names

    mode_tag = ('CI Qt6' if args.ci_qt6 else 'CI L0' if ci_l0 else 'L0 light') + f', jobs={jobs}' if light_mode else f'full runtime, jobs={jobs}'
    run_kwargs = dict(
        env=env,
        folder=folder,
        light_mode=light_mode,
        ci_l0=ci_l0,
        fixture_ffmpeg=fixture_ffmpeg,
        fixture_inference=fixture_inference,
    )
    if not target_names:
        print(f'All selected tests deferred to L1 full runtime ({mode_tag}).', flush=True)
    elif jobs <= 1 or len(target_names) <= 1:
        print(f'Preparing isolated application ({mode_tag}); installed user state will not be changed.', flush=True)
        with application_copy(APP, sandbox_root, **_sandbox_kwargs(light_mode)) as sandbox:
            for name in target_names:
                name, entry, label, code, output = _run_one(sandbox, name, **run_kwargs)
                reports[name] = entry
                print(f'{name}: {label} ({entry["seconds"]}s)', flush=True)
                if code:
                    print(output.decode('utf-8', errors='replace')[-4000:], flush=True)
    else:
        print(f'Preparing isolated application ({mode_tag}); installed user state will not be changed.', flush=True)
        worker_count = min(jobs, len(target_names))
        work_buckets = [target_names[i::worker_count] for i in range(worker_count)]

        def run_bucket(bucket):
            rows = []
            with application_copy(APP, sandbox_root, **_sandbox_kwargs(light_mode)) as sandbox:
                for name in bucket:
                    rows.append(_run_one(sandbox, name, **run_kwargs))
            return rows

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [pool.submit(run_bucket, bucket) for bucket in work_buckets if bucket]
            for fut in as_completed(futures):
                for name, entry, label, code, output in fut.result():
                    reports[name] = entry
                    print(f'{name}: {label} ({entry["seconds"]}s)', flush=True)
                    if code:
                        print(output.decode('utf-8', errors='replace')[-4000:], flush=True)

    (folder / ('regression-subset.json' if selected else 'regression.json')).write_text(
        json.dumps(reports, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    return 0 if all(value['exit_code'] == 0 for value in reports.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
