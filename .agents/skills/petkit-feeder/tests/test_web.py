#!/usr/bin/env python3
"""Offline integration tests for the beginner-friendly local web panel."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from test_petkit_feeder import (
    DEVICE_ID,
    PASSWORD,
    PASSWORD_MD5,
    USERNAME,
    FakePetkit,
    Handler,
)


SKILL_ROOT = Path(__file__).resolve().parents[1]
WEB_SERVER = SKILL_ROOT / "web" / "server.py"
SPEC = importlib.util.spec_from_file_location("petkit_feeder_web_tests", WEB_SERVER)
web = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(web)


class WebUITests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakePetkit()
        self.api_server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.api_server.fake = self.fake  # type: ignore[attr-defined]
        self.api_thread = threading.Thread(
            target=self.api_server.serve_forever, daemon=True
        )
        self.api_thread.start()

        self.temp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.temp.name) / "state"
        self.env_backup = os.environ.copy()
        os.environ["PETKIT_FEEDER_STATE_DIR"] = str(self.state_dir)
        os.environ["PETKIT_FEEDER_BASE_URL"] = (
            f"http://127.0.0.1:{self.api_server.server_port}/6/"
        )
        os.environ["PETKIT_TIMEZONE"] = "Asia/Shanghai"

        self.web_server = web.create_server("127.0.0.1", 0)
        self.web_thread = threading.Thread(
            target=self.web_server.serve_forever, daemon=True
        )
        self.web_thread.start()
        self.base_url = f"http://127.0.0.1:{self.web_server.server_port}"
        self.app_token = self.web_server.app_token

    def tearDown(self) -> None:
        for server, thread in (
            (self.web_server, self.web_thread),
            (self.api_server, self.api_thread),
        ):
            if thread.is_alive():
                server.shutdown()
            server.server_close()
            if thread.is_alive():
                thread.join(timeout=5)
        os.environ.clear()
        os.environ.update(self.env_backup)
        self.temp.cleanup()

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        token: bool = True,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any] | None, bytes, dict[str, str]]:
        request_headers: dict[str, str] = {}
        if token:
            request_headers["X-App-Token"] = self.app_token
        if headers:
            request_headers.update(headers)
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=request_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                status = response.status
                raw = response.read()
                response_headers = {
                    key.lower(): value for key, value in response.headers.items()
                }
        except urllib.error.HTTPError as error:
            status = error.code
            raw = error.read()
            response_headers = {
                key.lower(): value for key, value in error.headers.items()
            }
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            parsed = None
        return status, parsed, raw, response_headers

    def login(self) -> dict[str, Any]:
        status, payload, _, _ = self.request(
            "POST",
            "/api/login",
            {"username": USERNAME, "password": PASSWORD},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload and payload["ok"])
        return payload

    def state(self) -> dict[str, Any]:
        return json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))

    def requests_to(self, endpoint: str) -> list[dict[str, Any]]:
        return [req for req in self.fake.requests if req["path"] == f"/6/{endpoint}"]

    def test_index_and_assets_are_served_with_security_headers(self) -> None:
        status, payload, raw, headers = self.request("GET", "/", token=False)
        self.assertEqual(status, 200)
        self.assertIsNone(payload)
        html = raw.decode("utf-8")
        self.assertIn(self.app_token, html)
        self.assertNotIn("__APP_TOKEN__", html)
        self.assertIn("登录并连接喂食机", html)
        self.assertIn("保存定时计划", html)
        self.assertIn("现在出粮", html)
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertIn("frame-ancestors 'none'", headers.get("content-security-policy", ""))
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        for path, content_type in (
            ("/app.js", "text/javascript"),
            ("/style.css", "text/css"),
            ("/favicon.svg", "image/svg+xml"),
        ):
            status, _, asset, asset_headers = self.request("GET", path, token=False)
            self.assertEqual(status, 200, path)
            self.assertTrue(asset)
            self.assertIn(content_type, asset_headers.get("content-type", ""))
        js = self.request("GET", "/app.js", token=False)[2].decode("utf-8")
        self.assertNotIn("localStorage", js)
        self.assertNotIn("http://", js)
        self.assertNotIn("https://", js)

    def test_api_token_and_origin_are_required(self) -> None:
        status, payload, _, _ = self.request("GET", "/api/overview", token=False)
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "forbidden")
        status, payload, _, _ = self.request(
            "GET", "/api/overview", token=False, headers={"X-App-Token": "wrong"}
        )
        self.assertEqual(status, 403)
        status, payload, _, _ = self.request(
            "POST",
            "/api/login",
            {"username": USERNAME, "password": PASSWORD},
            headers={"Origin": "http://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.fake.requests, [])
        same_origin = f"http://127.0.0.1:{self.web_server.server_port}"
        status, payload, _, _ = self.request(
            "GET", "/api/overview", headers={"Origin": same_origin}
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"], "auth_required")

    def test_overview_without_login_prompts_but_makes_no_cloud_call(self) -> None:
        status, payload, _, _ = self.request("GET", "/api/overview")
        self.assertEqual(status, 401)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["authRequired"])
        self.assertEqual(payload["error"], "auth_required")
        self.assertIn("请输入 P*KIT 账号和密码", payload["message"])
        self.assertEqual(self.fake.requests, [])

    def test_login_overview_and_state_never_expose_password_or_token(self) -> None:
        status, payload, _, _ = self.request(
            "POST",
            "/api/login",
            {"username": USERNAME, "password": "wrong-password"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"], "auth_failed")
        self.assertFalse((self.state_dir / "state.json").exists())

        login_payload = self.login()
        encoded = json.dumps(login_payload, ensure_ascii=False)
        self.assertNotIn(PASSWORD, encoded)
        self.assertNotIn(PASSWORD_MD5, encoded)
        self.assertNotIn(self.fake.token, encoded)
        state_path = self.state_dir / "state.json"
        self.assertEqual(stat.S_IMODE(state_path.stat().st_mode), 0o600)
        raw_state = state_path.read_text(encoding="utf-8")
        self.assertNotIn(PASSWORD, raw_state)
        self.assertNotIn(PASSWORD_MD5, raw_state)
        login_request = self.requests_to("user/login")[-1]
        self.assertEqual(login_request["form"]["password"], PASSWORD_MD5)
        self.assertEqual(self.state()["session"]["token"], self.fake.token)

        status, overview, _, _ = self.request("GET", "/api/overview")
        self.assertEqual(status, 200)
        self.assertTrue(overview["ok"])
        self.assertEqual(
            overview["devices"], [{"id": DEVICE_ID, "name": "年糕", "type": "D4"}]
        )
        self.assertEqual(overview["plan"]["device"]["id"], DEVICE_ID)
        self.assertEqual(overview["plan"]["device"]["factor"], 10)
        self.assertEqual(len(overview["plan"]["days"]), 7)
        self.assertEqual(
            overview["plan"]["days"][0]["meals"],
            [{"time": "09:00", "seconds": 32400, "portions": 1, "grams": 10, "id": 32400}],
        )
        self.assertIn("09:00", overview["plan"]["summary"])
        self.assertIn("18:00", overview["plan"]["summary"])
        self.assertEqual(overview["plan"]["pausedDays"], [])
        self.assertEqual(overview["plan"]["pausedNote"], "")
        self.assertNotIn(self.fake.token, json.dumps(overview))

    def test_plan_save_replaces_selected_days_and_reports_updated_plan(self) -> None:
        self.login()
        status, payload, _, _ = self.request(
            "POST",
            "/api/plan/save",
            {
                "device_id": DEVICE_ID,
                "days": "workdays",
                "meals": [
                    {"time": "07:30", "portions": 2},
                    {"time": "19:00", "portions": 1},
                ],
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["changedDays"], [2, 3, 4, 5, 6])
        self.assertIn("07:30", payload["message"])
        self.assertIn("19:00", payload["message"])
        plan = payload["plan"]
        self.assertEqual(plan["device"]["name"], "年糕")
        self.assertEqual(plan["device"]["factor"], 10)
        self.assertEqual(len(plan["days"]), 7)
        self.assertIn("07:30 × 2 份（20g）", plan["summary"])
        self.assertEqual(plan["pausedDays"], [])

        days = {int(day["repeats"]): day for day in self.fake.days}
        for weekday in range(2, 7):
            self.assertEqual(
                [(item["time"], item["amount"]) for item in days[weekday]["items"]],
                [(7 * 3600 + 1800, 20), (19 * 3600, 10)],
            )
        self.assertEqual(
            days[1]["items"][0]["time"], 9 * 3600
        )
        self.assertEqual(days[7]["items"][0]["time"], 8 * 3600)
        self.assertEqual(len(self.requests_to("d4/saveFeed")), 1)
        self.assertEqual(len(self.requests_to("d4/feed")), 2)
        saved = json.loads(
            self.requests_to("d4/saveFeed")[-1]["form"]["feedDailyList"]
        )
        self.assertEqual(len(saved), 7)
        self.assertEqual(saved[1]["items"][0]["deviceId"], DEVICE_ID)
        self.assertEqual(saved[1]["items"][0]["id"], 7 * 3600 + 1800)

    def test_plan_save_with_no_meals_clears_only_selected_days(self) -> None:
        self.login()
        status, payload, _, _ = self.request(
            "POST",
            "/api/plan/save",
            {"device_id": DEVICE_ID, "days": "weekends", "meals": []},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["changedDays"], [1, 7])
        days = {int(day["repeats"]): day for day in self.fake.days}
        self.assertEqual(days[1]["items"], [])
        self.assertEqual(days[7]["items"], [])
        self.assertEqual(len(days[2]["items"]), 2)
        self.assertEqual(len(self.requests_to("d4/saveFeed")), 1)

    def test_invalid_plan_input_returns_errors_without_saving(self) -> None:
        self.login()
        before = copy.deepcopy(self.fake.days)
        invalid_meals = [
            [{"time": "25:00", "portions": 1}],
            [{"time": "08:00", "portions": 6}],
            [{"time": "08:00", "portions": 1.5}],
            [{"time": "", "portions": 1}],
            [{"time": "08:00", "portions": 1}, {"time": "08:00", "portions": 2}],
        ]
        for meals in invalid_meals:
            with self.subTest(meals=meals):
                status, payload, _, _ = self.request(
                    "POST",
                    "/api/plan/save",
                    {"device_id": DEVICE_ID, "days": "daily", "meals": meals},
                )
                self.assertIn(status, (400, 502))
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["error"], "usage_error")
        self.assertEqual(self.requests_to("d4/saveFeed"), [])
        self.assertEqual(self.fake.days, before)

    def test_feed_now_needs_confirmation_and_never_changes_plan(self) -> None:
        self.login()
        before = copy.deepcopy(self.fake.days)
        status, payload, _, _ = self.request(
            "POST",
            "/api/feed-now",
            {"device_id": DEVICE_ID, "portions": 1},
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "usage_error")
        self.assertEqual(self.requests_to("d4/saveDailyFeed"), [])

        status, payload, _, _ = self.request(
            "POST",
            "/api/feed-now",
            {"device_id": DEVICE_ID, "portions": 1, "confirm": True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "feed_now")
        self.assertEqual(payload["portions"], 1)
        self.assertEqual(payload["grams"], 10)
        self.assertIn("1 份（10g）", payload["message"])
        self.assertIn("不会修改定时计划", payload["message"])
        request = self.requests_to("d4/saveDailyFeed")[-1]
        self.assertEqual(request["form"]["amount"], "10")
        self.assertEqual(request["form"]["time"], "-1")
        self.assertEqual(request["form"]["deviceId"], str(DEVICE_ID))
        self.assertEqual(self.fake.days, before)
        self.assertEqual(self.requests_to("d4/saveFeed"), [])

    def test_expired_session_prompts_login_then_save_can_be_retried(self) -> None:
        self.login()
        old_token = self.fake.token
        self.fake.expired_token = old_token
        self.fake.refresh_fails = True
        status, payload, _, _ = self.request(
            "POST",
            "/api/plan/save",
            {
                "device_id": DEVICE_ID,
                "days": "daily",
                "meals": [{"time": "08:00", "portions": 1}],
            },
        )
        self.assertEqual(status, 401)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["authRequired"])
        self.assertEqual(payload["error"], "auth_required")
        self.assertIsNone(self.state()["session"])
        self.assertNotIn(old_token, json.dumps(payload))
        self.assertEqual(self.requests_to("d4/saveFeed"), [])

        self.fake.expired_token = None
        self.fake.refresh_fails = False
        self.login()
        status, payload, _, _ = self.request(
            "POST",
            "/api/plan/save",
            {
                "device_id": DEVICE_ID,
                "days": "daily",
                "meals": [{"time": "08:00", "portions": 1}],
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["changedDays"], [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(len(self.requests_to("d4/saveFeed")), 1)

    def test_logout_clears_local_session_and_returns_to_login_state(self) -> None:
        self.login()
        status, payload, _, _ = self.request("POST", "/api/logout", {})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertIn("退出", payload["message"])
        self.assertIsNone(self.state()["session"])
        status, overview, _, _ = self.request("GET", "/api/overview")
        self.assertEqual(status, 401)
        self.assertEqual(overview["error"], "auth_required")
        self.assertEqual(self.fake.requests[-1]["path"], "/6/user/login")


if __name__ == "__main__":
    unittest.main()
