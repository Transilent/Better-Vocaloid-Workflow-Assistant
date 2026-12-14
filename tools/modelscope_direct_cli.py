"""Run the official ModelScope CLI with direct-only upload transport on Windows."""
import ctypes
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
from urllib.parse import urlsplit


def public_ip(raw):
    address = ipaddress.ip_address(raw)
    if address.version == 6 and address.ipv4_mapped:
        address = address.ipv4_mapped
    if not address.is_global or address.is_multicast:
        raise OSError(f'Upload stopped: ModelScope resolved to a non-public address ({address}). Check TUN/DNS.')
    return address


def interface_index(address):
    if address.version == 4:
        raw = struct.pack('=H', socket.AF_INET) + b'\0\0' + address.packed + b'\0' * 8
    else:
        raw = struct.pack('=H', socket.AF_INET6) + b'\0' * 6 + address.packed + b'\0' * 4
    index = ctypes.c_ulong()
    ret = ctypes.WinDLL('iphlpapi.dll').GetBestInterfaceEx(ctypes.create_string_buffer(raw), ctypes.byref(index))
    if ret:
        raise OSError(f'Upload stopped: route lookup failed ({ret}).')
    return index.value



class _Pipe:
    def __init__(self, stream):
        self.stream = stream

    def makefile(self, *_args, **_kwargs):
        return self.stream


def _mihomo_get(resource):
    names = [x for x in os.listdir(r'\\.\pipe') if re.fullmatch(r'verge-mihomo-[A-Za-z0-9-]+', x)]
    if len(names) != 1:
        raise OSError('Upload stopped: could not identify a unique local Mihomo controller.')
    # App-managed, local-only Windows named pipe. No token retrieval.
    with open(r'\\.\pipe' + '\\' + names[0], 'r+b', buffering=0) as stream:
        stream.write(f'GET {resource} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n'.encode('ascii'))
        resp = http.client.HTTPResponse(_Pipe(stream))
        resp.begin()
        if resp.status != 200:
            raise OSError('Upload stopped: could not verify live Mihomo rules.')
        return json.loads(resp.read(2 * 1024**2))


def has_explicit_tun_direct(host, rules):
    # Consider only the contiguous prefix of enabled, explicit DIRECT domain rules.
    # Fail closed for other rule types and when a group (even a "Direct" group) is selected.
    for rule in rules:
        kind = str(rule.get('type', '')).casefold().replace('-', '')
        payload = str(rule.get('payload', '')).casefold().rstrip('.')
        if kind not in ('domain', 'domainsuffix') or rule.get('proxy') != 'DIRECT':
            break
        if rule.get('extra', {}).get('disabled'):
            continue
        if host == payload or kind == 'domainsuffix' and host.endswith('.' + payload):
            return True
    return False

def enforce_direct(physical, tun=None, lookup=interface_index):
    if not physical:
        raise OSError('Upload stopped: no active physical network adapter.')
    for key in tuple(os.environ):
        if key.casefold().endswith('_proxy'):
            os.environ.pop(key)
    os.environ['NO_PROXY'] = '*'
    import requests
    original_init = requests.sessions.Session.__init__
    original_send = requests.sessions.Session.send
    adapter_send = requests.adapters.HTTPAdapter.send

    def session_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self.trust_env = False

    def send(self, request, **kwargs):
        if any((kwargs.get('proxies') or {}).values()) or any(self.proxies.values()):
            raise OSError('Upload stopped: the client tried to configure a proxy.')
        return original_send(self, request, **kwargs)

    def checked_adapter(self, request, **kwargs):
        if tun is not None:
            parsed = urlsplit(request.url)
            host = (parsed.hostname or '').casefold().rstrip('.')
            if parsed.scheme != 'https' or not host or _mihomo_get('/configs').get('mode') != 'rule':
                raise OSError('Upload stopped: expected HTTPS and Clash rule mode.')
            if not has_explicit_tun_direct(host, _mihomo_get('/rules')['rules']):
                raise OSError(f'Upload stopped: no preceding DIRECT rule for {host}.')
        return adapter_send(self, request, **kwargs)

    requests.adapters.HTTPAdapter.send = checked_adapter
    requests.sessions.Session.__init__ = session_init
    requests.sessions.Session.send = send

    def protected(original):
        def connect(self, endpoint):
            if self.family not in (socket.AF_INET, socket.AF_INET6):
                raise OSError('Upload stopped: unsupported transport.')
            address = ipaddress.ip_address(endpoint[0])
            wanted = address.ipv4_mapped if address.version == 6 and address.ipv4_mapped else address
            if tun is not None and lookup(wanted) == tun:
                if wanted not in ipaddress.ip_network('198.18.0.0/15'):
                    public_ip(endpoint[0])
            elif lookup(public_ip(endpoint[0])) not in physical:
                raise OSError(f'Upload stopped: route to {address} is not on an allowed network adapter.')
            return original(self, endpoint)
        return connect

    socket.socket.connect = protected(socket.socket.connect)
    socket.socket.connect_ex = protected(socket.socket.connect_ex)


_TUN_HINTS = ('meta', 'mihomo', 'clash', 'sing-box', 'wintun', 'verge')
_VIRTUAL_HINTS = (
    'vethernet', 'hyper-v', 'wsl', 'tailscale', 'zerotier', 'wireguard',
    'vmware', 'virtualbox', 'loopback', 'bluetooth', 'docker', 'radmin',
)


def classify_windows_adapters(records):
    """Classify Windows Get-NetAdapter rows into (physical_indices, tun_index)."""
    physical = set()
    tun_candidates = []
    for row in records or ():
        if str(row.get('Status') or '').casefold() != 'up':
            continue
        try:
            idx = int(row['ifIndex'])
        except (KeyError, TypeError, ValueError):
            continue
        name = str(row.get('Name') or '').casefold()
        desc = str(row.get('InterfaceDescription') or '').casefold()
        joined = f'{name} {desc}'
        if any(h in joined for h in _TUN_HINTS):
            tun_candidates.append(idx)
            continue
        if any(h in joined for h in _VIRTUAL_HINTS):
            continue
        physical.add(idx)
    tun = tun_candidates[0] if len(tun_candidates) == 1 else None
    return physical, tun


def detect_windows_adapters():
    """Dynamically query live Windows active physical and TUN adapter indices."""
    cmd = [
        'powershell', '-NoProfile', '-Command',
        "Get-NetAdapter | Where-Object { $_.Status -eq 'Up' } | "
        "Select-Object Name, InterfaceDescription, ifIndex, Status | ConvertTo-Json -Compress",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=15)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise OSError(f'Upload stopped: failed to detect Windows network adapters ({proc.stderr.strip()}).')
    parsed = json.loads(proc.stdout)
    rows = parsed if isinstance(parsed, list) else [parsed]
    return classify_windows_adapters(rows)


def resolve_adapter_args(adapters_text, tun_text, detector=detect_windows_adapters):
    """Resolve explicit or 'auto' adapter/TUN CLI arguments."""
    if adapters_text.casefold() == 'auto' or tun_text.casefold() == 'auto':
        detected_physical, detected_tun = detector()
    else:
        detected_physical, detected_tun = set(), None
    if adapters_text.casefold() == 'auto':
        physical = detected_physical
    else:
        physical = {int(i) for i in adapters_text.split(',') if i}
    if tun_text.casefold() == 'auto':
        tun = detected_tun
    elif tun_text == '-':
        tun = None
    else:
        tun = int(tun_text)
    return physical, tun


def main(argv):
    packages, adapters, tun_text, *args = argv
    # Fix the trusted endpoint; credentials belong in the installed CLI's cache.
    if any(arg in ('--sync', '--token', '--endpoint') or
           arg.startswith(('--sync=', '--token=', '--endpoint=')) for arg in args):
        raise SystemExit('Do not use --sync, --token or --endpoint with the VWA mirror maintainer CLI.')
    sys.path.insert(0, packages)
    import importlib.metadata
    if importlib.metadata.version('modelscope-hub') != '0.7.2':
        raise SystemExit('Unexpected ModelScope CLI version.')
    # Also cover the SDK's nested upload subcommands.
    if 'upload' in args or args == ['check-upload-direct']:
        physical, tun = resolve_adapter_args(adapters, tun_text)
        enforce_direct(physical, tun)
    if args == ['check-upload-direct']:
        import requests
        response = requests.get('https://www.modelscope.cn/api/v1/datasets/Transilent/vwa-release-mirror/repo/tree',
                                params={'Revision': 'master'}, timeout=15)
        response.raise_for_status()
        print('ModelScope API reachable under the enforced direct-only transport.')
        return 0
    sys.argv[1:] = ['--endpoint', 'https://www.modelscope.cn', *args]
    from modelscope_hub.cli.main import run_cmd
    return run_cmd()


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
