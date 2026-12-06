"""Fixed protocols inside the private Linux worker, never a general command gateway."""
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import re
import runpy
import socket
import subprocess
import sys
from threading import Thread
from urllib.parse import urlsplit


NODE = Path('/opt/patchtrial/pr-vendor/runtime/bin/node')
ABI = NODE.parent.parent / 'abi'
CLI = Path('/opt/patchtrial/pr-vendor/synapse/node_modules/@2ndbrainlabs-ai/synapse-cli/dist/index.js')
CLI_SHA = '014b8c37745748d42ee1c69d9d5bf51edfe702f26b81e5e0a9942570fe00c9ba'
ENTRYPOINT = '/work/synapse_auto_server.py'
SOCKET = '/bridge/socket'
ORIGIN = '127.0.0.1:19764'
OPERATIONS = {
    'datasette-1980': ('patchtrial-datasette-1980', 'POST /replay/{probe}', '/replay/sort-menu'),
    'kanboard-5376': ('patchtrial-kanboard-move', 'POST /kanboard/tasks/{task_id}/move/{column_id}/capture-estimate',
                      '/kanboard/tasks/1/move/2/capture-estimate'),
}


def generate(case):
    if sha256(CLI.read_bytes()).hexdigest() != CLI_SHA:
        raise RuntimeError('Official Synapse CLI bytes differ from the review pin')
    # The pinned loader/library directory is scoped to this Node invocation.
    # The Python worker and the replay app keep their image-provided libraries.
    args = [str(ABI / 'ld-linux-aarch64.so.1'), '--library-path', str(ABI), str(NODE), str(CLI)]
    if subprocess.check_output([*args, '--version'], timeout=5).strip() != b'0.1.9':
        raise RuntimeError('Unexpected Synapse version')
    name, selector, _ = OPERATIONS[case]
    subprocess.run([*args, 'build', '--auto', '--local', '--provider', 'ollama',
                    '--llm-base-url', 'http://127.0.0.1:1', '--server-name', name,
                    '--discover', '--endpoints', selector], check=True, timeout=22, stdin=subprocess.DEVNULL)


class BridgeConnection(HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCKET)


def proxy_handler(path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            if (self.path != path or self.headers.get_all('Host') != [ORIGIN] or
                    self.headers.get_all('Content-Length', []) not in ([], ['0']) or
                    any(self.headers.get_all(key) for key in ('Transfer-Encoding', 'Expect', 'Origin'))):
                self.send_error(404)
                return
            connection = BridgeConnection(ORIGIN, timeout=56)
            try:
                connection.request('POST', path)
                with connection.getresponse() as response:
                    status, data = response.status, response.read(65_537)
                if len(data) > 65_536 or status not in (200, 409, 502):
                    self.send_error(502)
                    return
            except (OSError, ValueError):
                self.send_error(502)
                return
            finally:
                connection.close()
            if status != 200:
                self.send_error(status)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return Handler


def serve(case, endpoint):
    if endpoint is None:
        runpy.run_path(ENTRYPOINT, run_name='__main__')
        return
    parts = urlsplit(endpoint)
    if (parts.scheme != 'http' or parts.netloc != ORIGIN or parts.query or parts.fragment or
            not re.fullmatch(r'/v1/[a-f0-9]{48}', parts.path)):
        raise ValueError('Unknown private bridge')
    os.environ['ENDPOINT_BASE_URL'] = endpoint
    path = parts.path + OPERATIONS[case][2]
    with HTTPServer(('127.0.0.1', 19764), proxy_handler(path)) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        thread.start()
        try:
            runpy.run_path(ENTRYPOINT, run_name='__main__')
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    if len(sys.argv) not in (3, 4) or sys.argv[2] not in OPERATIONS:
        raise SystemExit('Expected one reviewed worker operation')
    mode, case, *args = sys.argv[1:]
    if mode == 'generate' and not args:
        generate(case)
    elif mode == 'serve':
        sys.argv[:] = [ENTRYPOINT]
        serve(case, args[0] if args else None)
    else:
        raise SystemExit('Unsupported worker operation')
