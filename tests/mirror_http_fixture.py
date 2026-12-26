"""Local HTTP range fixtures shared by the Python and C# downloader tests."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import socket
from socketserver import TCPServer
import threading
import time


class LoopbackServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer resolves the host name via reverse DNS even for numeric loopback IPs.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


@contextmanager
def serve(payload, host='127.0.0.1'):
    requests = []
    gate = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            mode = self.path.removeprefix('/')
            if mode not in ('slow', 'drop', 'dirty-drop', 'good', 'corrupt', 'plain', 'stall'):
                self.send_error(404)
                return
            match = re.fullmatch(r'bytes=(\d+)-(\d*)', self.headers.get('Range', ''))
            start = int(match[1]) if match else 0
            end = int(match[2]) if match and match[2] else len(payload) - 1
            if mode == 'plain':
                match, start, end = None, 0, len(payload) - 1
            with gate:
                requests.append((mode, start, end))
            self.send_response(206 if match else 200)
            if match:
                self.send_header('Content-Range', f'bytes {start}-{end}/{len(payload)}')
            self.send_header('Content-Length', str(end - start + 1))
            self.end_headers()
            data = payload[start:end + 1]
            try:
                if mode == 'stall':
                    time.sleep(36)
                elif mode == 'slow' and len(data) > 1:
                    self.wfile.write(data[:8192])
                    for offset in range(8192, len(data), 512):
                        time.sleep(.065)
                        self.wfile.write(data[offset:offset + 512])
                elif mode in ('drop', 'dirty-drop') and len(data) > 1:
                    prefix = data[:8192]
                    self.wfile.write(bytes(byte ^ 1 for byte in prefix) if mode == 'dirty-drop' else prefix)
                    self.connection.shutdown(socket.SHUT_WR)
                elif mode == 'corrupt':
                    self.wfile.write(bytes(byte ^ 1 for byte in data))
                else:
                    self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    server = LoopbackServer((host, 0), Handler)
    worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
    worker.start()
    try:
        yield server.server_port, requests
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


def backup_bytes(requests):
    return sum(end - start + 1 for mode, start, end in requests if mode == 'good' and end > 0)
