"""Zero-cycle outbound HTTP/proxy helpers shared across updater, downloads, and diagnostics."""
from __future__ import annotations

import json
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from vwa.app.vwa_paths import ROOT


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
        from vwa.preparation.download_sources import public_mirror_url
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
