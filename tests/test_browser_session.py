"""Browser sign-in preserves the private API and the existing CLI auth boundary."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from patchtrial.operators import Operators, create_operator_file
from patchtrial.web import create_app


ORIGIN = "http://127.0.0.1:8765"
BROWSER = {"Sec-Fetch-Site": "same-origin"}
FORM = {**BROWSER, "Origin": ORIGIN}


class BrowserSessionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        path = self.root / "operators.json"
        self.password = create_operator_file(path, ("reviewer",))["reviewer"]
        console = self.root / "console"
        assets = console / "_next" / "static"
        assets.mkdir(parents=True)
        (console / "index.html").write_text("<!doctype html><title>PatchTrial</title>")
        (assets / "entry.js").write_text("/* public shell */")
        app = create_app(operators=Operators.load(path), console_dir=console, state_dir=self.root / "state")
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN))
        self.credentials = {"name": "reviewer", "password": self.password}

    def sign_in(self):
        response = self.client.post("/api/session", json=self.credentials, headers=FORM)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn("set-cookie", response.headers)
        token = response.json()["token"]
        self.assertNotEqual(token, self.password)
        return {**FORM, "Authorization": f"Bearer {token}"}

    def test_browser_sees_shell_while_private_api_stays_closed_and_cli_still_works(self):
        self.assertEqual(self.client.get("/").status_code, 401)
        self.assertEqual(self.client.get("/", headers=BROWSER).status_code, 200)
        self.assertEqual(self.client.get("/_next/static/entry.js", headers=BROWSER).status_code, 200)
        self.assertEqual(self.client.get("/api/session", headers=BROWSER).json(), {"required": True, "signed_in": False})
        for path in ("/api/cases", "/api/runs", "/api/team/runs"):
            denied = self.client.get(path, headers=BROWSER, auth=("reviewer", self.password))
            self.assertEqual(denied.status_code, 401)
            self.assertNotIn("www-authenticate", denied.headers)
        basic = self.client.get("/api/cases", auth=("reviewer", self.password))
        self.assertEqual(basic.status_code, 200)
        self.assertIn("www-authenticate", self.client.get("/api/cases").headers)

    def test_success_refresh_and_logout_revocation(self):
        auth = self.sign_in()
        self.assertEqual(self.client.get("/api/session", headers=auth).json(), {"required": True, "signed_in": True})
        self.assertEqual(self.client.get("/api/cases", headers=auth).status_code, 200)
        self.assertEqual(self.client.get("/api/runs", headers=auth).json(), {"runs": []})
        self.assertEqual(self.client.post("/api/session/logout", headers=auth).status_code, 204)
        self.assertEqual(self.client.get("/api/runs", headers=auth).status_code, 401)

    def test_wrong_credentials_and_cross_origin_posts_do_not_start_sessions(self):
        for credentials in ({"name": "nobody", "password": self.password}, {"name": "reviewer", "password": "a" * 64}):
            response = self.client.post("/api/session", headers=FORM, json=credentials)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.json(), {"detail": "Reviewer name or password is incorrect."})
            self.assertNotIn("www-authenticate", response.headers)
        for headers in (BROWSER, {**FORM, "Origin": "http://127.0.0.1:9000"}, {**FORM, "Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.client.post("/api/session", headers=headers, json=self.credentials).status_code, 403)
        self.assertEqual(self.client.post("/api/session", headers=FORM, data=self.credentials).status_code, 415)
        oversized = self.client.post("/api/session", headers={**FORM, "Content-Type": "application/json"}, content=" " * 2049)
        self.assertEqual(oversized.status_code, 413)

    def test_token_is_bound_to_origin_and_expires(self):
        with patch("patchtrial.browser_session.monotonic", return_value=100):
            auth = self.sign_in()
            self.assertEqual(self.client.get("http://localhost:8765/api/runs", headers=BROWSER | {
                "Authorization": auth["Authorization"],
            }).status_code, 401)
        with patch("patchtrial.browser_session.monotonic", return_value=100 + 4 * 60 * 60):
            self.assertEqual(self.client.get("/api/runs", headers=auth).status_code, 401)
