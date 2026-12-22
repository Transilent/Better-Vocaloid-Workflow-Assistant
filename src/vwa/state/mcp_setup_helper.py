"""Local desktop client configuration and bounded stdio smoke test."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from vwa.app.common import DATA_ROOT, ROOT
from vwa.app.vwa_paths import strip_extended_prefix

CLIENTS = ('Claude Desktop', 'Cursor', 'Codex CLI', 'Antigravity')
DEFAULT_DIR = DATA_ROOT / 'mcp-exchange'
SERVER = ROOT / 'src/vwa/mcp/server.py'


def runtime():
    candidates = (ROOT / 'dependencies/vocal2midi/python/python.exe',
                  ROOT / 'runtime/python/python.exe', Path(sys.executable))
    return next((path for path in candidates if path.is_file() and path.name.lower() == 'python.exe'),
                candidates[0])


def entry(exchange_dir='', live_bridge=False, *, runtime_tier='desktop_full', jobs_dir=None):
    directory = strip_extended_prefix(str(exchange_dir or DEFAULT_DIR))
    env = {'VWA_MCP_EXCHANGE_DIR': directory}
    if jobs_dir:
        env['VWA_JOBS_DIR'] = strip_extended_prefix(str(jobs_dir))
    if runtime_tier == 'lightweight_score':
        return dict(command='uvx', args=['vwa-mcp', '--exchange-root', directory], env=env)
    if runtime_tier != 'desktop_full':
        raise ValueError('Unknown MCP runtime tier')
    if live_bridge:
        env['VWA_MCP_LIVE_BRIDGE'] = '1'
    return dict(command=strip_extended_prefix(str(runtime())),
                args=['-B', strip_extended_prefix(str(SERVER)), '--exchange-root', directory], env=env)


def config_snippet(client, exchange_dir='', live_bridge=False, *, runtime_tier='desktop_full', jobs_dir=None):
    config = entry(exchange_dir, live_bridge, runtime_tier=runtime_tier, jobs_dir=jobs_dir)
    name = client.lower().replace(' ', '-')
    if name in ('codex', 'codex-cli'):
        return '\n'.join(['[mcp_servers.vwa]', *(f'{k} = {json.dumps(config[k], ensure_ascii=False)}'
                         for k in ('command', 'args')), '[mcp_servers.vwa.env]',
                         *(f'{k} = {json.dumps(v, ensure_ascii=False)}' for k, v in config['env'].items())])
    if name not in ('claude', 'claude-desktop', 'cursor', 'antigravity'):
        return ''
    return json.dumps({'mcpServers': {'vwa': config}}, ensure_ascii=False, indent=2)


def ensure_exchange(exchange_dir):
    folder = Path(exchange_dir or DEFAULT_DIR)
    if not folder.is_absolute() or folder.drive.startswith('\\\\'):
        raise ValueError('Local directory required')
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder) as probe:
        probe.write(b'vwa')
    return folder


def check_mcp_readiness(exchange_dir=''):
    start = time.perf_counter()
    result = dict(ok=False, python=runtime().is_file(), server=False, writable=False, handshake=False, toolCount=0)
    try:
        folder = ensure_exchange(exchange_dir)
        result['writable'] = True
        config = entry(folder)
        env = {k: os.environ[k] for k in ('SYSTEMROOT', 'TEMP', 'TMP', 'PATH', 'LOCALAPPDATA', 'USERPROFILE')
               if k in os.environ}
        options = dict(timeout=6, capture_output=True, env={**env, **config['env']},
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=True)
        subprocess.run([config['command'], '-B', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import vwa.mcp.server', str(SERVER.parents[2])], cwd=SERVER.parents[2], **options)
        result['server'] = True
        init = dict(protocolVersion='2025-06-18', capabilities={}, clientInfo=dict(name='vwa-desktop', version='1'))
        requests = [dict(id=1, method='initialize', params=init), dict(method='notifications/initialized'),
                    dict(id=2, method='tools/list', params={})]
        payload = ''.join(json.dumps(dict(jsonrpc='2.0', **row)) + '\n' for row in requests)
        output = subprocess.run([config['command'], *config['args']], input=payload.encode(), **options)
        responses = {row['id']: row['result'] for row in map(json.loads, output.stdout.splitlines())
                     if row['jsonrpc'] == '2.0'}
        result['handshake'] = responses[1]['serverInfo']['name'] == 'VWA' and 'tools' in responses[1]['capabilities']
        result['toolCount'] = len({tool['name'] for tool in responses[2]['tools']})
        result['ok'] = result['handshake'] and result['toolCount'] == 10
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        result['error'] = type(error).__name__
    result['latencyMs'] = round((time.perf_counter() - start) * 1000)
    return result
