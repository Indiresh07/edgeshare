"""Tablet browser drop target, available over the selected ADB connection."""
import json
import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import shlex
import tempfile
import threading
import time

from transfer import _adb, _next_block_size


class Inbox:
    def __init__(self, folder, staging):
        self.folder = folder
        self.staging = staging
        self.pending = {}
        self.lock = threading.Lock()

    def start(self, name, total):
        if not isinstance(name, str) or type(total) is not int or total < 0:
            raise ValueError("Invalid file details")
        name = re.sub(r'[\x00-\x1f\x7f/\\]', '_', name).strip(' .')
        if not name or len(os.fsencode(name)) > 255:
            raise ValueError("Unsupported filename")
        key = secrets.token_hex(16)
        with self.lock:
            (self.staging / key).touch(mode=0o600, exist_ok=False)
            self.pending[key] = (name, total)
        return key

    def append(self, key, offset, data):
        with self.lock:
            name, total = self.pending[key]
            part = self.staging / key
            if offset != part.stat().st_size or offset + len(data) > total:
                raise ValueError("Unexpected file offset")
            with part.open("ab") as out:
                out.write(data)
            if offset + len(data) < total:
                return None
            base, ext = os.path.splitext(name)
            candidate = self.folder / name
            index = 0
            while True:
                try:
                    os.link(part, candidate)
                    break
                except FileExistsError:
                    index += 1
                    suffix = f" ({index}){ext}"
                    # Fit the collision suffix inside the filesystem's name limit.
                    while base and len(os.fsencode(base + suffix)) > 255:
                        base = base[:-1]
                    candidate = self.folder / (base + suffix)
            part.unlink()
            del self.pending[key]
            return candidate.name

    def discard(self, key):
        with self.lock:
            if self.pending.pop(key, None) is not None:
                (self.staging / key).unlink(missing_ok=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 10

    def log_message(self, *args):
        pass

    def reply(self, code, body, mime="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self.reply(200, self.server.page, "text/html; charset=utf-8")
        else:
            self.send_error(404)

    def do_POST(self):
        token = self.headers.get("X-EdgeShare-Session", "")
        if not secrets.compare_digest(token.encode(), self.server.token.encode()):
            self.send_error(403)
            return
        try:
            length = int(self.headers.get("Content-Length", "-1"))
            if not 0 <= length <= 65536:
                raise ValueError("Invalid block size")
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError("Incomplete request")
            inbox = self.server.inbox
            if self.path == "/start":
                meta = json.loads(data)
                key = inbox.start(meta["name"], meta["size"])
                response = {"key": key}
            elif re.fullmatch(r"/cancel/[0-9a-f]{32}", self.path):
                inbox.discard(self.path.split("/")[-1])
                response = {}
            elif re.fullmatch(r"/block/[0-9a-f]{32}", self.path):
                key = self.path.split("/")[-1]
                name = inbox.append(key, int(self.headers["X-Offset"]), data)
                response = {"saved": name}
                if name:
                    print(f"edgeshare: received {str(inbox.folder / name)!r}", flush=True)
            else:
                self.send_error(404)
                return
            if "key" in response or response.get("saved", False) is None:
                response["limit"] = _next_block_size(self.server.input_state, time.monotonic())
        except (KeyError, ValueError, TypeError, OSError) as error:
            self.close_connection = True
            self.reply(400, json.dumps({"error": str(error)}).encode())
            return
        self.reply(200, json.dumps(response).encode())


@contextmanager
def receive_from_tablet(serial, input_state):
    folder = Path.home() / "Downloads" / "EdgeShare"
    folder.mkdir(parents=True, exist_ok=True)
    page = Path(__file__).with_name("receive.html").read_bytes()
    with tempfile.TemporaryDirectory(prefix=".incoming-", dir=folder) as staging:
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.daemon_threads = False
            server.inbox = Inbox(folder, Path(staging))
            server.token = secrets.token_urlsafe(32)
            server.page = page
            server.input_state = input_state
            port = int(_adb(serial, "reverse", "tcp:0", f"tcp:{server.server_port}").strip())
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                url = f"http://127.0.0.1:{port}/#{server.token}"
                result = _adb(serial, "shell", shlex.join(["am", "start", "-a",
                              "android.intent.action.VIEW", "-d", url]))
                if "Error:" in result:
                    raise OSError("Android could not open the browser drop target")
                print(f"edgeshare: tablet drop target open. Receiving into {folder}", flush=True)
                yield
            finally:
                server.shutdown()
                worker.join()
                try:
                    _adb(serial, "reverse", "--remove", f"tcp:{port}")
                except OSError:
                    pass
