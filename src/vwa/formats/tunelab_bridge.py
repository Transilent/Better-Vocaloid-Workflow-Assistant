"""Discovery, CLI handoff, and launch helpers for an externally installed TuneLab."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

_LOG = logging.getLogger(__name__)
_GUI_NAME = 'TuneLab.exe' if os.name == 'nt' else 'TuneLab'
_CLI_NAME = 'TuneLab.Cli.exe' if os.name == 'nt' else 'tunelab'


def _candidate_dirs(configured_path: str = '') -> list[Path]:
    dirs: list[Path] = []
    for raw in (configured_path, os.environ.get('TUNELAB_EXE', ''), os.environ.get('TUNELAB_DIR', '')):
        text = str(raw or '').strip().strip('"')
        if not text:
            continue
        p = Path(text)
        dirs.append(p.parent if p.suffix else p)
    if os.name == 'nt':
        local_app = os.environ.get('LOCALAPPDATA', '')
        prog_files = os.environ.get('ProgramFiles', '')
        prog_x86 = os.environ.get('ProgramFiles(x86)', '')
        for base in (local_app, prog_files, prog_x86):
            if base:
                dirs.append(Path(base) / 'Programs' / 'TuneLab')
                dirs.append(Path(base) / 'TuneLab')
    which_cli = shutil.which(_CLI_NAME) or shutil.which('TuneLab.Cli')
    if which_cli:
        dirs.append(Path(which_cli).resolve().parent)
    seen: set[str] = set()
    unique: list[Path] = []
    for d in dirs:
        key = str(d).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def discover(configured_path: str = '') -> dict[str, Any]:
    """Locate TuneLab GUI and TuneLab.Cli executables without launching anything."""
    gui: Path | None = None
    cli: Path | None = None
    if configured_path:
        explicit = Path(str(configured_path).strip().strip('"'))
        if explicit.is_file():
            if explicit.name.casefold() == _CLI_NAME.casefold():
                cli = explicit
            else:
                gui = explicit
    for folder in _candidate_dirs(configured_path):
        if not folder.is_dir():
            continue
        if gui is None and (folder / _GUI_NAME).is_file():
            gui = folder / _GUI_NAME
        if cli is None and (folder / _CLI_NAME).is_file():
            cli = folder / _CLI_NAME
        if gui is not None and cli is not None:
            break
    return {
        'available': bool(gui or cli),
        'gui': str(gui) if gui else '',
        'cli': str(cli) if cli else '',
    }


def _parse_json_output(stdout: str) -> dict[str, Any]:
    text = (stdout or '').strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {'data': parsed}
    except ValueError:
        return {'raw': text}


def _no_window_flags() -> int:
    return int(getattr(subprocess, 'CREATE_NO_WINDOW', 0)) if os.name == 'nt' else 0


def open_project(project_path: str | Path, *, configured_path: str = '', timeout: float = 15.0) -> dict[str, Any]:
    """Open a .tlpx/.tlp project in TuneLab (attach via CLI if running, else launch GUI).

    Never passes ``--yes`` to force-replace unsaved user changes in a running TuneLab window.
    """
    target = Path(project_path).resolve()
    if not target.is_file():
        raise FileNotFoundError(f'找不到 TuneLab 工程文件：{target}')
    info = discover(configured_path)
    if not info['available']:
        raise FileNotFoundError(
            '未检测到本机 TuneLab 安装（默认路径：%LOCALAPPDATA%\\Programs\\TuneLab\\TuneLab.exe）。'
            '工程文件已保存，可安装后手动打开。'
        )
    cli = info['cli']
    gui = info['gui']
    if cli:
        try:
            proc = subprocess.run(
                [cli, 'project', 'open', '--path', str(target), '--json'],
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=timeout,
                creationflags=_no_window_flags(),
            )
            payload = _parse_json_output(proc.stdout)
            if proc.returncode == 0:
                return {'ok': True, 'mode': 'cli_attached', 'path': str(target), 'payload': payload}
            err_code = str(payload.get('error') or payload.get('code') or '').lower()
            err_text = str(payload.get('message') or proc.stderr or proc.stdout or '').strip()
            if 'unsaved' in err_code or 'unsaved_changes' in err_text.lower():
                return {
                    'ok': False,
                    'mode': 'unsaved_changes',
                    'path': str(target),
                    'message': 'TuneLab 当前工程有未保存修改，请先保存后再点击发送（待打开文件已保留）。',
                    'payload': payload,
                }
            # Exit code 3 means TuneLab GUI is not running / bridge unreachable -> fall through to GUI launch.
            if proc.returncode != 3 and not gui:
                raise RuntimeError(err_text or f'TuneLab CLI 返回错误码 {proc.returncode}')
            if proc.returncode != 3:
                _LOG.debug('TuneLab CLI open returned %s (%s); falling back to GUI launch', proc.returncode, err_text)
        except (OSError, subprocess.SubprocessError) as exc:
            _LOG.debug('TuneLab CLI attach failed, falling back to GUI launch: %s', exc)
            if not gui:
                raise RuntimeError(f'无法调用 TuneLab CLI：{exc}') from exc

    if not gui:
        raise FileNotFoundError('已检测到 TuneLab.Cli，但未找到 TuneLab.exe 主程序。')
    subprocess.Popen([gui, str(target)], close_fds=True)
    return {'ok': True, 'mode': 'gui_launch', 'path': str(target)}


def ensure_tlpx_project(source_path: str | Path, destination_path: str | Path | None = None) -> Path:
    """Return source_path if already .tlpx/.tlp, otherwise convert to .tlpx v1 via LibreSVIP."""
    src = Path(source_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f'找不到可转换的源工程：{src}')
    if src.suffix.lower() in ('.tlpx', '.tlp'):
        return src
    from vwa.formats.conversion_registry import EXTENSION_TO_FORMAT
    from vwa.formats.project_convert_worker import (
        _build_input_options,
        _get_converter,
        _load_ccs,
        _load_svip3,
        _load_with_converter,
    )
    from vwa.formats.project_io import library

    fmt = EXTENSION_TO_FORMAT.get(src.suffix.lower(), '')
    if not fmt:
        raise ValueError(f'暂不支持将 {src.suffix or src.name} 转换为 TuneLab (.tlpx)。')
    dst = Path(destination_path).resolve() if destination_path else src.with_name(f'{src.stem}.tlpx')
    dst.parent.mkdir(parents=True, exist_ok=True)
    converters, _, _, _ = library()
    if fmt == 'svip3':
        project = _load_svip3(src)[0]
    elif fmt == 'ccs':
        project = _load_ccs(src, _build_input_options('ccs', src))[0]
    else:
        project = _load_with_converter(_get_converter(fmt)(), src, fmt)
    converters['tlpx']().dump(dst, project, {'version_compatibility': 1})
    return dst


def headless_project_status(
    project_path: str | Path,
    *,
    configured_path: str = '',
    data_dir: str | Path | None = None,
    timeout: float = 45.0,
) -> dict[str, Any]:
    """Run ``TuneLab.Cli --headless --project <file> project status --json`` and return parsed status."""
    info = discover(configured_path)
    cli = info['cli']
    if not cli:
        raise FileNotFoundError('未检测到 TuneLab.Cli。')
    target = Path(project_path).resolve()
    if not target.is_file():
        raise FileNotFoundError(f'找不到工程文件：{target}')
    env = dict(os.environ)
    if data_dir is not None:
        env['TUNELAB_DATA_DIR'] = str(Path(data_dir).resolve())
    proc = subprocess.run(
        [cli, '--headless', '--project', str(target), 'project', 'status', '--json'],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        env=env,
        timeout=timeout,
        creationflags=_no_window_flags(),
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or f'TuneLab CLI exited with {proc.returncode}').strip())
    return _parse_json_output(proc.stdout)


def probe_cli_capabilities(configured_path: str = '', *, sandbox_dir: str | Path | None = None,
                           sample_project: str | Path | None = None, timeout: float = 20.0) -> dict[str, Any]:
    """Measure a clean installation. Never attach to an editor or use an existing profile."""
    info = discover(configured_path)
    commands = {}
    report = {'discovery': info, 'commands': commands, 'audio_bytes': 0, 'non_silent': False}
    if not info['cli']:
        return report
    cli = str(Path(info['cli']).resolve())
    if sandbox_dir is not None:
        Path(sandbox_dir).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=sandbox_dir, prefix='vwa-tunelab-', ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp).resolve()
        env = dict(os.environ, TUNELAB_DATA_DIR=str(folder / 'data'))

        def run(key, *args):
            try:
                result = subprocess.run(
                    [cli, '--headless', *args], cwd=folder, env=env, stdin=subprocess.DEVNULL,
                    capture_output=True, timeout=timeout, text=True, encoding='utf-8', errors='replace',
                    creationflags=_no_window_flags(),
                )
                commands[key] = {'returncode': result.returncode, 'stdout': result.stdout[:8192],
                                 'stderr': result.stderr[:2048]}
            except (OSError, subprocess.TimeoutExpired) as error:
                commands[key] = {'returncode': None, 'stdout': '', 'stderr': str(error)[:2048]}

        run('help', '--help')
        report['mcp_listed'] = 'tunelab mcp' in commands['help']['stdout']
        run('app_info', 'app', 'info', '--json')
        run('export_help', 'project', 'export', '--help')
        run('audio_help', 'project', 'export-audio', '--help')
        for group in ('script', 'preset', 'source'):
            run(group + '_list', group, 'list', '--json')
        project = []
        if sample_project is not None:
            sample = folder / 'sample.tlpx'
            shutil.copyfile(sample_project, sample)
            project = ['--project', str(sample)]
        run('status', *project, 'project', 'status', '--json')
        audio = folder / 'render.wav'
        run('audio', *project, 'project', 'export-audio', '--path', str(audio), '--timeoutSeconds',
            str(max(10, min(3600, int(timeout)))), '--yes' if project else '--dry-run', '--json')
        if audio.is_file():
            import soundfile as sf

            report['audio_bytes'] = audio.stat().st_size
            try:
                peak = max((float(abs(block).max()) for block in sf.blocks(audio, blocksize=65536)), default=0.)
                report.update(peak=peak, non_silent=peak > 0)
            except (OSError, RuntimeError, ValueError) as error:
                report['audio_error'] = str(error)
    return report
