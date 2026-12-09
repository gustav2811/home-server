"""Seerr's webhook doorbell: only a correct secret on POST /seerr rings, and ringing only touches one file."""
import os
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import testenv  # noqa: E402,F401
import seerr_hook as h  # noqa: E402

SECRET = b"s" * 40


class Doorbell(unittest.TestCase):
    def setUp(self):
        self.spool = Path(tempfile.mkdtemp(prefix="hook-"))
        h.SPOOL = self.spool
        self.httpd = h.serve("127.0.0.1", 0, SECRET)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def post(self, path="/seerr", auth="Bearer " + SECRET.decode(), body=b'{"event":"x"}', headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = {"Content-Type": "application/json", **({"Authorization": auth} if auth else {}), **(headers or {})}
        conn.request("POST", path, body=body, headers=hdrs)
        status = conn.getresponse().status
        conn.close()
        return status

    def rung(self):
        return (self.spool / "kick").exists()

    def test_right_secret_rings(self):
        self.assertEqual(self.post(), 204)
        self.assertTrue(self.rung())
        self.assertEqual(sorted(p.name for p in self.spool.iterdir()), ["kick"])  # the payload is never stored

    def test_wrong_or_missing_secret_does_not_ring(self):
        for auth in (None, "Bearer nope", "Bearer " + SECRET.decode() + "x", SECRET.decode()):
            self.assertEqual(self.post(auth=auth), 401, auth)
        self.assertFalse(self.rung())

    def test_other_paths_and_methods(self):
        self.assertEqual(self.post(path="/"), 404)
        self.assertEqual(self.post(path="/seerr/../x"), 404)
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/seerr")
        self.assertEqual(conn.getresponse().status, 404)
        conn.close()
        self.assertFalse(self.rung())

    def test_oversized_body_refused(self):
        self.assertEqual(self.post(body=b"x" * (h.MAX_BODY + 1)), 413)
        self.assertFalse(self.rung())


if __name__ == "__main__":
    unittest.main()
