"""Run the official ModelScope CLI with direct-only upload transport on Windows."""
import ctypes
import ipaddress
import os
import socket
import struct
import sys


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


def enforce_direct(physical, lookup=interface_index):
    if not physical:
        raise OSError('Upload stopped: no active physical network adapter.')
    for key in tuple(os.environ):
        if key.casefold().endswith('_proxy'):
            os.environ.pop(key)
    os.environ['NO_PROXY'] = '*'
    import requests
    original_init = requests.sessions.Session.__init__
    original_send = requests.sessions.Session.send

    def session_init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self.trust_env = False

    def send(self, request, **kwargs):
        if any((kwargs.get('proxies') or {}).values()) or any(self.proxies.values()):
            raise OSError('Upload stopped: the client tried to configure a proxy.')
        return original_send(self, request, **kwargs)

    requests.sessions.Session.__init__ = session_init
    requests.sessions.Session.send = send

    def protected(original):
        def connect(self, endpoint):
            if self.family not in (socket.AF_INET, socket.AF_INET6):
                raise OSError('Upload stopped: unsupported transport.')
            address = public_ip(endpoint[0])
            if lookup(address) not in physical:
                raise OSError(f'Upload stopped: route to {address} does not use a physical network adapter.')
            return original(self, endpoint)
        return connect

    socket.socket.connect = protected(socket.socket.connect)
    socket.socket.connect_ex = protected(socket.socket.connect_ex)


def main(argv):
    packages, adapters, *args = argv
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
        enforce_direct({int(i) for i in adapters.split(',') if i})
    if args == ['check-upload-direct']:
        import requests
        response = requests.get('https://www.modelscope.cn/api/v1/datasets/Transilent/vwa-release-mirror/repo/tree',
                                params={'Revision': 'master'}, timeout=15)
        response.raise_for_status()
        print('ModelScope API reachable using direct-only upload transport.')
        return 0
    sys.argv[1:] = ['--endpoint', 'https://www.modelscope.cn', *args]
    from modelscope_hub.cli.main import run_cmd
    return run_cmd()


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
