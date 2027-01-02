"""Zero-cycle outbound HTTP/proxy helpers shared across updater, downloads, and diagnostics."""
from __future__ import annotations

import json
from pathlib import Path
import re
import ssl
import sys
import urllib.request
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from vwa.app.vwa_paths import ROOT, effective_data_root

_PUBLIC_HOST = re.compile(r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}')
_REDIRECT_HOST = re.compile(_PUBLIC_HOST.pattern.replace('[a-z0-9-]{0,61}', '[a-z0-9_-]{0,61}'))
_PRIVATE_SUFFIXES = ('.localhost', '.local', '.internal', '.lan', '.home', '.corp', '.onion', '.test', '.invalid', '.example')


def _safe_parts(path, *, redirect=False):
    if not isinstance(path, str) or not path.startswith('/') or path == '/':
        return None
    if redirect:
        path = re.sub(r'/+', '/', path)
        if path == '/':
            return []
    parts = path[1:].split('/')
    if any(not part for part in parts):
        return None
    for raw in parts:
        decoded = unquote(raw)
        while True:
            if (decoded in ('.', '..') or '/' in decoded or '\\' in decoded
                    or any(ord(char) < 32 or ord(char) == 127 for char in decoded)):
                return None
            expanded = unquote(decoded)
            if not redirect or expanded == decoded:
                break
            decoded = expanded
    return parts


def public_mirror_url(url, *, base=False, redirect=False):
    """Validate a public manifest URL. Do not include untrusted URLs in errors."""
    message = 'Invalid public HTTPS mirror URL'
    if (not isinstance(url, str) or not url or url != url.strip() or
            any(ord(c) <= 32 or ord(c) == 127 for c in url) or any(c in url for c in ('\\#' if redirect else '\\?#'))):
        raise ValueError(message)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise ValueError(message) from None
    host = parsed.hostname or ''
    host_pattern = _REDIRECT_HOST if redirect else _PUBLIC_HOST
    if (parsed.scheme != 'https' or not host_pattern.fullmatch(host)
            or host.startswith('localhost.') or host.endswith(_PRIVATE_SUFFIXES)
            or '@' in parsed.netloc or port not in (None, 443)):
        raise ValueError(message)
    path = parsed.path.removesuffix('/') if base else parsed.path
    checked = re.sub(r'/+', '/', path).removesuffix('/') if redirect else path
    if ((checked and _safe_parts(checked, redirect=redirect) is None)
            or (not checked and not (base or redirect)) or (not redirect and '%' in unquote(path))):
        raise ValueError(message)
    return urlunsplit(('https', parsed.netloc, path, parsed.query, ''))


_ROUTE_TIERS = {'modelscope': 0, 'r2': 1, 'github-release': 2}
_MIRROR_ID = re.compile(r'[a-z][a-z0-9-]{0,31}')


def mirror_records(rows, *, base=False, immutable=False):
    key = 'base_url' if base else 'url'
    if not isinstance(rows, list) or len(rows) > 16:
        raise ValueError('Invalid mirror list')
    result = []
    for row in rows:
        if (not isinstance(row, dict) or row.keys() - {'id', key, 'region', 'priority'}
                or not _MIRROR_ID.fullmatch(str(row.get('id', '')))):
            raise ValueError('Invalid mirror record')
        priority, region = row.get('priority', 100), row.get('region', 'global')
        if type(priority) is not int or not 0 <= priority <= 1000 or not re.fullmatch(r'[a-zA-Z0-9-]{1,16}', str(region)):
            raise ValueError('Invalid mirror priority or region')
        url = public_mirror_url(row.get(key), base=base)
        parsed = urlsplit(url)
        host = parsed.hostname
        if ((row['id'] == 'modelscope' and not (host == 'modelscope.cn' or host.endswith('.modelscope.cn')))
                or (row['id'] == 'github-release' and host != 'github.com')):
            raise ValueError('Mirror provider does not match its public host')
        if row['id'] in ('ghfast', 'gh_fast') or host == 'ghfast.top':
            continue
        if immutable and (host == 'modelscope.cn' or host.endswith('.modelscope.cn')):
            if not re.search(r'/resolve/[0-9a-fA-F]{40}(?:/|$)', parsed.path):
                continue
        result.append({**row, key: url, 'priority': priority, 'region': region})
    return result


def mirrored_asset(item, mirror_bases=None, *, immutable=False):
    """Resolve catalog bases against one asset while retaining its only size/SHA pin."""
    if 'mirrors' not in item and 'mirror_bases' not in item and mirror_bases is None:
        return item
    names = item.get('name', '')
    if (not isinstance(names, str) or not names or names in ('.', '..')
            or any(c in names for c in '/\\:') or any(ord(c) < 32 for c in names)
            or type(item.get('bytes')) is not int or item['bytes'] <= 0
            or not re.fullmatch(r'[0-9a-fA-F]{64}', str(item.get('sha256', '')))):
        raise ValueError('Mirrored asset requires a filename, byte count and SHA-256')
    explicit = mirror_records(item.get('mirrors', []), immutable=immutable)
    bases = mirror_records(item.get('mirror_bases', []), base=True, immutable=immutable)
    if mirror_bases is not None:
        bases += mirror_records(mirror_bases, base=True, immutable=immutable)
    concrete = [{**{k: v for k, v in row.items() if k != 'base_url'},
                 'url': row['base_url'] + '/' + quote(names, safe='')} for row in bases]
    ordered = sorted(explicit + concrete, key=lambda row: (_ROUTE_TIERS.get(row['id'], 3), row['priority']))
    unique = {row['url']: row for row in reversed(ordered)}
    return {**{k: v for k, v in item.items() if k != 'mirror_bases'},
            'mirrors': list(reversed(unique.values()))[:16]}


def _proxy_preferences(root=None):
    cfg_path = (effective_data_root(ROOT) if root is None else Path(root)) / 'config.json'
    try:
        data = json.loads(cfg_path.read_text(encoding='utf-8-sig'))
        section = data.get('network_storage')
        if not isinstance(section, dict):
            section = {}
        mode = section.get('proxy_mode', data.get('network_proxy_mode', 'system'))
        url = section.get('proxy_url', data.get('proxy_url', data.get('network_proxy_url', '')))
        return (mode if mode in ('direct', 'system', 'custom') else 'system'), str(url or '').strip()
    except (OSError, ValueError, TypeError, AttributeError):
        return 'system', ''


def network_proxy_mode(root=None) -> str:
    return _proxy_preferences(root)[0]


def validate_public_redirect(location: str, newurl: str) -> str:
    """Validate one redirect hop against SSRF, private hosts, and path traversal."""
    try:
        if any(ord(c) < 32 or ord(c) == 127 or c in '\\#' for c in location):
            raise ValueError()
        raw_path = urlsplit(location).path
        if raw_path and raw_path != '/':
            absolute_path = raw_path if raw_path.startswith('/') else '/' + raw_path
            normalized = re.sub(r'/+', '/', absolute_path).removesuffix('/')
            if normalized and _safe_parts(normalized, redirect=True) is None:
                raise ValueError()
        return public_mirror_url(newurl, redirect=True)
    except ValueError:
        raise OSError('Unsafe public download redirect') from None


class _PublicDownloadRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, on_redirect=None, *, public_download=True):
        self.on_redirect = on_redirect
        self.public_download = public_download

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if self.public_download:
            location = headers.get('Location', headers.get('URI', newurl))
            validate_public_redirect(location, newurl)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and self.on_redirect is not None:
            self.on_redirect(newurl)
        return redirected


def _certifi_cafile() -> str | None:
    """Locate a bundled Mozilla CA bundle (certifi) when Windows root stores lag behind."""
    try:
        import certifi
        candidate = Path(certifi.where())
        if candidate.is_file():
            return str(candidate)
    except (ImportError, OSError, AttributeError, TypeError):
        pass
    data_root = effective_data_root(ROOT)
    exec_dir = Path(sys.executable).resolve().parent
    rel = Path('Lib/site-packages/certifi/cacert.pem')
    for base in (
        exec_dir,
        ROOT / 'dependencies/vocal2midi/python',
        data_root / 'dependencies/vocal2midi/python',
        ROOT / 'runtime/python',
    ):
        candidate = base / rel
        if candidate.is_file():
            return str(candidate)
    return None


def _certifi_ssl_context() -> ssl.SSLContext | None:
    cafile = _certifi_cafile()
    if not cafile:
        return None
    try:
        return ssl.create_default_context(cafile=cafile)
    except (OSError, ssl.SSLError, ValueError):
        return None


def _is_ssl_cert_error(exc: BaseException) -> bool:
    reason = getattr(exc, 'reason', exc)
    if isinstance(reason, ssl.SSLCertVerificationError) or isinstance(exc, ssl.SSLCertVerificationError):
        return True
    if isinstance(reason, ssl.SSLError) or isinstance(exc, ssl.SSLError):
        return 'certificate_verify_failed' in str(reason).casefold()
    return False


def _open_with_options(request, timeout, *, mode, url, public_download, on_redirect, ssl_context=None):
    if mode == 'system' and not public_download and on_redirect is None and ssl_context is None:
        return urllib.request.urlopen(request, timeout=timeout)
    proxies = None if mode == 'system' else {}
    if mode == 'custom':
        if not url:
            proxies = {}
        else:
            proxies = dict.fromkeys(('http', 'https'), url)
    handlers = [urllib.request.ProxyHandler(proxies)]
    if ssl_context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_context))
    if public_download or on_redirect is not None:
        handlers.append(_PublicDownloadRedirects(on_redirect, public_download=public_download))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def direct_urlopen(request, timeout=30, *, allow_system_proxy=True, public_download=False, on_redirect=None):
    """Open a request with the selected proxy, optional redirect validation, and verified CA fallback."""
    mode, url = _proxy_preferences() if allow_system_proxy else ('direct', '')
    try:
        return _open_with_options(
            request, timeout, mode=mode, url=url,
            public_download=public_download, on_redirect=on_redirect,
        )
    except OSError as exc:
        if not _is_ssl_cert_error(exc):
            raise
        ctx = _certifi_ssl_context()
        if ctx is not None:
            try:
                return _open_with_options(
                    request, timeout, mode=mode, url=url,
                    public_download=public_download, on_redirect=on_redirect, ssl_context=ctx,
                )
            except OSError as certifi_exc:
                if mode == 'system' and _is_ssl_cert_error(certifi_exc):
                    return _open_with_options(
                        request, timeout, mode='direct', url='',
                        public_download=public_download, on_redirect=on_redirect, ssl_context=ctx,
                    )
                raise
        if mode == 'system':
            return _open_with_options(
                request, timeout, mode='direct', url='',
                public_download=public_download, on_redirect=on_redirect,
            )
        raise
