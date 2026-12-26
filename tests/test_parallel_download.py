"""Real concurrent Range requests, cancellation/resume and corrupt-range rejection."""
import unittest
import hashlib
import json
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import re
import tempfile
import threading
import time
from unittest.mock import patch

APP=Path(__file__).resolve().parents[1]
from mirror_http_fixture import LoopbackServer, backup_bytes, serve
from vwa.app import parallel_download as downloader


class ParallelDownloadTests(unittest.TestCase):
    def test_concurrent_ranges(self):
        payload=bytes(range(256))*8192
        segment_size = 256 * 1024
        active=0
        peak=0
        lock=threading.Lock()
        bad=False
        invert = bytes(b ^ 1 for b in range(256))

        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self):
                nonlocal active, peak
                if self.path=='/no-range':
                    self.send_response(200)
                    self.end_headers()
                    return
                if self.path=='/missing':
                    self.send_error(503)
                    return
                match=re.fullmatch(r'bytes=(\d+)-(\d+)',self.headers.get('Range',''))
                if not match:
                    self.send_response(200)
                    self.end_headers()
                    return
                start,end=map(int,match.groups())
                self.send_response(206)
                self.send_header('Content-Range',f'bytes {start+1 if bad and end>0 else start}-{end}/{len(payload)}')
                self.send_header('ETag','"unchanged"')
                self.send_header('Content-Length',str(end-start+1))
                self.end_headers()
                with lock:
                    active+=1
                    peak=max(peak,active)
                try:
                    # Keep the second wave in flight past the progress callback's 150 ms throttle.
                    if self.path == '/cancel' and start >= 3 * segment_size:
                        time.sleep(.18)
                    for position in range(start,end+1,65536):
                        if self.path == '/asset' and end > 0:
                            time.sleep(.003)
                        block=payload[position:min(position+65536,end+1)]
                        self.wfile.write(block.translate(invert) if self.path=='/corrupt' else block)
                        if self.path=='/drop-range' and end>0:
                            self.close_connection=True
                            return
                except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
                    pass
                finally:
                    with lock: active-=1

        server=LoopbackServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval': .02},daemon=True)
        thread.start()
        url=f'http://127.0.0.1:{server.server_port}'
        item={'name':'asset.bin','bytes':len(payload),'sha256':hashlib.sha256(payload).hexdigest(),'url':url+'/asset'}
        try:
            with tempfile.TemporaryDirectory(dir=APP/'work',prefix='ranges-', ignore_cleanup_errors=True) as temp:
                folder=Path(temp)
                result=downloader.download(item,folder/'complete',lambda *args:None,workers=4,segment_bytes=segment_size,source='direct')
                assert result.read_bytes()==payload and peak>=2, 'Connections must overlap'
                assert not (result.parent/'asset.bin.segments').exists()
                stop=threading.Event()
                def progress(done,*args):
                    if done>=segment_size: stop.set()
                try:
                    downloader.download(item, folder/'resume', progress, stop.is_set, workers=3,
                                        segment_bytes=segment_size, routes=[url+'/cancel'])
                    raise AssertionError('Cancellation was ignored')
                except InterruptedError: pass
                assert not (folder/'resume/asset.bin').exists()
                assert list((folder/'resume/asset.bin.segments').glob('*.part'))
                parts=list((folder/'resume/asset.bin.segments').glob('*.part'))
                assert len(parts)==1 and parts[0].name=='data.part' and parts[0].stat().st_size==len(payload)
                stop.clear()
                result=downloader.download(item,folder/'resume',lambda *args:None,stop.is_set,workers=4,segment_bytes=segment_size,source='direct')
                assert result.read_bytes()==payload
                bad=True
                try:
                    downloader.download(item,folder/'invalid',lambda *args:None,workers=2,segment_bytes=segment_size,source='direct')
                    raise AssertionError('Invalid Content-Range accepted')
                except downloader.RangeUnsupported: pass
                assert not (folder/'invalid/asset.bin').exists()
                bad=False
                with patch.object(downloader,'ranked_download_urls',return_value=[url+'/missing',url+'/asset']):
                    result=downloader.download(item,folder/'fallback',lambda *args:None,workers=2,segment_bytes=segment_size)
                    assert result.read_bytes()==payload
                with patch.object(downloader,'ranked_download_urls',return_value=[url+'/corrupt',url+'/asset']):
                    result=downloader.download(item,folder/'bad-mirror',lambda *args:None,workers=2,segment_bytes=segment_size)
                    assert result.read_bytes()==payload, 'A corrupt mirror must not stop a verified alternate route'
                requests = []
                def progress_retained(done, *args):
                    requests.append(done)
                try:
                    downloader.download(item, folder/'retain-on-drop', progress_retained, workers=2,
                                        segment_bytes=segment_size, routes=[url+'/drop-range', url+'/no-range'])
                    raise AssertionError('Interrupted transfer appeared complete')
                except downloader.TransferInterrupted:
                    saved = json.loads((folder/'retain-on-drop/asset.bin.segments/segments.json').read_text())
                    assert 0 < sum(saved['lengths']) < len(payload)
                result = downloader.download(item, folder/'retain-on-drop', lambda *args:None, workers=2,
                                             segment_bytes=segment_size, routes=[url+'/asset'])
                assert result.read_bytes()==payload
                # Migrate a historical part-based download while retaining its prefix.
                legacy=folder/'legacy/asset.bin.segments';legacy.mkdir(parents=True)
                (legacy/'segments.json').write_text(json.dumps({'bytes':len(payload),'sha256':item['sha256'],'segment_bytes':segment_size}))
                (legacy/'000000.part').write_bytes(payload[:segment_size])
                result=downloader.download(item,folder/'legacy',lambda *args:None,workers=2,segment_bytes=segment_size,source='direct')
                assert result.read_bytes()==payload
                try:
                    downloader.download(dict(item,sha256='0'*64),folder/'hash',lambda *args:None,workers=2,segment_bytes=segment_size,source='direct')
                    raise AssertionError('Invalid SHA-256 accepted')
                except ValueError: pass
                assert not (folder/'hash/asset.bin').exists()
        finally:
            server.shutdown()
            server.server_close()
        print('PASS: real parallel connections, resume, cancellation, alternate route, Content-Range and SHA-256 guards')

        # Measure consumed bytes from the successful backup rather than TCP bytes that
        # a slow peer may have sent after the transfer was already cancelled.

    def test_digest_validation(self):
        material = bytes(range(256)) * 2048
        pin = hashlib.sha256(material).hexdigest()
        for mode in ('slow', 'drop', 'corrupt', 'dirty-drop'):
            with (serve(material) as (port, requests), serve(material, '127.0.0.2') as (backup_port, backup_requests),
                  tempfile.TemporaryDirectory(dir=APP/'work', ignore_cleanup_errors=True) as temp):
                folder = Path(temp)
                primary = f'http://127.0.0.1:{port}/{mode}'
                backup = f'http://127.0.0.2:{backup_port}/good'
                began = time.monotonic()
                notices = []
                result = downloader.download(
                    {'name': 'fixture.bin', 'bytes': len(material), 'sha256': pin, 'url': primary},
                    folder / 'download', lambda done, total, text: notices.append((done, text)),
                    workers=2, segment_bytes=128*1024, routes=[primary, backup], health_root=folder,
                    min_rate_bytes_per_sec=128*1024 if mode == 'slow' else 0,
                    slow_grace_seconds=.14, slow_window_seconds=.24,
                )
                elapsed = time.monotonic() - began
                assert result.read_bytes() == material and requests and backup_requests
                copied = backup_bytes(backup_requests)
                reused = len(material) - copied
                health = downloader.mirror_probe.load_health_cache(root=folder)
                if mode == 'slow':
                    slow = health['127.0.0.1']
                    assert slow['demoted'] and slow['throughput_bps'] < 128*1024
                    assert any('速度过低' in text for _, text in notices)
                    assert 0 < reused < len(material) and elapsed < 4
                    downloader.mirror_probe.record_host_result(primary, ok=True, latency_ms=1, root=folder)
                    assert downloader.mirror_probe.demoted_last([primary, backup], root=folder) == [backup, primary]
                elif mode == 'drop':
                    assert 0 < reused < len(material)
                elif mode == 'corrupt':
                    assert reused == 0
                else:
                    assert len(material) < copied < 2 * len(material), 'A tainted prefix must trigger one clean retry'
                    continue
                print('MIRROR_METRIC ' + json.dumps({
                    'engine': 'python', 'scenario': mode, 'size': len(material), 'retained_bytes': reused,
                    'backup_bytes': copied, 'seconds': round(elapsed, 3), 'sha256': pin,
                    'demoted': health.get('127.0.0.1', {}).get('demoted', False),
                    'slow_bytes_per_second': health.get('127.0.0.1', {}).get('throughput_bps'),
                }), flush=True)

    def test_small_downloads(self):
        # Last/single route must tolerate slow throughput rather than aborting a user's only connection.
        from vwa.app import optional_components as opt_dl

        small_material = bytes(range(256)) * 64
        small_pin = hashlib.sha256(small_material).hexdigest()
        with serve(small_material) as (slow_port, slow_reqs), tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as temp:
            folder = Path(temp)
            only_slow = f'http://127.0.0.1:{slow_port}/slow'
            small_item = {'name': 'small.bin', 'bytes': len(small_material), 'sha256': small_pin, 'url': only_slow}
            res_parallel = downloader.download(
                small_item, folder / 'par', lambda *args: None, workers=2, segment_bytes=8192,
                routes=[only_slow], health_root=folder / 'h1',
                min_rate_bytes_per_sec=128 * 1024, slow_grace_seconds=.10, slow_window_seconds=.20,
            )
            assert res_parallel.read_bytes() == small_material
            health = downloader.mirror_probe.load_health_cache(root=folder / 'h1')['127.0.0.1']
            assert health['throughput_bps'] > 0 and not health.get('demoted')
            res_single = opt_dl.download(
                small_item, folder / 'single', lambda *args: None, workers=1, source='direct',
                min_rate_bytes_per_sec=128 * 1024, slow_grace_seconds=.10, slow_window_seconds=.20,
                health_root=folder / 'h2',
            )
            assert res_single.read_bytes() == small_material
            health = downloader.mirror_probe.load_health_cache(root=folder / 'h2')['127.0.0.1']
            assert health['throughput_bps'] > 0 and not health.get('demoted')

        # Single-connection stalled socket TimeoutError must demote host and switch to backup.
        with serve(small_material, '127.0.0.2') as (good_port, _good_reqs), tempfile.TemporaryDirectory(dir=APP / 'work', ignore_cleanup_errors=True) as temp:
            folder = Path(temp)
            stalled_url = 'http://127.0.0.1:9/stalled'
            good_url = f'http://127.0.0.2:{good_port}/good'
            stalled_item = {'name': 'stalled.bin', 'bytes': len(small_material), 'sha256': small_pin, 'url': stalled_url}
            real_open = opt_dl.direct_urlopen
            def stalling_opener(req, timeout=30):
                if '127.0.0.1:9' in req.full_url:
                    time.sleep(.25)
                    raise TimeoutError('stalled socket')
                return real_open(req, timeout=timeout)
            with patch.object(opt_dl, 'ranked_download_urls', return_value=[stalled_url, good_url]):
                res = opt_dl.download(
                    stalled_item, folder / 'dl', lambda *args: None, workers=1, source='AUTO',
                    opener=stalling_opener, min_rate_bytes_per_sec=128 * 1024,
                    slow_grace_seconds=.05, slow_window_seconds=.10, health_root=folder,
                )
            assert res.read_bytes() == small_material
            health = downloader.mirror_probe.load_health_cache(root=folder)
            assert health.get('127.0.0.1', {}).get('demoted') is True
        print('PASS: last-route slow tolerance and single-connection stalled-socket demotion')


if __name__ == '__main__':
    unittest.main()
