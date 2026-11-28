"""Exercise browser uploads through the HTTP handler without a network or tablet."""
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from receive import Handler, Inbox


class Connection:
    def __init__(self, request):
        self.request = io.BytesIO(request)
        self.response = bytearray()

    def makefile(self, *args):
        return self.request

    def sendall(self, data):
        self.response.extend(data)

    def settimeout(self, timeout):
        pass


class TabletDropTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        staging = self.folder / ".incoming"
        staging.mkdir()
        self.server = SimpleNamespace(inbox=Inbox(self.folder, staging), token="session",
                                      input_state=lambda: None, page=b"drop target")

    def post(self, path, body, offset=0, token="session", expected=200):
        headers = (f"POST {path} HTTP/1.1\r\nConnection: close\r\nContent-Length: {len(body)}\r\n"
                   f"X-Offset: {offset}\r\nX-EdgeShare-Session: {token}\r\n\r\n")
        conn = Connection(headers.encode() + body)
        Handler(conn, ("127.0.0.1", 1), self.server)
        head, data = conn.response.split(b"\r\n\r\n", 1)
        self.assertEqual(int(head.split()[1]), expected)
        if expected != 403:
            return json.loads(data)

    def start(self, name, size):
        reply = self.post("/start", json.dumps({"name": name, "size": size}).encode())
        self.assertEqual(reply["limit"], 65536)
        return reply["key"]

    def test_binary_and_collision(self):
        block = bytes(range(256)) * 256
        name = "Screenshot #4.png"
        (self.folder / name).write_bytes(b"original")
        key = self.start(name, len(block) + 3)
        self.post("/block/" + key, block)
        self.assertEqual(len(list(self.folder.glob("*.png"))), 1)
        reply = self.post("/block/" + key, b"end", len(block))
        self.assertEqual(reply["saved"], "Screenshot #4 (1).png")
        self.assertEqual((self.folder / reply["saved"]).read_bytes(), block + b"end")
        self.assertEqual((self.folder / name).read_bytes(), b"original")

    def test_empty_file_and_authorization(self):
        self.post("/start", b"{}", token="wrong", expected=403)
        key = self.start("empty.txt", 0)
        self.post("/block/" + key, b"")
        self.assertEqual((self.folder / "empty.txt").read_bytes(), b"")

    def test_partial_cancel_and_bad_offset(self):
        key = self.start("photo.png", 15)
        self.post("/block/" + key, b"test")
        self.post("/block/" + key, b"test", offset=3, expected=400)
        self.post("/cancel/" + key, b"")
        self.assertFalse((self.folder / "photo.png").exists())
        self.assertFalse(any((self.folder / ".incoming").iterdir()))
