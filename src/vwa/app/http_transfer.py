"""Pooled HTTP/1.1 download transport and shared transfer guards.

Centralizes requests.Session connection pooling, per-hop SSRF/public-mirror
redirect validation, item validation, and Windows reparse-point checks for
both parallel ranged and single-stream component/update downloads.
"""
from __future__ import annotations

from functools import partial
from http.client import IncompleteRead
from pathlib import Path
import re
import threading
import urllib.error
from urllib.parse import urljoin, urlsplit
import urllib.request

from vwa.app import vwa_net

_MAX_REDIRECTS = 10
_REDIRECT_CODES = frozenset((301, 302, 303, 307, 308))
_REPARSE_ATTRIBUTE = 1024
_SESSION_LOCK = threading.Lock()
_SESSIONS: dict[tuple[str, str], object] = {}


def validate_download_item(item: dict, *, require_sha256: bool = True) -> tuple[str, int]:
    """Validate manifest filename, byte count, and optional lowercase SHA-256."""
    name = item['name']
    if name in ('', '.', '..') or Path(name).name != name or any(c in name for c in ('/', '\\', ':')):
        raise ValueError('Invalid download filename')
    total = item['bytes']
    if not isinstance(total, int) or total < 1:
        raise ValueError('下载清单无效。')
    if require_sha256 and not re.fullmatch('[a-f0-9]{64}', str(item.get('sha256', ''))):
        raise ValueError('下载清单无效。')
    return name, total


def is_reparse_or_symlink(path: Path) -> bool:
    """Return True if ``path`` is a symlink or NTFS junction (allowing OneDrive/CompactOS reparse points)."""
    if path.is_symlink():
        return True
    if not path.exists():
        return False
    from vwa.app.vwa_paths import is_link_reparse
    return is_link_reparse(path.lstat(), path)


def ensure_not_reparse(path: Path, message: str) -> None:
    if is_reparse_or_symlink(path):
        raise ValueError(message)


def read_available(response, size: int) -> bytes:
    """Read currently buffered/available bytes (up to ``size``) without stalling the watchdog."""
    return getattr(response, 'read1', response.read)(size)


def _get_session(mode: str, proxy_url: str):
    key = (mode, proxy_url)
    with _SESSION_LOCK:
        session = _SESSIONS.get(key)
        if session is not None:
            return session
        import requests
        from requests.adapters import HTTPAdapter

        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=16, max_retries=0)
        session.mount('https://', adapter)
        session.mount('http://', adapter)
        if mode == 'system':
            session.trust_env = True
        elif mode == 'direct':
            session.trust_env = False
            session.proxies = {}
        elif mode == 'custom':
            if not proxy_url:
                session.trust_env = False
                session.proxies = {}
            else:
                session.trust_env = False
                session.proxies = {'http': proxy_url, 'https': proxy_url}
        _SESSIONS[key] = session
        return session


def close_sessions() -> None:
    """Close and clear all pooled HTTP sessions (primarily for tests/shutdown)."""
    with _SESSION_LOCK:
        sessions = list(_SESSIONS.values())
        _SESSIONS.clear()
    for session in sessions:
        try:
            session.close()
        except OSError:
            pass


class _RequestsResponseAdapter:
    """urllib-compatible streaming response wrapper backed by a pooled requests.Response."""

    def __init__(self, response, final_url: str):
        self._response = response
        self._url = final_url
        self.status = response.status_code
        self.headers = response.headers

    def geturl(self) -> str:
        return self._url

    def _read_raw(self, size: int, *, single_recv: bool) -> bytes:
        from urllib3.exceptions import ProtocolError, ReadTimeoutError, TimeoutError as Urllib3Timeout

        try:
            raw = self._response.raw
            if single_recv and hasattr(raw, 'read1'):
                amt = None if size is None or size < 0 else size
                return raw.read1(amt, decode_content=False)
            amt = None if size is None or size < 0 else size
            return raw.read(amt, decode_content=False)
        except (ReadTimeoutError, Urllib3Timeout, TimeoutError) as exc:
            raise TimeoutError(str(exc)) from exc
        except ProtocolError as exc:
            raise IncompleteRead(b'') from exc
        except OSError:
            raise

    def read(self, size: int = -1) -> bytes:
        return self._read_raw(size, single_recv=False)

    def read1(self, size: int = -1) -> bytes:
        return self._read_raw(size, single_recv=True)

    def close(self) -> None:
        self._response.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


def _unpack_request(request) -> tuple[str, str, dict[str, str], object]:
    if isinstance(request, urllib.request.Request):
        headers = {k: v for k, v in request.header_items()}
        return request.full_url, request.get_method(), headers, request.data
    return str(request), 'GET', {}, None


def pooled_urlopen(
    request,
    timeout: float = 30,
    *,
    allow_system_proxy: bool = True,
    public_download: bool = False,
    on_redirect=None,
):
    """Open an HTTP(S) request using a pooled requests.Session with per-hop SSRF validation."""
    import requests

    mode, proxy_url = vwa_net._proxy_preferences() if allow_system_proxy else ('direct', '')
    if mode == 'custom' and not proxy_url:
        mode, proxy_url = 'direct', ''
    session = _get_session(mode, proxy_url)
    url, method, headers, data = _unpack_request(request)
    # Preserve exact wire bytes unless the caller explicitly requests compression.
    req_headers = dict(headers)
    if not any(k.lower() == 'accept-encoding' for k in req_headers):
        req_headers['Accept-Encoding'] = 'identity'
    proxies = {'http': None, 'https': None} if mode == 'direct' else None
    verify: bool | str = True

    def _send(target_url, req_method, req_data):
        nonlocal proxies, verify
        try:
            return session.request(
                req_method,
                target_url,
                headers=req_headers,
                data=req_data,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
                proxies=proxies,
                verify=verify,
            )
        except requests.exceptions.SSLError as ssl_exc:
            cafile = vwa_net._certifi_cafile()
            if cafile and verify is True:
                verify = cafile
                try:
                    return session.request(
                        req_method,
                        target_url,
                        headers=req_headers,
                        data=req_data,
                        timeout=timeout,
                        stream=True,
                        allow_redirects=False,
                        proxies=proxies,
                        verify=verify,
                    )
                except requests.exceptions.SSLError:
                    if mode == 'system' and proxies is None:
                        proxies = {'http': None, 'https': None}
                        return session.request(
                            req_method,
                            target_url,
                            headers=req_headers,
                            data=req_data,
                            timeout=timeout,
                            stream=True,
                            allow_redirects=False,
                            proxies=proxies,
                            verify=verify,
                        )
                    raise
            if mode == 'system' and proxies is None:
                proxies = {'http': None, 'https': None}
                return session.request(
                    req_method,
                    target_url,
                    headers=req_headers,
                    data=req_data,
                    timeout=timeout,
                    stream=True,
                    allow_redirects=False,
                    proxies=proxies,
                    verify=verify,
                )
            raise ssl_exc

    current_url = url
    current_method = method
    current_data = data
    for _hop in range(_MAX_REDIRECTS + 1):
        try:
            resp = _send(current_url, current_method, current_data)
        except requests.exceptions.Timeout as exc:
            raise TimeoutError(str(exc)) from exc
        except requests.exceptions.RequestException as exc:
            raise urllib.error.URLError(exc) from exc

        if resp.status_code in _REDIRECT_CODES:
            location = resp.headers.get('Location') or resp.headers.get('URI') or ''
            resp.close()
            if not location:
                raise urllib.error.HTTPError(current_url, resp.status_code, resp.reason or '', resp.headers, None)
            next_url = urljoin(current_url, location)
            if public_download:
                vwa_net.validate_public_redirect(location, next_url)
            if on_redirect is not None:
                on_redirect(next_url)
            if urlsplit(next_url).netloc.lower() != urlsplit(current_url).netloc.lower():
                for sensitive in list(req_headers):
                    if sensitive.lower() in ('authorization', 'cookie'):
                        req_headers.pop(sensitive, None)
            if resp.status_code == 303 or (resp.status_code in (301, 302) and current_method == 'POST'):
                current_method = 'GET'
                current_data = None
            current_url = next_url
            continue

        if resp.status_code >= 400:
            code, reason, resp_headers = resp.status_code, resp.reason or '', resp.headers
            resp.close()
            raise urllib.error.HTTPError(current_url, code, reason, resp_headers, None)

        return _RequestsResponseAdapter(resp, current_url)

    raise urllib.error.URLError('Too many redirects')


pooled_urlopen._vwa_supports_on_redirect = True


def resolve_transfer_opener(opener, module_direct_urlopen, item_url: str):
    """Prefer pooled_urlopen by default while honoring injected or monkeypatched openers."""
    is_https = str(item_url or '').startswith('https://')
    if opener is None or opener is module_direct_urlopen:
        if module_direct_urlopen is not vwa_net.direct_urlopen:
            return partial(module_direct_urlopen, public_download=True) if is_https else module_direct_urlopen
        return partial(pooled_urlopen, public_download=True) if is_https else pooled_urlopen
    if opener is vwa_net.direct_urlopen:
        return partial(pooled_urlopen, public_download=True) if is_https else pooled_urlopen
    return opener
