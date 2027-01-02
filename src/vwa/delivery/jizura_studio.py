"""Offline JIZURA (MIT) kinetic-typography PV studio: component installer, local bridge server, and app launcher."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
from types import MappingProxyType
from typing import Any, Callable, Literal
from urllib.parse import parse_qs, unquote, urlsplit
import webbrowser
import zipfile

from vwa.app import component_health
from vwa.app.vwa_io import replace_file
from vwa.app.common import COMPONENTS_ROOT, ROOT, SidecarBusy, atomic_json, exclusive_sidecar, file_hash, load_config
from vwa.app.optional_components import (
    cancelled as check_cancelled,
    download as download_optional_file,
    remove_owned_tree,
    replace_verified_tree,
)
from vwa.preparation.download_sources import normalize_component_source, pinned_component_item

COMPONENT = COMPONENTS_ROOT / 'dependencies' / 'optional' / 'jizura'

JIZURA_SPEC = {
    'id': 'jizura_pv',
    'version': '0.14.0',
    'name': 'jizura-pv-0.14.0.zip',
    'bytes': 3326084,
    'sha256': 'dca14f434439929f5690118054571dd0e0479c1cf8ea2366a355a5b6181f47fb',
    'url': 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/cc803b04207598933851e135d77378077c28f431/components/jizura-pv/dca14f434439929f5690118054571dd0e0479c1cf8ea2366a355a5b6181f47fb/jizura-pv-0.14.0.zip',
    'mirrors': [
        {
            'id': 'modelscope',
            'url': 'https://www.modelscope.cn/datasets/Transilent/vwa-release-mirror/resolve/cc803b04207598933851e135d77378077c28f431/components/jizura-pv/dca14f434439929f5690118054571dd0e0479c1cf8ea2366a355a5b6181f47fb/jizura-pv-0.14.0.zip',
            'priority': 1,
            'region': 'cn',
        }
    ],
}
_REQUIRED_FILES = ('zh-hans.html', 'en.html', 'ja.html', 'LICENSE')
_GOOGLE_FONTS_LINK_RE = re.compile(
    r'<link[^>]+href=["\']https://fonts\.g(?:oogleapis|static)\.com[^"\']*["\'][^>]*>',
    re.IGNORECASE,
)

_OFFLINE_FONT_CSS = """<style id="vwa-offline-fonts">
/* Offline CJK/Latin font fallback for mainland China & zero-network startup */
@font-face { font-family: 'Noto Sans JP'; src: local('Microsoft YaHei'), local('Source Han Sans SC'), local('Yu Gothic'), local('Meiryo'); font-weight: 100 900; }
@font-face { font-family: 'Noto Serif JP'; src: local('SimSun'), local('Source Han Serif SC'), local('Yu Mincho'), local('KaiTi'); font-weight: 100 900; }
@font-face { font-family: 'Zen Kaku Gothic New'; src: local('Microsoft YaHei Bold'), local('Microsoft YaHei'), local('Yu Gothic'); font-weight: 100 900; }
@font-face { font-family: 'Zen Old Mincho'; src: local('SimSun'), local('FangSong'), local('Yu Mincho'); font-weight: 100 900; }
@font-face { font-family: 'Dela Gothic One'; src: local('Microsoft YaHei UI Bold'), local('SimHei'), local('Microsoft YaHei'); font-weight: 100 900; }
@font-face { font-family: 'Kaisei Tokumin'; src: local('KaiTi'), local('LXGW WenKai'), local('SimSun'); font-weight: 100 900; }
@font-face { font-family: 'M PLUS Rounded 1c'; src: local('YouYuan'), local('Microsoft YaHei'); font-weight: 100 900; }
@font-face { font-family: 'Mochiy Pop One'; src: local('YouYuan'), local('Microsoft YaHei'); font-weight: 100 900; }
@font-face { font-family: 'DotGothic16'; src: local('SimSun'), local('Consolas'); font-weight: 100 900; }
@font-face { font-family: 'Yuji Syuku'; src: local('KaiTi'), local('STKaiti'), local('FangSong'); font-weight: 100 900; }
@font-face { font-family: 'IBM Plex Sans JP'; src: local('Microsoft YaHei'), local('Segoe UI'); font-weight: 100 900; }
@font-face { font-family: 'IBM Plex Mono'; src: local('Cascadia Mono'), local('Consolas'), monospace; font-weight: 100 900; }
#vwa-studio-bar {
  position: fixed; top: 0; left: 0; right: 0; height: 38px; z-index: 999999;
  display: flex; align-items: center; gap: 10px; padding: 0 14px;
  background: rgba(18, 20, 28, 0.94); color: #eef1f8;
  border-bottom: 1px solid rgba(255, 255, 255, 0.12);
  font-family: 'Microsoft YaHei', 'Segoe UI', sans-serif; font-size: 12.5px;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.35);
}
#vwa-studio-bar .vwa-badge {
  background: #6c63ff; color: #fff; font-weight: 600; padding: 2px 8px;
  border-radius: 6px; font-size: 11px; letter-spacing: 0.3px;
}
#vwa-studio-bar .vwa-title { font-weight: 600; max-width: 240px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#vwa-studio-bar .vwa-status { flex: 1; color: #b7c0d4; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#vwa-studio-bar .vwa-status.ok { color: #6ee7b7; }
#vwa-studio-bar .vwa-status.err { color: #fca5a5; }
#vwa-studio-bar button {
  background: rgba(255,255,255,0.10); color: #fff; border: 1px solid rgba(255,255,255,0.16);
  border-radius: 6px; padding: 4px 10px; font-size: 12px; cursor: pointer;
}
#vwa-studio-bar button:hover { background: rgba(108, 99, 255, 0.45); }
body { padding-top: 38px !important; box-sizing: border-box; }
</style>"""


def _build_bridge_script(token: str) -> str:
    return f"""<script id="vwa-bridge">
(function() {{
  const TOKEN = {json.dumps(token)};
  const q = (extra) => '?token=' + encodeURIComponent(TOKEN) + (extra || '');
  try {{ localStorage.setItem('jizura.tourDone', '1'); }} catch (e) {{}}

  // Force Blob export path so exported MP4 / .jizura.json stream seamlessly back into VWA Delivery
  try {{ Object.defineProperty(window, 'showSaveFilePicker', {{ value: undefined, configurable: true }}); }} catch (e) {{}}

  const blobRegistry = new Map();
  const origCreateObj = URL.createObjectURL.bind(URL);
  URL.createObjectURL = function(obj) {{
    const u = origCreateObj(obj);
    if (obj instanceof Blob) blobRegistry.set(u, obj);
    return u;
  }};

  function setStatus(msg, kind) {{
    const el = document.getElementById('vwa-status');
    if (!el) return;
    el.textContent = msg;
    el.className = 'vwa-status' + (kind ? (' ' + kind) : '');
  }}

  function saveLocal(filename, blob) {{
    const link = document.createElement('a');
    link.href = origCreateObj(blob);
    link.download = filename;
    origClick.call(link);
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  }}

  async function postToVwa(kind, filename, blob) {{
    setStatus('正在将 ' + filename + ' 回传至 VWA 交付页…', '');
    try {{
      const resp = await fetch('/api/save' + q('&kind=' + encodeURIComponent(kind) + '&name=' + encodeURIComponent(filename)), {{
        method: 'POST',
        headers: {{ 'Content-Type': blob.type || 'application/octet-stream' }},
        body: blob
      }});
      const data = await resp.json();
      if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
      if (kind === 'mp4') {{
        setStatus('已回流至 VWA 交付页：' + (data.filename || filename) + '（可直接回 VWA 截封面与打包）', 'ok');
      }} else {{
        setStatus('工程已保存到当前歌曲目录：' + (data.filename || filename), 'ok');
      }}
    }} catch (err) {{
      saveLocal(filename, blob);
      setStatus('回传 VWA 失败（已保留本地下载）：' + String(err), 'err');
    }}
  }}

  const origClick = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function() {{
    try {{
      const dl = (this.download || '').trim();
      const href = this.href || '';
      const blob = blobRegistry.get(href);
      if (blob && dl) {{
        const low = dl.toLowerCase();
        if (low.endsWith('.mp4')) {{
          blobRegistry.delete(href);
          postToVwa('mp4', dl, blob);
          return;
        }}
        if (low.endsWith('.zip')) {{
          blobRegistry.delete(href);
          postToVwa('png_zip', dl, blob);
          return;
        }}
        if (low.endsWith('.json')) {{
          blobRegistry.delete(href);
          blob.text().then(JSON.parse).then(data => {{
            if (!data || typeof data !== 'object' || Array.isArray(data)) {{
              throw new Error('Invalid JIZURA JSON');
            }}
            const ae = (Array.isArray(data.cuts) && (data.version === 2 || (data.width > 0 && data.height > 0) || /[_-]ae[.]json$/i.test(low)))
              || (/[_-]ae[.]json$/i.test(low) && ('cuts' in data || 'fontTable' in data || 'layers' in data));
            return postToVwa(ae ? 'ae_json' : 'project', dl, blob);
          }}).catch(() => {{
            saveLocal(dl, blob);
            setStatus('无效的 JIZURA JSON，已保留本地下载。', 'err');
          }});
          return;
        }}
      }}
    }} catch (e) {{}}
    return origClick.apply(this, arguments);
  }};

  function injectFileInput(selector, blob, filename, mime) {{
    const inp = document.querySelector(selector);
    if (!inp) return false;
    const dt = new DataTransfer();
    dt.items.add(new File([blob], filename, {{ type: mime || blob.type || 'application/octet-stream' }}));
    inp.files = dt.files;
    inp.dispatchEvent(new Event('change', {{ bubbles: true }}));
    return true;
  }}

  function mountBar(manifest) {{
    if (document.getElementById('vwa-studio-bar')) return;
    const bar = document.createElement('div');
    bar.id = 'vwa-studio-bar';
    bar.innerHTML =
      '<span class="vwa-badge">VWA × JIZURA</span>' +
      '<span class="vwa-title" id="vwa-song-title"></span>' +
      '<span class="vwa-status" id="vwa-status">正在载入当前歌曲音频与精准歌词轴…</span>' +
      '<button type="button" id="vwa-btn-reroll">随机换风格 (R)</button>' +
      '<button type="button" id="vwa-btn-saveproj">保存工程到 VWA</button>';
    document.body.prepend(bar);
    document.getElementById('vwa-song-title').textContent = manifest.title || 'VWA 歌曲';
    document.getElementById('vwa-btn-reroll').onclick = () => {{
      const b = document.getElementById('btnOmakaseTop') || document.getElementById('btnOmakase');
      if (b) b.click();
    }};
    document.getElementById('vwa-btn-saveproj').onclick = () => {{
      const b = document.getElementById('btnSave');
      if (b) b.click();
    }};
  }}

  async function bootstrap() {{
    try {{
      const resp = await fetch('/api/manifest' + q());
      if (!resp.ok) return;
      const manifest = await resp.json();
      mountBar(manifest);
      await new Promise(r => setTimeout(r, 320));

      const loaded = [];
      if (manifest.has_project) {{
        const pr = await fetch('/api/project' + q());
        if (pr.ok) {{
          injectFileInput('#fileProject', await pr.blob(), 'pv.jizura.json', 'application/json');
          loaded.push('已恢复上次工程');
          await new Promise(r => setTimeout(r, 250));
        }}
      }} else if (manifest.has_lyrics) {{
        const lr = await fetch('/api/lyrics' + q());
        if (lr.ok) {{
          injectFileInput('#fileLrc', await lr.blob(), 'lyrics.lrc', 'text/plain;charset=utf-8');
          loaded.push('精准歌词轴 (' + (manifest.cue_count || 0) + ' 句)');
          await new Promise(r => setTimeout(r, 250));
        }}
      }}

      if (manifest.has_audio) {{
        const ar = await fetch('/api/audio' + q());
        if (ar.ok) {{
          const name = manifest.audio_name || 'mixdown.wav';
          injectFileInput('#audioFile', await ar.blob(), name, ar.headers.get('Content-Type') || 'audio/wav');
          loaded.push('混音音频');
        }}
      }}

      if (manifest.has_cover && manifest.use_cover) {{
        const cr = await fetch('/api/cover' + q());
        if (cr.ok) {{
          const cname = manifest.cover_name || 'cover.png';
          injectFileInput('input.ref-file', await cr.blob(), cname, cr.headers.get('Content-Type') || 'image/png');
          loaded.push('曲绘背景');
        }}
      }}

      if (manifest.has_project && manifest.inputs_changed) {{
        setStatus('已恢复上次工程（检测到混音或歌词已更新；如需重新载入最新歌词，请在 VWA 选「用最新歌词新建」）', '');
      }} else if (loaded.length) {{
        setStatus('已自动载入：' + loaded.join(' + ') + ' · 按 R 随机抽风格，导出 MP4 将自动回流 VWA 交付页', 'ok');
      }} else {{
        setStatus('按 R 键随机抽风格，导出 MP4 将自动回流至 VWA 交付页', '');
      }}
    }} catch (err) {{
      setStatus('自动载入部分素材失败，可手动拖入音频或 LRC：' + String(err), 'err');
    }}
  }}

  if (document.readyState === 'loading') {{
    document.addEventListener('DOMContentLoaded', () => setTimeout(bootstrap, 150));
  }} else {{
    setTimeout(bootstrap, 150);
  }}
}})();
</script>"""


def jizura_catalog_matches(root=None):
    catalog = json.loads(((Path(root) if root else ROOT) / 'components/catalog.json').read_bytes())
    spec = JIZURA_SPEC
    return (catalog['components'][spec['id']]['mirror_policy'] == 'dual_source_required'
            and spec['name'] == f"jizura-pv-{spec['version']}.zip"
            and spec['url'].endswith('/' + spec['name'])
            and spec['url'] == spec['mirrors'][0]['url']
            and any(all(row[key] == spec[key] for key in ('bytes', 'sha256', 'mirrors'))
                    for row in catalog['component_mirrors']))


def jizura_component_root(root: Path | str | None = None) -> Path:
    """Return the managed component directory (owning ``current/``, ``downloads/``, ``staging/``)."""
    if root is not None:
        base = Path(root).resolve()
        return base / 'dependencies' / 'optional' / 'jizura'
    return COMPONENT.resolve()


def jizura_install_dir(root: Path | str | None = None) -> Path:
    return jizura_component_root(root) / 'current'


def _candidate_install_dirs(root: Path | str | None = None) -> tuple[Path, ...]:
    if root is not None:
        base = Path(root).resolve()
        cands = (
            base / 'dependencies' / 'optional' / 'jizura' / 'current',
            base / 'current',
            base,
        )
        return tuple(dict.fromkeys(cands))
    primary = COMPONENT.resolve() / 'current'
    legacy = Path(ROOT).resolve() / 'dependencies' / 'optional' / 'jizura' / 'current'
    return (primary,) if primary == legacy else (primary, legacy)


def _dir_ready(target: Path) -> bool:
    return target.is_dir() and all((target / name).is_file() for name in _REQUIRED_FILES)


def _resolve_ready_dir(root: Path | str | None = None) -> Path | None:
    for cand in _candidate_install_dirs(root):
        if _dir_ready(cand):
            return cand
    return None


def jizura_status(root: Path | str | None = None) -> dict[str, Any]:
    resolved = _resolve_ready_dir(root)
    target = resolved if resolved is not None else jizura_install_dir(root)
    missing = [name for name in _REQUIRED_FILES if not (target / name).is_file()]
    ready = not missing
    version = ''
    if (target / 'VERSION').is_file():
        try:
            version = (target / 'VERSION').read_text(encoding='utf-8').strip()
        except OSError:
            pass
    size_bytes = sum(p.stat().st_size for p in target.glob('*') if p.is_file()) if target.is_dir() else 0
    return {
        'id': JIZURA_SPEC['id'],
        'ready': ready,
        'version': version or (JIZURA_SPEC['version'] if ready else ''),
        'expected_version': JIZURA_SPEC['version'],
        'install_dir': str(target),
        'download_bytes': JIZURA_SPEC['bytes'],
        'installed_bytes': size_bytes,
        'missing': missing,
    }


def _safe_extract_zip(archive: Path, dest: Path) -> dict[str, str]:
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    hashes: dict[str, str] = {}
    with zipfile.ZipFile(archive, 'r') as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel = Path(info.filename)
            if rel.is_absolute() or '..' in rel.parts:
                raise ValueError(f'压缩包路径不安全：{info.filename}')
            out = (dest_resolved / rel).resolve()
            if not out.is_relative_to(dest_resolved):
                raise ValueError(f'压缩包路径越界：{info.filename}')
            out.parent.mkdir(parents=True, exist_ok=True)
            data = zf.read(info)
            out.write_bytes(data)
            hashes[rel.as_posix()] = hashlib.sha256(data).hexdigest()
    return hashes


@contextmanager
def _component_lock(root: Path | str | None = None):
    owned = Path(COMPONENT if root is None else root)
    lock_path = component_health.component_lock_path(owned)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with exclusive_sidecar(lock_path):
            yield owned
    except SidecarBusy:
        raise RuntimeError('动态文字 PV 工作台（JIZURA）正在安装、校验或卸载，请稍后重试。') from None


def full_verify(root: Path | str | None = None, progress=None, check=None) -> dict[str, Any]:
    """Verify required JIZURA offline files and recorded SHA-256 digests."""
    callback = progress if callable(progress) else (lambda _d, _t, _m: None)
    target = _resolve_ready_dir(root)
    if target is None:
        return {
            'component': JIZURA_SPEC['id'],
            'level': 'full',
            'verified': False,
            'state': 'corrupt',
            'errors': [{'path': JIZURA_SPEC['name'], 'message': '缺少 JIZURA 动态文字 PV 工作台文件。'}],
            'corrupted': [],
        }
    manifest_files: dict[str, str] = {}
    meta_path = target / 'component.json'
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8-sig'))
            if isinstance(meta, dict) and isinstance(meta.get('files'), dict):
                manifest_files = {str(k): str(v) for k, v in meta['files'].items() if k and v}
        except (OSError, ValueError):
            manifest_files = {}

    check_list = list(manifest_files.items()) if manifest_files else [(name, '') for name in _REQUIRED_FILES]
    total = max(1, len(check_list))
    corrupted: list[dict[str, str]] = []
    checked = 0
    for rel, expected_sha in check_list:
        if check and check():
            return {'component': JIZURA_SPEC['id'], 'level': 'full', 'verified': False, 'state': 'cancelled'}
        path = target / rel
        callback(checked, total, f'正在校验 {rel}')
        if not path.is_file():
            corrupted.append({'path': rel, 'message': '文件缺失。'})
        elif expected_sha and file_hash(path, check=check) != expected_sha.lower():
            corrupted.append({'path': rel, 'message': 'SHA-256 校验不匹配。'})
        checked += 1
    callback(total, total, '动态文字 PV 工作台校验完成')
    ok = not corrupted
    return {
        'component': JIZURA_SPEC['id'],
        'level': 'full',
        'verified': ok,
        'state': 'verified' if ok else 'corrupt',
        'checked_files': checked,
        'errors': [],
        'corrupted': corrupted,
    }


def install(
    progress=print,
    check=None,
    root: Path | str | None = None,
    *,
    force: bool = False,
    source: str = 'auto',
) -> dict[str, Any]:
    """Component-manager install contract (progress(done, total, message), owned component root)."""
    owned = Path(COMPONENT if root is None else root).resolve()
    route_source = normalize_component_source(source)
    callback = progress if callable(progress) else (lambda _d, _t, _m: None)
    with _component_lock(owned):
        dest = owned / 'current'
        if not force and _dir_ready(dest):
            callback(JIZURA_SPEC['bytes'], JIZURA_SPEC['bytes'], '动态文字 PV 工作台已就绪')
            return {
                'id': JIZURA_SPEC['id'],
                'ready': True,
                'version': JIZURA_SPEC['version'],
                'expected_version': JIZURA_SPEC['version'],
                'install_dir': str(dest),
                'download_bytes': JIZURA_SPEC['bytes'],
                'installed_bytes': sum(p.stat().st_size for p in dest.glob('*') if p.is_file()),
                'missing': [],
            }
        total = JIZURA_SPEC['bytes']
        owned.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(owned).free < total * 4 + 32 * 1024**2:
            raise OSError('磁盘空间不足，安装动态文字 PV 工作台至少需要 50 MB 可用空间。')
        stage = owned / 'staging'
        backup = owned / 'previous'
        downloads_dir = owned / 'downloads'
        remove_owned_tree(stage, owned)
        stage.mkdir(parents=True, exist_ok=True)
        try:
            check_cancelled(check)
            dl_path = download_optional_file(
                pinned_component_item(JIZURA_SPEC),
                downloads_dir,
                callback,
                check,
                source=route_source,
            )
            check_cancelled(check)
            callback(total, total, '正在校验动态文字 PV 工作台压缩包…')
            if file_hash(dl_path, check=check) != JIZURA_SPEC['sha256'].lower():
                dl_path.unlink(missing_ok=True)
                raise ValueError('JIZURA 引擎文件校验失败，请切换下载源重试。')
            callback(total, total, '正在安装动态文字 PV 工作台…')
            extracted_hashes = _safe_extract_zip(dl_path, stage)
            if not _dir_ready(stage):
                raise ValueError('JIZURA 引擎压缩包缺少必需的离线页面文件。')
            atomic_json(stage / 'component.json', {
                'id': JIZURA_SPEC['id'],
                'version': JIZURA_SPEC['version'],
                'bytes': JIZURA_SPEC['bytes'],
                'sha256': JIZURA_SPEC['sha256'],
                'files': extracted_hashes,
            })
            replace_verified_tree(stage, dest, backup, owned, _dir_ready)
            dl_path.unlink(missing_ok=True)
            remove_owned_tree(downloads_dir, owned)
            callback(total, total, '动态文字 PV 工作台安装完成')
        finally:
            remove_owned_tree(stage, owned)
    return {
        'id': JIZURA_SPEC['id'],
        'ready': _dir_ready(dest),
        'version': JIZURA_SPEC['version'],
        'expected_version': JIZURA_SPEC['version'],
        'install_dir': str(dest),
        'download_bytes': JIZURA_SPEC['bytes'],
        'installed_bytes': sum(p.stat().st_size for p in dest.glob('*') if p.is_file()) if dest.is_dir() else 0,
        'missing': [name for name in _REQUIRED_FILES if not (dest / name).is_file()],
    }


def install_jizura(
    *,
    root: Path | str | None = None,
    source: str | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    cancel: Callable[[], bool] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Download and SHA-256 verify the ~3.2 MB offline JIZURA v0.14.0 pack via VWA download sources."""
    cfg = load_config(resolve_paths=False)
    route_source = normalize_component_source(source or cfg.get('download_source', 'auto'))
    owned = jizura_component_root(root)

    def _cb(done: int, total: int, message: str = '') -> None:
        if cancel and cancel():
            raise InterruptedError('已取消下载动态文字 PV 引擎。')
        if progress:
            phase = 'install' if message.startswith('正在安装') else ('verify' if message.startswith('正在校验') else 'download')
            progress({
                'phase': phase,
                'message': message or '正在下载 JIZURA 动态文字 PV 引擎（约 3.2 MB）…',
                'done': done,
                'total': total or JIZURA_SPEC['bytes'],
                'unit': 'bytes',
            })

    install(progress=_cb, check=cancel, root=owned, force=force, source=route_source)
    return jizura_status(root)


def render_offline_html(html_path: Path, token: str, *, song_id: str | None = None) -> bytes:
    """Strip external Google Fonts links/URLs and inject offline CJK font fallbacks + VWA bridge script."""
    html = html_path.read_text(encoding='utf-8')
    html = _GOOGLE_FONTS_LINK_RE.sub('', html)
    # Key browser localStorage deterministically by song identity so autosaves survive restarts.
    key_basis = str(song_id).strip() if song_id else token
    storage_key = 'jizura.project.v1.' + hashlib.sha256(key_basis.encode('utf-8')).hexdigest()[:16]
    html = html.replace('jizura.project.v1', storage_key)
    # Neutralize dynamic Google Fonts stylesheet fetches inside inline JS so zero external requests fire offline
    html = html.replace('https://fonts.googleapis.com/css2', 'data:text/css,')
    html = html.replace('https://fonts.googleapis.com', '')
    html = html.replace('https://fonts.gstatic.com', '')
    if '</head>' in html:
        html = html.replace('</head>', _OFFLINE_FONT_CSS + '\n</head>', 1)
    else:
        html = _OFFLINE_FONT_CSS + html
    bridge = _build_bridge_script(token)
    if '</body>' in html:
        html = html.replace('</body>', bridge + '\n</body>', 1)
    else:
        html = html + bridge
    return html.encode('utf-8')


def _safe_filename(name: str, default_stem: str, suffix: str) -> str:
    stem = Path(name or '').stem.strip()
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', '_', stem).strip(' ._')
    if not stem:
        stem = default_stem
    return f'{stem[:80]}{suffix}'


def classify_jizura_json(payload: dict, filename: str) -> Literal['project', 'ae_json', 'unknown']:
    """Heuristically classify JIZURA exports (AE cuts vs project) without rejecting unknown versions."""
    if not isinstance(payload, dict):
        return 'unknown'
    low = (filename or '').lower()
    is_ae_name = low.endswith(('_ae.json', '-ae.json'))
    has_dims = all(type(payload.get(k)) is int and payload[k] > 0 for k in ('width', 'height'))
    if isinstance(payload.get('cuts'), list) and (payload.get('version') == 2 or has_dims or is_ae_name):
        return 'ae_json'
    if is_ae_name and ({'cuts', 'fontTable', 'layers', 'composition'} & payload.keys()):
        return 'ae_json'
    return 'project'


def _project_inputs(session):
    return {key: session[key] for key in ('mix_sha256', 'lyrics_sha256', 'lrc_sha256', 'choreography_sha256')}


class JizuraBridgeServer:
    """Localhost-only token-authenticated bridge serving offline JIZURA + song assets + MP4 save callback."""

    def __init__(
        self,
        *,
        install_dir: Path,
        session: dict[str, Any],
        on_mp4_saved: Callable[[Path], None] | None = None,
        on_project_saved: Callable[[Path], None] | None = None,
        on_ae_json_saved: Callable[[Path], None] | None = None,
        on_saved: Callable[[str, Path, str, str], None] | None = None,
    ) -> None:
        self.install_dir = Path(install_dir).resolve()
        self._sessions = {}
        self._lock = threading.Lock()
        self.update_session(session)
        self._callbacks = {'mp4': on_mp4_saved, 'project': on_project_saved, 'ae_json': on_ae_json_saved}
        self._on_saved = on_saved
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    @property
    def session(self):
        with self._lock:
            return self._sessions[self.token]

    def has_session(self, session_id: str) -> bool:
        with self._lock:
            return any(s.get('session_id') == session_id for s in self._sessions.values())

    def update_session(self, session: dict[str, Any]) -> None:
        data = {key: value for key, value in session.items()
                if isinstance(value, (str, int, float, bool, Path)) or value is None}
        out = Path(data['output_dir']).resolve()
        project = out / 'pv.jizura.json'
        audio = data.get('audio_path')
        data.update(output_dir=str(out), project_path=str(project), session_id=secrets.token_hex(16))
        data.setdefault('job_dir', str(out.parent))
        data.setdefault('song_id', data['job_dir'])
        data.setdefault('choreography_sha256', '')
        if not data.get('mix_sha256'):
            data['mix_sha256'] = file_hash(audio) if audio and Path(audio).is_file() else ''
        data['lrc_sha256'] = hashlib.sha256((data.get('lrc_text') or '').encode()).hexdigest()
        data.setdefault('lyrics_sha256', data['lrc_sha256'])
        project_valid = False
        if project.is_file():
            try:
                project_valid = isinstance(json.loads(project.read_bytes()), dict)
            except (OSError, ValueError):
                project_valid = False
        inputs_changed = False
        if project_valid:
            try:
                receipt = json.loads((out / 'pv.jizura.receipt.json').read_bytes())
                inputs_changed = receipt != dict(_project_inputs(data), project_sha256=file_hash(project))
            except (OSError, ValueError):
                inputs_changed = True
        data['inputs_changed'] = inputs_changed
        if not data.get('restore_mode') or data['restore_mode'] == 'auto':
            # Always resume an existing valid project by default; only start fresh if none exists or explicitly requested.
            data['restore_mode'] = 'resume' if project_valid else 'fresh'
        if data['restore_mode'] not in ('fresh', 'resume'):
            raise ValueError('Unknown JIZURA restore mode')
        with self._lock:
            self.token = secrets.token_urlsafe(24)
            self._sessions[self.token] = MappingProxyType(data)
            while len(self._sessions) > 16:
                del self._sessions[next(iter(self._sessions))]

    def start(self) -> str:
        if self._server is not None:
            return self.url()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                self._send_bytes(status, json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                 'application/json; charset=utf-8')

            def _session(self, qs):
                token = (qs.get('token') or [''])[0]
                with owner._lock:
                    session = owner._sessions.get(token)
                    if session:
                        return session
                self.close_connection = True
                self._send_json(HTTPStatus.FORBIDDEN, {'ok': False, 'error': 'invalid token'})
                return None

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                qs = parse_qs(parsed.query)
                sess = self._session(qs)
                if sess is None:
                    return
                route = parsed.path
                if route in ('/', '/index.html'):
                    lang = (qs.get('lang') or [sess.get('lang') or 'zh-CN'])[0]
                    fname = 'en.html' if lang == 'en' else ('ja.html' if lang == 'ja' else 'zh-hans.html')
                    html_file = owner.install_dir / fname
                    if not html_file.is_file():
                        html_file = owner.install_dir / 'zh-hans.html'
                    body = render_offline_html(
                        html_file, qs['token'][0],
                        song_id=sess.get('song_id') or sess.get('output_dir'),
                    )
                    self._send_bytes(HTTPStatus.OK, body, 'text/html; charset=utf-8')
                    return
                if route == '/api/manifest':
                    audio_p = Path(sess['audio_path']) if sess.get('audio_path') else None
                    cover_p = Path(sess['cover_path']) if sess.get('cover_path') else None
                    proj_p = Path(sess['project_path']) if sess.get('project_path') else None
                    self._send_json(HTTPStatus.OK, {
                        'ok': True,
                        'title': sess.get('title') or 'VWA',
                        'aspect': sess.get('aspect') or '16:9',
                        'has_audio': bool(audio_p and audio_p.is_file()),
                        'audio_name': audio_p.name if audio_p else '',
                        'has_lyrics': bool(sess.get('lrc_text')),
                        'cue_count': int(sess.get('cue_count') or 0),
                        'has_cover': bool(cover_p and cover_p.is_file()),
                        'cover_name': cover_p.name if cover_p else '',
                        'use_cover': bool(sess.get('use_cover')),
                        'restore_mode': sess['restore_mode'],
                        'inputs_changed': bool(sess.get('inputs_changed')),
                        'has_project': sess['restore_mode'] == 'resume' and bool(proj_p and proj_p.is_file()),
                    })
                    return
                if route == '/api/lyrics':
                    lrc_text = sess.get('lrc_text') or ''
                    if not lrc_text:
                        self._send_json(HTTPStatus.NOT_FOUND, {'ok': False, 'error': 'no lyrics'})
                        return
                    self._send_bytes(HTTPStatus.OK, lrc_text.encode('utf-8'), 'text/plain; charset=utf-8')
                    return
                if route == '/api/project':
                    proj_p = Path(sess['project_path']) if sess.get('project_path') else None
                    if sess['restore_mode'] != 'resume' or not proj_p or not proj_p.is_file():
                        self._send_json(HTTPStatus.NOT_FOUND, {'ok': False, 'error': 'no saved project'})
                        return
                    self._send_bytes(HTTPStatus.OK, proj_p.read_bytes(), 'application/json; charset=utf-8')
                    return
                if route in ('/api/audio', '/api/cover'):
                    key = 'audio_path' if route == '/api/audio' else 'cover_path'
                    p = Path(sess[key]) if sess.get(key) else None
                    if not p or not p.is_file():
                        self._send_json(HTTPStatus.NOT_FOUND, {'ok': False, 'error': 'missing media'})
                        return
                    mime, _ = mimetypes.guess_type(str(p))
                    mime = mime or ('audio/wav' if route == '/api/audio' else 'image/png')
                    size = p.stat().st_size
                    self.send_response(HTTPStatus.OK)
                    self.send_header('Content-Type', mime)
                    self.send_header('Content-Length', str(size))
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    with p.open('rb') as fh:
                        while True:
                            chunk = fh.read(524288)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {'ok': False, 'error': 'unknown route'})

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                qs = parse_qs(parsed.query)
                sess = self._session(qs)
                if sess is None:
                    return
                if parsed.path != '/api/save':
                    self._send_json(HTTPStatus.NOT_FOUND, {'ok': False, 'error': 'unknown route'})
                    return
                kind = (qs.get('kind') or [''])[0]
                raw_name = unquote((qs.get('name') or [''])[0])
                try:
                    length = int(self.headers.get('Content-Length') or '0')
                except ValueError:
                    length = 0
                if length <= 0:
                    self._send_json(HTTPStatus.BAD_REQUEST, {'ok': False, 'error': 'invalid content length'})
                    return

                out_dir = Path(sess['output_dir'])
                out_dir.mkdir(parents=True, exist_ok=True)
                try:
                    if shutil.disk_usage(out_dir).free < length + 64 * 1024**2:
                        self._send_json(HTTPStatus.INSUFFICIENT_STORAGE,
                                        {'ok': False, 'error': 'insufficient disk space'})
                        return
                except OSError:
                    pass
                suffix = {'mp4': '.mp4', 'png_zip': '.zip', 'project': '.json', 'ae_json': '.json'}.get(kind)
                if not suffix or not raw_name.lower().endswith(suffix):
                    self.close_connection = True
                    self._send_json(HTTPStatus.BAD_REQUEST, {'ok': False, 'error': 'invalid kind or filename'})
                    return
                pending = out_dir / f'.{secrets.token_hex(12)}.tmp'
                remaining = length
                try:
                    with pending.open('wb') as fh:
                        while remaining > 0:
                            chunk = self.rfile.read(min(524288, remaining))
                            if not chunk:
                                break
                            fh.write(chunk)
                            remaining -= len(chunk)
                    if remaining != 0:
                        raise IOError('传输未完整结束')
                    if suffix == '.json':
                        payload = json.loads(pending.read_bytes())
                        detected = classify_jizura_json(payload, raw_name)
                        if detected == 'unknown' or (kind == 'ae_json' and detected != kind):
                            raise ValueError('Unknown or inconsistent JIZURA JSON')
                        kind = detected
                        target = out_dir / ('pv.jizura.json' if kind == 'project' else 'jizura-ae.json')
                    else:
                        if kind == 'png_zip' and not zipfile.is_zipfile(pending):
                            raise ValueError('Invalid PNG archive')
                        if kind == 'mp4':
                            with pending.open('rb') as stream:
                                if stream.read(8)[4:] != b'ftyp':
                                    raise ValueError('Invalid MP4')
                        target = out_dir / _safe_filename(raw_name, sess.get('default_stem') or 'VWA-PV', suffix)
                    with owner._lock:
                        if qs['token'][0] not in owner._sessions:
                            self._send_json(HTTPStatus.FORBIDDEN, {'ok': False, 'error': 'invalid token'})
                            return
                        if suffix != '.json' and target.exists():
                            target = target.with_stem(f'{target.stem}-{secrets.token_hex(4)}')
                        replace_file(pending, target)
                        if kind == 'project':
                            atomic_json(out_dir / 'pv.jizura.receipt.json',
                                        dict(_project_inputs(sess), project_sha256=file_hash(target)))
                except (ValueError, RecursionError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {'ok': False, 'error': str(exc)})
                    return
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {'ok': False, 'error': str(exc)})
                    return
                finally:
                    pending.unlink(missing_ok=True)

                if callback := owner._callbacks.get(kind):
                    callback(target)
                if owner._on_saved:
                    owner._on_saved(kind, target, sess['song_id'], sess['session_id'])
                self._send_json(HTTPStatus.OK, {'ok': True, 'path': str(target), 'filename': target.name})

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, name='vwa-jizura-bridge', daemon=True)
        self._thread.start()
        return self.url()

    def url(self, lang: str | None = None) -> str:
        with self._lock:
            token = self.token
            chosen_lang = lang or self._sessions[token].get('lang') or 'zh-CN'
        return f'http://127.0.0.1:{self.port}/?token={token}&lang={chosen_lang}'

    def close(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except OSError as exc:
                import logging
                logging.getLogger(__name__).debug('JIZURA bridge shutdown ignored: %s', exc)
            self._server = None
            self._thread = None


def _find_chromium_app_exe() -> Path | None:
    if os.name != 'nt':
        return None
    roots = [
        os.environ.get('ProgramFiles(x86)', ''),
        os.environ.get('ProgramFiles', ''),
        os.environ.get('LocalAppData', ''),
    ]
    rels = (
        r'Microsoft\Edge\Application\msedge.exe',
        r'Google\Chrome\Application\chrome.exe',
    )
    for base in roots:
        if not base:
            continue
        for rel in rels:
            cand = Path(base) / rel
            if cand.is_file():
                return cand
    return None


def launch_studio_window(url: str) -> str:
    """Open JIZURA studio in a frameless Edge/Chrome --app window, falling back to default browser."""
    exe = _find_chromium_app_exe()
    if exe is not None:
        try:
            subprocess.Popen(
                [str(exe), f'--app={url}', '--window-size=1360,860'],
                close_fds=True,
            )
            return exe.stem.lower()
        except OSError:
            pass
    webbrowser.open(url)
    return 'browser'
