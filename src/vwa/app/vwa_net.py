"""Zero-cycle outbound HTTP/proxy helpers shared across updater, downloads, and diagnostics."""
from __future__ import annotations

import json
import re
import urllib.request
from urllib.parse import unquote, urlsplit, urlunsplit

from vwa.app.vwa_paths import ROOT

_PUBLIC_HOST = re.compile(r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}')


def _safe_parts(path):
    if not isinstance(path, str) or not path.startswith('/') or path == '/':
        return None
    parts = path[1:].split('/')
    if any(not part for part in parts):
        return None
    for raw in parts:
        decoded = unquote(raw)
        if (decoded in ('.', '..') or '/' in decoded or '\\' in decoded
                or any(ord(char) < 32 or ord(char) == 127 for char in decoded)):
            return None
    return parts


def public_mirror_url(url, *, base=False):
    """Validate a public manifest URL. Do not include untrusted URLs in errors."""
    message = 'Invalid public HTTPS mirror URL'
    if (not isinstance(url, str) or not url or url != url.strip() or
            any(ord(c) <= 32 or ord(c) == 127 for c in url) or any(c in url for c in '\\?#')):
        raise ValueError(message)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ValueError(message) from None
    host = parsed.hostname or ''
    if (parsed.scheme != 'https' or not _PUBLIC_HOST.fullmatch(host)
            or host.startswith('localhost.') or host.endswith(('.localhost', '.local', '.internal', '.lan', '.home', '.corp', '.onion'))
            or '@' in parsed.netloc or port not in (None, 443)):
        raise ValueError(message)
    path = parsed.path.rstrip('/') if base else parsed.path
    if path and not _safe_parts(path) or not path and not base or '%' in unquote(path):
        raise ValueError(message)
    return urlunsplit(('https', parsed.netloc, path, '', ''))


def _proxy_preferences(root=None):
    cfg_path = (ROOT if root is None else root) / 'config.json'
    try:
        data = json.loads(cfg_path.read_text(encoding='utf-8-sig'))
        section = data.get('network_storage', {})
        mode = section.get('proxy_mode', data.get('network_proxy_mode', 'direct'))
        url = section.get('proxy_url', '')
        return (mode if mode in ('system', 'custom') else 'direct'), str(url).strip()
    except (OSError, ValueError, TypeError, AttributeError):
        return 'direct', ''


def network_proxy_mode(root=None) -> str:
    return _proxy_preferences(root)[0]


class _PublicDownloadRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            parts = urlsplit(newurl)
            if parts.fragment:
                raise ValueError()
            public_mirror_url(urlunsplit((parts.scheme, parts.netloc, parts.path, '', '')))
        except ValueError:
            raise OSError('Unsafe public download redirect') from None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def direct_urlopen(request, timeout=30, *, allow_system_proxy=False, public_download=False):
    """Honor the selected proxy for requests that opt in."""
    mode, url = _proxy_preferences() if allow_system_proxy else ('direct', '')
    if mode == 'system' and not public_download:
        return urllib.request.urlopen(request, timeout=timeout)
    proxies = None if mode == 'system' else {}
    if mode == 'custom':
        if not url:
            raise ValueError('请在设置中填写代理地址。')
        proxies = dict.fromkeys(('http', 'https'), url)
    handlers = [urllib.request.ProxyHandler(proxies)]
    if public_download:
        handlers.append(_PublicDownloadRedirects())
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)
