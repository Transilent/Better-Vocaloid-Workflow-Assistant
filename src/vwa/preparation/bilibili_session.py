"""Opt-in Bilibili download authentication from a local cookies.txt export."""
import base64
import http.cookiejar
import json
import math
import time
from pathlib import Path

from vwa.app.common import DATA_ROOT, atomic_json, direct_urlopen, load_config, native_path

BILIBILI_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Referer': 'https://www.bilibili.com/',
}


def options(tools=None):
    values = (load_config() if tools is None else tools).get('bilibili_download', {})
    if not isinstance(values, dict):
        raise ValueError('B站下载设置无效。')
    result = {'use_login': values.get('use_login', False),
              'timeout': values.get('timeout', 30), 'retries': values.get('retries', 3)}
    if (type(result['use_login']) is not bool or type(result['timeout']) is not int
            or not 5 <= result['timeout'] <= 120 or type(result['retries']) is not int
            or not 0 <= result['retries'] <= 10):
        raise ValueError('B站下载超时应为 5–120 秒，重试应为 0–10 次。')
    return result


def save_options(**values):
    result = options({'bilibili_download': values})
    path = DATA_ROOT / 'config.json'
    data = json.loads(path.read_text(encoding='utf-8-sig')) if path.is_file() else load_config(False)
    data['bilibili_download'] = result
    atomic_json(path, data)


def task_options(tools):
    """Network preferences can change between retries without rewriting a job."""
    current = load_config()
    return options(current if 'bilibili_download' in current else tools)


def filtered(cookies):
    """Keep only valid cookies scoped to bilibili.com; never log their values."""
    result = []
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        domain = cookie.get('domain', '')
        if not isinstance(domain, str):
            continue
        domain = domain.lower()
        host = domain.lstrip('.')
        if host != 'bilibili.com' and not host.endswith('.bilibili.com'):
            continue
        name, value, path = cookie.get('name'), cookie.get('value'), cookie.get('path', '/')
        expires = cookie.get('expires', -1)
        if (not isinstance(name, str) or not name or not isinstance(value, str)
                or not isinstance(path, str) or not path.startswith('/')
                or any(c in name + value + path + domain for c in '\r\n\x00')
                or type(expires) not in (int, float)
                or (type(expires) is float and not math.isfinite(expires))
                or (expires > 0 and expires <= time.time())):
            continue
        result.append({**cookie, 'domain': domain})
    return result


def session_path():
    return DATA_ROOT / 'cache/accounts/bilibili-session.json'


def save_cookies(cookies):
    """DPAPI encryption ties a session to this Windows user and computer."""
    import win32crypt
    cookies = filtered(cookies)
    path = session_path()
    if not any(c['name'] == 'SESSDATA' and c['value'] for c in cookies):
        return False
    encoded = json.dumps(cookies, separators=(',', ':')).encode('utf-8')
    # Avoid rewriting an unchanged local record.
    if path.is_file():
        try:
            if read_cookies() == cookies:
                return True
        except ValueError:
            pass
    encrypted = win32crypt.CryptProtectData(encoded, 'VWA Bilibili', None, None, None, 1)
    atomic_json(path, {'version': 1, 'encryption': 'windows-dpapi',
                       'payload': base64.b64encode(encrypted).decode('ascii')})
    return True


def read_cookies():
    import win32crypt
    path = session_path()
    if not path.is_file():
        return []
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
        if record['version'] != 1 or record['encryption'] != 'windows-dpapi':
            raise ValueError('session format')
        encrypted = base64.b64decode(record['payload'], validate=True)
        raw = win32crypt.CryptUnprotectData(encrypted, None, None, None, 1)[1]
        cookies = json.loads(raw)
        if not isinstance(cookies, list):
            raise ValueError('session format')
        return filtered(cookies)
    except Exception:
        raise ValueError('无法读取 B 站登录状态，请重新导入 B 站登录文件。') from None


def import_cookie_file(path):
    """Read a Netscape cookies.txt file and save only the valid Bilibili entries."""
    rows = []
    try:
        with Path(native_path(path)).open(encoding='utf-8-sig') as source:
            header = source.readline().strip()
            if header not in ('# Netscape HTTP Cookie File', '# HTTP Cookie File'):
                raise ValueError('unexpected cookie file header')
            for line in source:
                line = line.rstrip('\r\n')
                http_only = line.startswith('#HttpOnly_')
                if not line or (line.startswith('#') and not http_only):
                    continue
                domain, subdomains, cookie_path, secure, expires, name, value = (
                    line.removeprefix('#HttpOnly_').split('\t'))
                if subdomains not in ('TRUE', 'FALSE') or secure not in ('TRUE', 'FALSE'):
                    raise ValueError('invalid cookie flags')
                domain = ('.' if subdomains == 'TRUE' else '') + domain.lstrip('.')
                rows.append({'domain': domain, 'name': name, 'value': value, 'path': cookie_path,
                             'expires': int(expires or '0') or -1, 'secure': secure == 'TRUE',
                             'httpOnly': http_only})
    except (OSError, ValueError, OverflowError):
        raise ValueError('无法读取这个登录文件，请选择浏览器导出的 cookies.txt。') from None
    if not save_cookies(rows):
        raise ValueError('文件中没有可用的 B 站登录信息，请在浏览器登录后重新导出。')


def bilibili_proxy_policy(tools=None):
    """Respect explicit system/custom proxy configuration; default direct when unset."""
    cfg = dict(load_config(resolve_paths=False) or {})
    if isinstance(tools, dict):
        for key in ('network_proxy_mode', 'proxy_url'):
            if key in tools and tools[key] is not None:
                cfg[key] = tools[key]
    mode = str(cfg.get('network_proxy_mode') or 'direct').strip().lower()
    url = str(cfg.get('proxy_url') or '').strip()
    if mode == 'custom' and url:
        return True, url
    if mode == 'system':
        return True, None
    return False, ''


def fetch_view(bv, tools=None, *, headers=None, urlopen=None, sleeper=None, allow_system_proxy=None):
    """Fetch public Bilibili video metadata, using optional opt-in cookies."""
    import urllib.error
    import urllib.parse
    import urllib.request

    settings = task_options(tools)
    url = 'https://api.bilibili.com/x/web-interface/view?' + urllib.parse.urlencode({'bvid': bv})
    req = urllib.request.Request(url, headers=dict(headers or BILIBILI_HEADERS))
    if cookie := cookie_header(download_cookies(settings), url):
        req.add_unredirected_header('Cookie', cookie)
    opener = direct_urlopen if urlopen is None else urlopen
    open_kwargs = {'timeout': settings['timeout']}
    if allow_system_proxy is not None:
        open_kwargs['allow_system_proxy'] = allow_system_proxy
    else:
        open_kwargs['allow_system_proxy'] = bilibili_proxy_policy(tools)[0]
    wait = time.sleep if sleeper is None else sleeper
    for attempt in range(settings['retries'] + 1):
        try:
            with opener(req, **open_kwargs) as response:
                data = json.load(response)
            break
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            if (attempt == settings['retries'] or
                    isinstance(error, urllib.error.HTTPError) and error.code not in (429, 500, 502, 503, 504)):
                raise
            wait(min(4, .5 * 2 ** attempt))
    if data.get('code') != 0:
        raise RuntimeError(f"读取 B站简介失败：{data.get('message', data.get('code'))}")
    return data['data']


def download_cookies(settings):
    if not settings['use_login']:
        return []
    cookies = read_cookies()
    if not any(c['name'] == 'SESSDATA' and c['value'] for c in cookies):
        raise ValueError('找不到可用的 B 站登录信息。请导入登录文件，或关闭下载登录。')
    return cookies


def cookie_jar(cookies):
    jar = http.cookiejar.CookieJar()
    for c in filtered(cookies):
        expiry = c.get('expires', -1)
        jar.set_cookie(http.cookiejar.Cookie(0, c['name'], c['value'], None, False,
            c['domain'], c['domain'].startswith('.'), c['domain'].startswith('.'),
            c.get('path', '/'), True, bool(c.get('secure', True)),
            int(expiry) if expiry > 0 else None, expiry <= 0, None, None, {}, False))
    return jar


def cookie_header(cookies, url):
    import urllib.request
    request = urllib.request.Request(url)
    cookie_jar(cookies).add_cookie_header(request)
    return request.get_header('Cookie')


def configure_downloader(downloader, cookies):
    for c in cookie_jar(cookies):
        downloader.cookiejar.set_cookie(c)


def verify_login(cookies, timeout=30, *, tools=None):
    import urllib.request
    from vwa.app.common import direct_urlopen
    url = 'https://api.bilibili.com/x/web-interface/nav'
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://www.bilibili.com/'})
    if value := cookie_header(cookies, url):
        request.add_unredirected_header('Cookie', value)
    allow_proxy = bilibili_proxy_policy(tools)[0]
    with direct_urlopen(request, timeout=timeout, allow_system_proxy=allow_proxy) as response:
        payload = json.loads(response.read(1024**2))
    if payload.get('code') != 0 or not payload.get('data', {}).get('isLogin'):
        raise ValueError('B 站登录已失效。请在浏览器重新登录并导入登录文件，或关闭下载登录。')
    return True
