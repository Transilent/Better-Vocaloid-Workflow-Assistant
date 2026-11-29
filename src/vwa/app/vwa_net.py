"""Zero-cycle outbound HTTP/proxy helpers shared across updater, downloads, and diagnostics."""
from __future__ import annotations

import json
import urllib.request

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


def direct_urlopen(request, timeout=30, *, allow_system_proxy=False):
    """Honor the selected proxy for requests that opt in."""
    mode, url = _proxy_preferences() if allow_system_proxy else ('direct', '')
    if mode == 'system':
        return urllib.request.urlopen(request, timeout=timeout)
    proxies = {}
    if mode == 'custom':
        if not url:
            raise ValueError('请在设置中填写代理地址。')
        proxies = dict.fromkeys(('http', 'https'), url)
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies)).open(request, timeout=timeout)
