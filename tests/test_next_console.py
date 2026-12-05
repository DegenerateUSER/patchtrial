"""The compiled Next console and local API share one narrowly scoped origin."""
import base64
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from patchtrial.web import create_app


CHUNK = "console.js"
BOOTSTRAP = 'self.__next_f = [[1,"PatchTrial"]];'


class NextConsoleTests(unittest.TestCase):
    def test_missing_next_build_does_not_break_the_operator_api(self):
        with TemporaryDirectory() as folder, TestClient(create_app(console_dir=Path(folder)), base_url="http://127.0.0.1:8765") as client:
            self.assertEqual(client.get("/").status_code, 503)
            self.assertIn("npm run build", client.get("/").json()["detail"])
            self.assertEqual(client.get("/api/cases").status_code, 200)
            self.assertEqual(client.get(f"/_next/static/chunks/{CHUNK}").status_code, 404)

    def test_compiled_next_page_serves_chunks_and_authorizes_only_its_bootstrap(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            chunks = root / "_next" / "static" / "chunks"
            chunks.mkdir(parents=True)
            (chunks / CHUNK).write_text("console.info('test fixture');", encoding="utf-8")
            (root / "index.html").write_text(f'<title>PatchTrial</title><script src="/_next/static/chunks/{CHUNK}"></script><script>{BOOTSTRAP}</script>', encoding="utf-8")
            (root / "internal.txt").write_text("not public", encoding="utf-8")
            with TestClient(create_app(console_dir=root), base_url="http://127.0.0.1:8765") as client:
                page = client.get("/")
                self.assertEqual(page.status_code, 200, page.text)
                self.assertIn(BOOTSTRAP, page.text)
                policy = page.headers["content-security-policy"]
                encoded = base64.b64encode(hashlib.sha256(BOOTSTRAP.encode()).digest()).decode()
                self.assertIn(f"script-src 'self' 'sha256-{encoded}'", policy)
                self.assertNotIn("unsafe-inline", policy)
                self.assertIn("frame-ancestors 'none'", policy)
                self.assertNotIn("sha256-", client.get("/api/cases").headers["content-security-policy"])
                asset = client.get(f"/_next/static/chunks/{CHUNK}")
                self.assertEqual(asset.status_code, 200)
                self.assertEqual(asset.headers["x-content-type-options"], "nosniff")
                self.assertEqual(client.get("/internal.txt").status_code, 404)
                self.assertEqual(client.get("/_next/static/%2E%2E/%2E%2E/internal.txt").status_code, 404)


if __name__ == "__main__":
    unittest.main()
