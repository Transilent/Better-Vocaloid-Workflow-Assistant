"""Python bridge to the .NET 8 Velopack launcher/updater CLI (VWA.exe)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
from typing import Any, Callable, Iterable

from vwa import APP_ROOT, DATA_ROOT, LAYOUT, resolve_layout_roots
from vwa.app.process_control import assign_process_job, terminate_tree
from vwa.app.vwa_io import atomic_json, installation_version_data, semver_key as _version_key
from vwa.app.vwa_paths import effective_data_root, environment_value

VELOPACK_PENDING_REL = Path("cache") / "updates" / "velopack-pending.json"
RELEASES_BASE = "https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases"


def _infer_channel(version: str | None, declared: str | None = None) -> str:
    if isinstance(declared, str) and declared.strip().lower() in ("stable", "beta", "prerelease"):
        return "beta" if declared.strip().lower() in ("beta", "prerelease") else "stable"
    if isinstance(version, str) and "-" in version:
        return "beta"
    return "stable"


def _current_channel(root: Path | str | None = None) -> str:
    try:
        data = installation_version_data(APP_ROOT if root is None else Path(root))
        return _infer_channel(data.get("version"), data.get("channel"))
    except (OSError, ValueError, TypeError):
        return "stable"


def launcher_executable(root: Path | str | None = None) -> Path:
    override = (environment_value("VWA_VELOPACK_LAUNCHER") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    base = Path(APP_ROOT if root is None else root).resolve()
    return base / "VWA.exe"


def is_velopack_install(root: Path | str | None = None) -> bool:
    """Return True when running inside a Velopack installed/portable layout."""
    override = (environment_value("VWA_VELOPACK_LAUNCHER") or "").strip()
    if override and Path(override).expanduser().is_file():
        return True
    layout = LAYOUT if root is None else resolve_layout_roots(root)
    if layout.mode not in ("velopack_portable", "velopack_installed"):
        return False
    return launcher_executable(layout.app_root).is_file()


def _normalize_channel(value: str | None, root: Path | str | None = None) -> str:
    text = str(value or "").strip().lower()
    if text in ("beta", "prerelease"):
        return "beta"
    if text == "stable":
        return "stable"
    return _current_channel(root)


def _normalize_source(value: str | None) -> str:
    text = str(value or "auto").strip().lower()
    if text in ("direct", "github", "github-release"):
        return "direct"
    if text in ("modelscope", "cn"):
        return "modelscope"
    return "auto"


def _build_args(
    command: str,
    *,
    channel: str | None = None,
    source: str | None = None,
    feed_bases: Iterable[str] = (),
    extra: Iterable[str] = (),
    root: Path | str | None = None,
) -> list[str]:
    exe = launcher_executable(root)
    if not exe.is_file():
        raise FileNotFoundError(f"未找到 Velopack 启动器：{exe}")
    argv = [str(exe), command]
    if channel:
        argv.extend(["--channel", _normalize_channel(channel)])
    if source:
        argv.extend(["--source", _normalize_source(source)])
    for base in feed_bases:
        cleaned = str(base or "").strip()
        if cleaned:
            argv.extend(["--feed-base", cleaned])
    argv.extend(str(item) for item in extra)
    return argv


def _creationflags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _parse_last_json(stdout: str) -> dict[str, Any]:
    for line in reversed((stdout or "").splitlines()):
        text = line.strip()
        if text.startswith("{") and text.endswith("}"):
            data = json.loads(text)
            if isinstance(data, dict):
                return data
    raise RuntimeError(f"Velopack 更新器未返回有效 JSON：{stdout[:300]}")


def query_info(root: Path | str | None = None, *, timeout: int = 15) -> dict[str, Any]:
    argv = _build_args("--vwa-update-info", root=root)
    proc = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_creationflags(),
    )
    data = _parse_last_json(proc.stdout)
    if proc.returncode != 0 or not data.get("ok"):
        raise RuntimeError(data.get("message") or proc.stderr.strip() or "无法读取 Velopack 安装状态。")
    return data


def check_update(
    source: str = "auto",
    *,
    channel: str | None = None,
    feed_bases: Iterable[str] = (),
    root: Path | str | None = None,
    check: Callable[[], bool] | None = None,
    timeout: int = 40,
) -> dict[str, Any]:
    """Check Velopack feed via VWA.exe and map to VWA's standard release dict."""
    req_channel = _normalize_channel(channel, root=root)
    argv = _build_args(
        "--vwa-update-check",
        channel=req_channel,
        source=source,
        feed_bases=feed_bases,
        root=root,
    )
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_creationflags(),
    )
    assign_process_job(proc)
    try:
        while proc.poll() is None:
            if check is not None and check():
                terminate_tree(proc)
                raise InterruptedError("已取消检查更新。")
            try:
                stdout, stderr = proc.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                timeout_rem = timeout - 0.2
                timeout = timeout_rem
                if timeout <= 0:
                    terminate_tree(proc)
                    raise TimeoutError("检查更新超时，请检查网络连接或切换下载来源。")
        else:
            stdout, stderr = proc.communicate(timeout=2)
    finally:
        if proc.poll() is None:
            terminate_tree(proc)

    data = _parse_last_json(stdout)
    if proc.returncode != 0 or not data.get("ok"):
        raise OSError(data.get("message") or stderr.strip() or "检查更新失败。")

    available = bool(data.get("available"))
    target_ver = str(data.get("targetVersion") or data.get("currentVersion") or "").strip().removeprefix("v")
    current_ver = str(data.get("currentVersion") or "").strip().removeprefix("v")
    installed_ch = _current_channel(root)
    awaiting_graduation = False
    if not available and req_channel == "stable" and installed_ch == "beta":
        awaiting_graduation = True
    elif target_ver and current_ver and req_channel == "stable" and installed_ch == "beta":
        try:
            awaiting_graduation = _version_key(target_ver) < _version_key(current_ver)
        except ValueError:
            awaiting_graduation = False

    update_payload = None
    if available:
        update_payload = {
            "kind": "velopack",
            "version": target_ver,
            "channel": req_channel,
            "is_delta": bool(data.get("isDelta")),
            "delta_count": int(data.get("deltaCount") or 0),
            "download_bytes": int(data.get("downloadBytes") or 0),
            "bytes": int(data.get("downloadBytes") or 0),
            "full_bytes": int(data.get("fullBytes") or 0),
            "source_base": str(data.get("sourceBase") or ""),
            "feed_bases": [str(b) for b in feed_bases if b],
        }

    return {
        "version": target_ver,
        "available": available,
        "notes": str(data.get("notes") or ""),
        "url": f"{RELEASES_BASE}/tag/v{target_ver}" if target_ver else f"{RELEASES_BASE}/latest",
        "channel": _infer_channel(target_ver, req_channel),
        "requested_channel": req_channel,
        "installed_channel": installed_ch,
        "awaiting_stable_graduation": awaiting_graduation,
        "update": update_payload,
        "full_package_required": False,
        "full_package_notice": "",
        "velopack": True,
        "source_base": str(data.get("sourceBase") or ""),
        "route_trace": list(data.get("routeTrace") or ()),
    }


def download_update(
    release: dict[str, Any],
    source: str = "auto",
    progress: Callable[[int, int, str], None] | None = None,
    *,
    check: Callable[[], bool] | None = None,
    root: Path | str | None = None,
    data_root: Path | str | None = None,
    feed_bases: Iterable[str] = (),
) -> Path:
    """Download & SHA-256 verify update via VWA.exe, streaming progress lines."""
    upd = release.get("update") if isinstance(release.get("update"), dict) else {}
    channel = _normalize_channel(release.get("requested_channel") or upd.get("channel"), root=root)
    bases = list(feed_bases) or list(upd.get("feed_bases") or ())
    is_delta = bool(upd.get("is_delta"))
    label = "增量更新" if is_delta else "程序更新"

    argv = _build_args(
        "--vwa-update-download",
        channel=channel,
        source=source,
        feed_bases=bases,
        root=root,
    )
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=_creationflags(),
    )
    assign_process_job(proc)
    ready_payload: dict[str, Any] | None = None
    last_error: str = ""
    out_queue: queue.Queue[str | None] = queue.Queue()
    stderr_chunks: list[str] = []

    def _drain_stdout() -> None:
        try:
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    out_queue.put(raw_line)
        finally:
            out_queue.put(None)

    def _drain_stderr() -> None:
        if proc.stderr is not None:
            try:
                chunk = proc.stderr.read()
                if chunk:
                    stderr_chunks.append(chunk)
            except (OSError, ValueError):
                pass

    t_out = threading.Thread(target=_drain_stdout, name="vwa-velopack-stdout", daemon=True)
    t_err = threading.Thread(target=_drain_stderr, name="vwa-velopack-stderr", daemon=True)
    t_out.start()
    t_err.start()
    try:
        while True:
            if check is not None and check():
                terminate_tree(proc)
                raise InterruptedError("已取消下载更新。")
            try:
                raw_line = out_queue.get(timeout=0.05)
            except queue.Empty:
                continue
            if raw_line is None:
                break
            text = raw_line.strip()
            if not text.startswith("{"):
                continue
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            event = msg.get("event")
            if event == "progress" and progress is not None:
                done = int(msg.get("done") or 0)
                total = int(msg.get("total") or 0)
                pct = int(msg.get("percent") or 0)
                progress(done, total, f"正在下载{label} ({pct}%)…")
            elif event in ("ready", "current"):
                ready_payload = msg
                if progress is not None:
                    total = int(msg.get("downloadedBytes") or upd.get("download_bytes") or 0)
                    progress(total, total, "下载完成并已通过 SHA-256 校验。")
            elif msg.get("ok") is False:
                last_error = str(msg.get("message") or msg.get("error") or "下载更新失败。")
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        rc = proc.wait(timeout=15)
        stderr = "".join(stderr_chunks)
    finally:
        if proc.poll() is None:
            terminate_tree(proc)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None and hasattr(stream, "close"):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    if rc != 0 or ready_payload is None:
        raise OSError(last_error or stderr.strip() or "Velopack 更新下载失败。")

    resolved_data = (
        Path(data_root).resolve() if data_root is not None
        else resolve_layout_roots(root).data_root if root is not None
        else effective_data_root(APP_ROOT)
    )
    marker = resolved_data / VELOPACK_PENDING_REL
    atomic_json(
        marker,
        {
            "schema": 1,
            "kind": "velopack",
            "version": str(ready_payload.get("version") or release.get("version") or ""),
            "channel": channel,
            "source": _normalize_source(source),
            "feed_bases": bases,
            "is_delta": bool(ready_payload.get("isDelta", is_delta)),
            "downloaded_bytes": int(ready_payload.get("downloadedBytes") or 0),
            "source_base": str(ready_payload.get("sourceBase") or ""),
            "notes": str(release.get("notes") or ""),
        },
    )
    return marker


def _semver_key(value: str) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]] | None:
    text = str(value or "").strip().removeprefix("v")
    main, _, pre = text.partition("-")
    parts = main.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    base = (int(parts[0]), int(parts[1]), int(parts[2]))
    if not pre:
        return (*base, 1, ())
    tokens: list[tuple[int, int | str]] = []
    for seg in pre.split("."):
        tokens.append((0, int(seg)) if seg.isdigit() else (1, seg.casefold()))
    return (*base, 0, tuple(tokens))


def pending_velopack_update(
    root: Path | str | None = None,
    *,
    installed_version: str | None = None,
) -> dict[str, Any] | None:
    resolved_data = effective_data_root(APP_ROOT) if root is None else Path(root).resolve()
    marker = resolved_data / VELOPACK_PENDING_REL
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("kind") != "velopack" or not data.get("version"):
        return None
    if installed_version:
        cand_key = _semver_key(str(data["version"]))
        inst_key = _semver_key(str(installed_version))
        if cand_key is not None and inst_key is not None and cand_key <= inst_key:
            clear_pending_velopack_update(resolved_data)
            return None
    return {**data, "plan": str(marker)}


def clear_pending_velopack_update(root: Path | str | None = None) -> None:
    data_root = effective_data_root(APP_ROOT) if root is None else Path(root).resolve()
    try:
        (data_root / VELOPACK_PENDING_REL).unlink(missing_ok=True)
    except OSError:
        pass


def apply_update(
    plan_path: Path | str | None = None,
    *,
    channel: str | None = None,
    source: str | None = None,
    feed_bases: Iterable[str] = (),
    restart: bool = True,
    root: Path | str | None = None,
    data_root: Path | str | None = None,
) -> dict[str, Any]:
    """Hand off staged Velopack update to Update.exe (WaitExitThenApplyUpdates)."""
    saved: dict[str, Any] = {}
    if plan_path and Path(plan_path).is_file():
        try:
            saved = json.loads(Path(plan_path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            saved = {}
    eff_channel = _normalize_channel(channel or saved.get("channel"), root=root)
    eff_source = _normalize_source(source or saved.get("source") or "auto")
    eff_bases = list(feed_bases) or list(saved.get("feed_bases") or ())
    extra = ["--no-restart"] if not restart else []

    argv = _build_args(
        "--vwa-update-apply",
        channel=eff_channel,
        source=eff_source,
        feed_bases=eff_bases,
        extra=extra,
        root=root,
    )
    proc = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=_creationflags(),
    )
    data = _parse_last_json(proc.stdout)
    if proc.returncode != 0 or not data.get("ok"):
        raise OSError(data.get("message") or proc.stderr.strip() or "启动 Velopack 更新安装失败。")
    clear_target = (
        Path(data_root).resolve() if data_root is not None
        else resolve_layout_roots(root).data_root if root is not None
        else None
    )
    clear_pending_velopack_update(clear_target)
    return data
