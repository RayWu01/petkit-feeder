#!/usr/bin/env python3
"""Offline end-to-end tests for the PetKit D4 skill.

The mock server implements the same form/query contracts as the real API, so
the tests exercise the CLI as a subprocess without touching a real feeder.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_ROOT / "scripts" / "petkit_feeder.py"
SPEC = importlib.util.spec_from_file_location("petkit_feeder_under_test", SCRIPT)
pf = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(pf)

USERNAME = "user@example.com"
PASSWORD = "secret-password"
PASSWORD_MD5 = hashlib.md5(PASSWORD.encode("utf-8")).hexdigest()
DEVICE_ID = 123456
DEVICE_TYPE_ID = 11
FACTOR = 10


def make_day(weekday: int, meals: list[tuple[int, int]], suspended: int = 0) -> dict[str, Any]:
    items = [
        {
            "amount": grams,
            "amount1": 0,
            "amount2": 0,
            "deviceId": DEVICE_ID,
            "deviceType": DEVICE_TYPE_ID,
            "id": seconds,
            "name": "",
            "petAmount": [],
            "time": seconds,
        }
        for seconds, grams in sorted(meals)
    ]
    return {
        "count": len(items),
        "items": items,
        "repeats": str(weekday),
        "suspended": suspended,
        "totalAmount": sum(item["amount"] for item in items),
        "totalAmount1": 0,
        "totalAmount2": 0,
    }


def initial_plan() -> list[dict[str, Any]]:
    return [
        make_day(1, [(9 * 3600, 10)]),
        make_day(2, [(8 * 3600, 10), (18 * 3600, 20)]),
        make_day(3, [(8 * 3600, 10), (18 * 3600, 20)]),
        make_day(4, [(8 * 3600, 10), (18 * 3600, 20)]),
        make_day(5, [(8 * 3600, 10), (18 * 3600, 20)]),
        make_day(6, [(8 * 3600, 10), (18 * 3600, 20)]),
        make_day(7, [(8 * 3600, 10)]),
    ]


class FakePetkit:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.days = initial_plan()
        self.token = ""
        self.client = ""
        self.expired_token: str | None = None
        self.refresh_fails = False
        self.drop_manual = False
        self.login_sequence = 0
        self.refresh_sequence = 0

    def next_login_token(self) -> str:
        self.login_sequence += 1
        return f"tok-login-{self.login_sequence}-secret"

    def next_refresh_token(self) -> str:
        self.refresh_sequence += 1
        return f"tok-refresh-{self.refresh_sequence}-secret"


class Handler(BaseHTTPRequestHandler):
    server_version = "FakePetkit/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    @property
    def fake(self) -> FakePetkit:
        return self.server.fake  # type: ignore[attr-defined]

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, msg: str, status: int = 200) -> None:
        self._send_json(status, {"error": {"code": code, "msg": msg}})

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def _handle(self, method: str) -> None:
        parsed = urlsplit(self.path)
        query = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
        raw_body = self._read_body()
        form = {
            key: values[-1]
            for key, values in parse_qs(
                raw_body.decode("utf-8"), keep_blank_values=True
            ).items()
        }
        headers = {key.lower(): value for key, value in self.headers.items()}
        request = {
            "method": method,
            "path": parsed.path,
            "query": query,
            "form": form,
            "headers": headers,
        }
        with self.fake.lock:
            self.fake.requests.append(request)
            try:
                self._dispatch(method, parsed.path, query, form, headers)
            except Exception as exc:  # Keep mock failures visible to the test.
                self._error(999, f"mock failure: {type(exc).__name__}: {exc}", 500)

    def _dispatch(
        self,
        method: str,
        path: str,
        query: dict[str, str],
        form: dict[str, str],
        headers: dict[str, str],
    ) -> None:
        fake = self.fake
        prefix = "/6/"
        if not path.startswith(prefix):
            self._error(404, "not found", 404)
            return
        endpoint = path[len(prefix) :]

        if endpoint == "user/login":
            if method != "POST":
                self._error(405, "method not allowed", 405)
                return
            if form.get("username") != USERNAME or form.get("password") != PASSWORD_MD5:
                self._error(122, "账号或密码错误")
                return
            fake.token = fake.next_login_token()
            fake.client = headers.get("x-client", "")
            self._send_json(
                200,
                {
                    "result": {
                        "user": {"id": "1132564", "nick": "测试用户"},
                        "session": {
                            "id": fake.token,
                            "userId": "1132564",
                            "expiresIn": 129600,
                            "platform": "android",
                            "createdAt": "2027-01-01T09:14:23.600+0000",
                            "xclient": fake.client,
                        },
                    }
                },
            )
            return

        session = headers.get("f-session", "")
        if endpoint != "user/refreshsession":
            if (
                not session
                or session != fake.token
                or headers.get("x-session") != session
                or headers.get("x-client") != fake.client
                or fake.expired_token == session
            ):
                self._error(5, "登录状态已过期")
                return

        if endpoint == "user/refreshsession":
            if method != "POST":
                self._error(405, "method not allowed", 405)
                return
            if (
                fake.refresh_fails
                or not session
                or session != fake.token
                or headers.get("x-session") != session
                or headers.get("x-client") != fake.client
            ):
                self._error(5, "登录状态已过期")
                return
            fake.token = fake.next_refresh_token()
            self._send_json(
                200,
                {
                    "result": {
                        "session": {
                            "id": fake.token,
                            "userId": "1132564",
                            "expiresIn": 129600,
                            "platform": "android",
                            "createdAt": "2027-01-01T10:14:23.600+0000",
                            "xclient": fake.client,
                        }
                    }
                },
            )
            return

        if endpoint == "group/family/list":
            self._send_json(
                200,
                {
                    "result": [
                        {
                            "groupId": 1132564,
                            "name": "测试家庭",
                            "deviceList": [
                                {
                                    "deviceId": DEVICE_ID,
                                    "deviceType": "D4",
                                    "deviceName": "年糕",
                                    "type": DEVICE_TYPE_ID,
                                },
                                {
                                    "deviceId": 999001,
                                    "deviceType": "T4",
                                    "deviceName": "猫砂盆",
                                    "type": 15,
                                },
                            ],
                        }
                    ]
                },
            )
            return

        if endpoint == "d4/device_detail":
            if form.get("id") != str(DEVICE_ID):
                self._error(703, "设备不存在")
                return
            self._send_json(
                200,
                {
                    "result": {
                        "id": DEVICE_ID,
                        "name": "年糕",
                        "mac": "SECRET-MAC",
                        "sn": "SECRET-SN",
                        "secret": "SECRET-DEVICE-KEY",
                        "timezone": 8.0,
                        "locale": "Asia/Shanghai",
                        "settings": {"factor": FACTOR},
                        "state": {"overall": 1, "food": 1, "feeding": 0},
                    }
                },
            )
            return

        if endpoint == "d4/feed":
            if query.get("deviceId") != str(DEVICE_ID):
                self._error(703, "设备不存在")
                return
            self._send_json(
                200,
                {
                    "result": {
                        "feedDailyList": copy.deepcopy(fake.days),
                        "isExecuted": 1,
                        "userId": "1132564",
                    }
                },
            )
            return

        if endpoint == "d4/saveFeed":
            if form.get("deviceId") != str(DEVICE_ID):
                self._error(703, "设备不存在")
                return
            days = json.loads(form["feedDailyList"])
            if not isinstance(days, list) or len(days) != 7:
                self._error(100, "feedDailyList 应为 7 天")
                return
            fake.days = copy.deepcopy(days)
            self._send_json(200, {"result": True})
            return

        if endpoint == "d4/saveDailyFeed":
            if form.get("deviceId") != str(DEVICE_ID):
                self._error(703, "设备不存在")
                return
            if fake.drop_manual:
                # Simulate a dropped connection after the request was received.
                # The client must not resend a physical dispensing command.
                self.close_connection = True
                self.connection.close()
                return
            self._send_json(
                200,
                {
                    "result": {
                        "id": "r62770-1",
                        "time": 62770,
                        "amount": int(form["amount"]),
                        "src": 3,
                        "status": 0,
                        "isExecuted": 1,
                    }
                },
            )
            return

        self._error(404, f"unknown endpoint {endpoint}", 404)


class PetkitFeederTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakePetkit()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.fake = self.fake  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.temp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.temp.name) / "state"
        self.env = os.environ.copy()
        self.env.update(
            {
                "PETKIT_FEEDER_STATE_DIR": str(self.state_dir),
                "PETKIT_FEEDER_BASE_URL": f"http://127.0.0.1:{self.server.server_port}/6/",
                "PETKIT_TIMEZONE": "Asia/Shanghai",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )

    def tearDown(self) -> None:
        if self.thread.is_alive():
            self.server.shutdown()
        self.server.server_close()
        if self.thread.is_alive():
            self.thread.join(timeout=5)
        self.temp.cleanup()

    def run_cli(self, *args: str, stdin: str | None = None) -> tuple[int, dict[str, Any], str]:
        completed = subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            input=stdin,
            text=True,
            capture_output=True,
            env=self.env,
            timeout=20,
            cwd=tempfile.gettempdir(),
        )
        try:
            payload = json.loads(completed.stdout)
        except ValueError as exc:
            self.fail(
                f"CLI did not emit JSON (exit {completed.returncode}): "
                f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
            )
            raise exc
        return completed.returncode, payload, completed.stdout + completed.stderr

    def login(self) -> dict[str, Any]:
        code, payload, output = self.run_cli(
            "login",
            "--username",
            USERNAME,
            "--password-stdin",
            stdin=PASSWORD + "\n",
        )
        self.assertEqual(code, 0, output)
        self.assertTrue(payload["ok"])
        return payload

    def state(self) -> dict[str, Any]:
        return json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))

    def write_state(self, state: dict[str, Any]) -> None:
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        path = self.state_dir / "state.json"
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.chmod(path, 0o600)

    def requests_to(self, endpoint: str) -> list[dict[str, Any]]:
        return [req for req in self.fake.requests if req["path"] == f"/6/{endpoint}"]

    def test_login_success_state_permissions_and_no_secret_output(self) -> None:
        payload = self.login()
        self.assertNotIn("tok-login", json.dumps(payload))
        self.assertNotIn(PASSWORD, json.dumps(payload))
        self.assertNotIn(PASSWORD_MD5, json.dumps(payload))
        login_requests = self.requests_to("user/login")
        self.assertEqual(len(login_requests), 1)
        form = login_requests[0]["form"]
        self.assertEqual(form["username"], USERNAME)
        self.assertEqual(form["password"], PASSWORD_MD5)
        self.assertEqual(form["region"], "cn")
        self.assertEqual(form["encrypt"], "1")
        self.assertEqual(form["oldVersion"], pf.API_VERSION)
        self.assertIn("timezoneId", form["client"])
        self.assertIn("Asia/Shanghai", form["client"])
        self.assertIn("8.0", form["client"])
        state_path = self.state_dir / "state.json"
        self.assertEqual(stat.S_IMODE(state_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.state_dir.stat().st_mode), 0o700)
        state = self.state()
        self.assertEqual(state["session"]["token"], self.fake.token)
        self.assertEqual(state["username"], USERNAME)
        self.assertEqual(state["timezone"], "Asia/Shanghai")
        raw_state = state_path.read_text(encoding="utf-8")
        self.assertNotIn(PASSWORD, raw_state)
        self.assertNotIn(PASSWORD_MD5, raw_state)
        self.assertFalse((self.state_dir / "state.json.tmp").exists())

    def test_login_failure_prompts_again_and_does_not_save_password(self) -> None:
        code, payload, output = self.run_cli(
            "login",
            "--username",
            USERNAME,
            "--password-stdin",
            stdin="wrong-password\n",
        )
        self.assertEqual(code, pf.EXIT_AUTH_FAILED, output)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "auth_failed")
        self.assertIn("重新输入", payload["message"])
        self.assertFalse((self.state_dir / "state.json").exists())
        self.assertNotIn("wrong-password", output)

    def test_login_recovers_a_corrupt_state_file(self) -> None:
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        (self.state_dir / "state.json").write_text("{broken json", encoding="utf-8")
        code, payload, output = self.run_cli("plan", "show")
        self.assertEqual(code, pf.EXIT_ERROR, output)
        self.assertEqual(payload["error"], "state_error")

        self.login()
        code, payload, output = self.run_cli("devices")
        self.assertEqual(code, 0, output)
        self.assertTrue(payload["ok"])

    def test_devices_lists_d4_and_sends_required_headers(self) -> None:
        self.login()
        code, payload, output = self.run_cli("devices")
        self.assertEqual(code, 0, output)
        self.assertEqual(
            payload["devices"], [{"id": DEVICE_ID, "name": "年糕", "type": "D4"}]
        )
        request = self.requests_to("group/family/list")[-1]
        self.assertEqual(request["method"], "GET")
        self.assertEqual(request["headers"]["f-session"], self.fake.token)
        self.assertEqual(request["headers"]["x-session"], self.fake.token)
        self.assertEqual(request["headers"]["x-timezoneid"], "Asia/Shanghai")
        self.assertEqual(request["headers"]["x-timezone"], "8.0")
        self.assertEqual(request["headers"]["x-api-version"], pf.API_VERSION)
        self.assertNotIn(self.fake.token, output)

    def test_plan_show_maps_weekdays_portions_and_hides_device_secrets(self) -> None:
        self.login()
        code, payload, output = self.run_cli("plan", "show")
        self.assertEqual(code, 0, output)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["device"]["factor"], FACTOR)
        self.assertEqual(payload["device"]["name"], "年糕")
        self.assertEqual(payload["pausedDays"], [])
        self.assertEqual(len(payload["days"]), 7)
        sunday = payload["days"][0]
        monday = payload["days"][1]
        saturday = payload["days"][6]
        self.assertEqual(sunday["label"], "周日")
        self.assertEqual(
            [(m["time"], m["portions"], m["grams"]) for m in sunday["meals"]],
            [("09:00", 1, 10)],
        )
        self.assertEqual(
            [(m["time"], m["portions"], m["grams"]) for m in monday["meals"]],
            [("08:00", 1, 10), ("18:00", 2, 20)],
        )
        self.assertEqual(
            [(m["time"], m["portions"]) for m in saturday["meals"]], [("08:00", 1)]
        )
        self.assertIn("工作日：08:00 × 1 份（10g）、18:00 × 2 份（20g）", payload["message"])
        self.assertNotIn("SECRET-SN", output)
        self.assertNotIn("SECRET-MAC", output)
        self.assertNotIn("SECRET-DEVICE-KEY", output)
        self.assertEqual(self.requests_to("d4/feed")[-1]["query"], {"deviceId": str(DEVICE_ID)})

    def test_suspended_day_is_reported_and_not_silently_resumed(self) -> None:
        self.login()
        self.fake.days[0]["suspended"] = 1
        code, payload, output = self.run_cli("plan", "show")
        self.assertEqual(code, 0, output)
        self.assertEqual(payload["pausedDays"], [1])
        self.assertIn("周日（已暂停）", payload["message"])

        code, payload, output = self.run_cli(
            "plan", "change", "--from", "09:00", "--to", "09:30"
        )
        self.assertEqual(code, 0, output)
        self.assertEqual(payload["pausedDays"], [1])
        self.assertIn("不会自动恢复", payload["message"])
        self.assertEqual(self.fake.days[0]["suspended"], 1)
        self.assertEqual(self.fake.days[0]["items"][0]["time"], 9 * 3600 + 1800)

    def test_change_time_and_portions_preserves_other_meals(self) -> None:
        self.login()
        code, payload, output = self.run_cli(
            "plan", "change", "--from", "08:00", "--to", "08:30", "--portions", "3"
        )
        self.assertEqual(code, 0, output)
        self.assertEqual(payload["changedDays"], [2, 3, 4, 5, 6, 7])
        self.assertIn("08:00 → 08:30", payload["message"])
        self.assertIn("3 份（30g）", payload["message"])
        days = {int(day["repeats"]): day for day in self.fake.days}
        self.assertEqual(
            [(item["time"], item["amount"]) for item in days[1]["items"]],
            [(9 * 3600, 10)],
        )
        self.assertEqual(
            [(item["time"], item["amount"]) for item in days[2]["items"]],
            [(8 * 3600 + 1800, 30), (18 * 3600, 20)],
        )
        self.assertEqual(
            [(item["time"], item["amount"]) for item in days[7]["items"]],
            [(8 * 3600 + 1800, 30)],
        )
        for weekday in range(2, 8):
            item = next(i for i in days[weekday]["items"] if i["time"] == 8 * 3600 + 1800)
            self.assertEqual(item["id"], 8 * 3600 + 1800)
            self.assertEqual(item["deviceId"], DEVICE_ID)
            self.assertEqual(item["deviceType"], DEVICE_TYPE_ID)
        save_request = self.requests_to("d4/saveFeed")[-1]
        self.assertEqual(save_request["form"]["deviceId"], str(DEVICE_ID))
        sent = json.loads(save_request["form"]["feedDailyList"])
        self.assertEqual(len(sent), 7)
        self.assertEqual(len(self.requests_to("d4/feed")), 2)

    def test_change_explicit_days_and_reject_missing_or_collision_without_saving(self) -> None:
        self.login()
        code, payload, output = self.run_cli(
            "plan", "change", "--from", "18:00", "--to", "19:00", "--days", "workdays"
        )
        self.assertEqual(code, 0, output)
        self.assertEqual(payload["changedDays"], [2, 3, 4, 5, 6])
        days = {int(day["repeats"]): day for day in self.fake.days}
        self.assertEqual(
            [item["time"] for item in days[2]["items"]], [8 * 3600, 19 * 3600]
        )
        self.assertEqual(
            [item["time"] for item in days[7]["items"]], [8 * 3600]
        )
        save_count = len(self.requests_to("d4/saveFeed"))

        code, payload, _ = self.run_cli(
            "plan", "change", "--from", "09:00", "--to", "09:30", "--days", "workdays"
        )
        self.assertEqual(code, pf.EXIT_USAGE)
        self.assertFalse(payload["ok"])
        self.assertEqual(len(self.requests_to("d4/saveFeed")), save_count)

        code, payload, _ = self.run_cli(
            "plan", "change", "--from", "08:00", "--to", "19:00", "--days", "mon"
        )
        self.assertEqual(code, pf.EXIT_USAGE)
        self.assertIn("已存在", payload["message"])
        self.assertEqual(len(self.requests_to("d4/saveFeed")), save_count)

    def test_plan_set_replaces_selected_days_only(self) -> None:
        self.login()
        code, payload, output = self.run_cli(
            "plan",
            "set",
            "--days",
            "workdays",
            "--meal",
            "07:30=1",
            "--meal",
            "19:00=3",
        )
        self.assertEqual(code, 0, output)
        self.assertEqual(payload["changedDays"], [2, 3, 4, 5, 6])
        days = {int(day["repeats"]): day for day in self.fake.days}
        for weekday in range(2, 7):
            self.assertEqual(
                [(item["time"], item["amount"]) for item in days[weekday]["items"]],
                [(7 * 3600 + 1800, 10), (19 * 3600, 30)],
            )
        self.assertEqual(
            [(item["time"], item["amount"]) for item in days[1]["items"]],
            [(9 * 3600, 10)],
        )
        self.assertEqual(
            [(item["time"], item["amount"]) for item in days[7]["items"]],
            [(8 * 3600, 10)],
        )
        self.assertIn("07:30 × 1 份（10g）", payload["message"])
        self.assertIn("19:00 × 3 份（30g）", payload["message"])

    def test_plan_remove_and_clear_confirmation(self) -> None:
        self.login()
        code, payload, output = self.run_cli("plan", "remove", "--time", "18:00")
        self.assertEqual(code, 0, output)
        self.assertEqual(payload["changedDays"], [2, 3, 4, 5, 6])
        days = {int(day["repeats"]): day for day in self.fake.days}
        self.assertEqual([item["time"] for item in days[2]["items"]], [8 * 3600])

        save_count = len(self.requests_to("d4/saveFeed"))
        code, payload, _ = self.run_cli("plan", "clear", "--days", "weekend")
        self.assertEqual(code, pf.EXIT_USAGE)
        self.assertEqual(len(self.requests_to("d4/saveFeed")), save_count)

        code, payload, output = self.run_cli(
            "plan", "clear", "--days", "weekend", "--yes"
        )
        self.assertEqual(code, 0, output)
        self.assertEqual(payload["changedDays"], [1, 7])
        days = {int(day["repeats"]): day for day in self.fake.days}
        self.assertEqual(days[1]["items"], [])
        self.assertEqual(days[7]["items"], [])
        self.assertEqual([item["time"] for item in days[2]["items"]], [8 * 3600])

    def test_expired_session_refreshes_and_retries_transparently(self) -> None:
        self.login()
        old_token = self.fake.token
        self.fake.expired_token = old_token
        code, payload, output = self.run_cli("plan", "show")
        self.assertEqual(code, 0, output)
        self.assertTrue(payload["ok"])
        new_token = self.fake.token
        self.assertNotEqual(old_token, new_token)
        self.assertEqual(self.state()["session"]["token"], new_token)
        refresh = self.requests_to("user/refreshsession")
        self.assertEqual(len(refresh), 1)
        self.assertEqual(refresh[0]["headers"]["f-session"], old_token)
        self.assertEqual(refresh[0]["headers"]["x-session"], old_token)
        self.assertNotIn("password", refresh[0]["form"])
        self.assertNotIn(PASSWORD, json.dumps(refresh[0]["form"]))
        self.assertNotIn(old_token, output)
        self.assertNotIn(new_token, output)
        self.assertEqual(len(self.requests_to("group/family/list")), 2)

    def test_refresh_failure_prompts_login_and_clears_session(self) -> None:
        self.login()
        old_token = self.fake.token
        self.fake.expired_token = old_token
        self.fake.refresh_fails = True
        code, payload, output = self.run_cli("plan", "show")
        self.assertEqual(code, pf.EXIT_AUTH_REQUIRED, output)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"], "auth_required")
        self.assertTrue(payload["authRequired"])
        self.assertIn("终端", payload["message"])
        self.assertIn("密码", payload["message"])
        self.assertIn(" login", payload["loginCommand"])
        self.assertIsNone(self.state()["session"])
        self.assertNotIn(old_token, output)
        self.assertNotIn("tok-refresh", output)

        self.fake.expired_token = None
        self.fake.refresh_fails = False
        self.login()
        code, payload, output = self.run_cli("plan", "show")
        self.assertEqual(code, 0, output)
        self.assertTrue(payload["ok"])

    def test_local_expiry_refreshes_before_any_protected_request(self) -> None:
        self.login()
        state = self.state()
        state["session"]["expiresAt"] = "2000-01-01T00:00:00Z"
        self.write_state(state)
        start_index = len(self.fake.requests)
        code, payload, output = self.run_cli("devices")
        self.assertEqual(code, 0, output)
        self.assertTrue(payload["ok"])
        new_requests = self.fake.requests[start_index:]
        self.assertEqual(new_requests[0]["path"], "/6/user/refreshsession")
        self.assertEqual(new_requests[1]["path"], "/6/group/family/list")
        self.assertEqual(self.state()["session"]["token"], self.fake.token)

    def test_missing_state_prompts_login_without_network_call(self) -> None:
        code, payload, output = self.run_cli("devices")
        self.assertEqual(code, pf.EXIT_AUTH_REQUIRED, output)
        self.assertEqual(payload["error"], "auth_required")
        self.assertTrue(payload["authRequired"])
        self.assertEqual(self.fake.requests, [])

    def test_ios_session_keeps_its_bound_client_header(self) -> None:
        # A token captured from the iOS app must be used with its own X-Client;
        # PetKit otherwise reports code 5 ("session timed out") even when fresh.
        ios_client = "ios(27.2.1;iPhone14,2)"
        self.fake.token = "legacy-ios-session-secret"
        self.fake.client = ios_client
        self.write_state(
            {
                "version": 1,
                "username": "ios-user",
                "region": "cn",
                "timezone": "Asia/Shanghai",
                "session": {
                    "token": self.fake.token,
                    "userId": "1132564",
                    "createdAt": "2027-01-01T09:14:23.600+0000",
                    "expiresIn": 129600,
                    "expiresAt": "2099-01-01T00:00:00Z",
                    "xclient": ios_client,
                },
            }
        )
        code, payload, output = self.run_cli("devices")
        self.assertEqual(code, 0, output)
        self.assertTrue(payload["ok"])
        request = self.requests_to("group/family/list")[-1]
        self.assertEqual(request["headers"]["x-client"], ios_client)
        self.assertEqual(request["headers"]["x-session"], self.fake.token)
        self.assertEqual(self.state()["session"]["xclient"], ios_client)

    def test_feed_now_requires_confirmation_and_does_not_modify_plan(self) -> None:
        self.login()
        before_plan = copy.deepcopy(self.fake.days)
        code, payload, _ = self.run_cli("feed-now", "--portions", "3")
        self.assertEqual(code, pf.EXIT_USAGE)
        self.assertEqual(self.requests_to("d4/saveDailyFeed"), [])

        code, payload, output = self.run_cli(
            "feed-now", "--portions", "3", "--yes"
        )
        self.assertEqual(code, 0, output)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["portions"], 3)
        self.assertEqual(payload["grams"], 30)
        request = self.requests_to("d4/saveDailyFeed")[-1]
        expected_day = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
        self.assertEqual(
            request["form"],
            {
                "day": expected_day,
                "deviceId": str(DEVICE_ID),
                "name": "",
                "time": "-1",
                "amount": "30",
            },
        )
        self.assertEqual(self.fake.days, before_plan)
        self.assertIn("不会修改定时计划", payload["message"])
        self.assertNotIn(self.fake.token, output)
        self.assertEqual(self.requests_to("d4/saveFeed"), [])

    def test_feed_now_one_portion_matches_explicit_now_request(self) -> None:
        self.login()
        before_plan = copy.deepcopy(self.fake.days)
        code, payload, output = self.run_cli(
            "feed-now", "--portions", "1", "--yes"
        )
        self.assertEqual(code, 0, output)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "feed_now")
        self.assertEqual(payload["portions"], 1)
        self.assertEqual(payload["grams"], 10)
        self.assertIn("1 份（10g）", payload["message"])
        self.assertIn("不会修改定时计划", payload["message"])
        request = self.requests_to("d4/saveDailyFeed")[-1]
        self.assertEqual(request["form"]["amount"], "10")
        self.assertEqual(request["form"]["time"], "-1")
        self.assertEqual(self.fake.days, before_plan)
        self.assertEqual(self.requests_to("d4/saveFeed"), [])

    def test_feed_now_is_not_retried_after_network_failure(self) -> None:
        self.login()
        self.fake.drop_manual = True
        code, payload, output = self.run_cli(
            "feed-now", "--portions", "1", "--yes"
        )
        self.assertEqual(code, pf.EXIT_ERROR, output)
        self.assertEqual(payload["error"], "network_error")
        self.assertIn("不要盲目重复发送", payload["message"])
        self.assertEqual(len(self.requests_to("d4/saveDailyFeed")), 1)


class UnitTests(unittest.TestCase):
    def test_parse_days(self) -> None:
        self.assertEqual(pf.parse_days(None), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(pf.parse_days("daily"), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(pf.parse_days("workdays"), [2, 3, 4, 5, 6])
        self.assertEqual(pf.parse_days("周末"), [1, 7])
        self.assertEqual(pf.parse_days("周日,周一,周六"), [1, 2, 7])
        self.assertEqual(pf.parse_days("1,3,5"), [1, 3, 5])
        with self.assertRaises(pf.UsageError):
            pf.parse_days("funday")

    def test_parse_hhmm_and_meal_specs(self) -> None:
        self.assertEqual(pf.parse_hhmm("00:00"), 0)
        self.assertEqual(pf.parse_hhmm("08:30"), 30600)
        self.assertEqual(pf.parse_hhmm("23:59"), 86340)
        self.assertEqual(pf.parse_meal_spec("08:00=2")["portions"], 2)
        self.assertEqual(pf.parse_meal_spec("08:00:2")["portions"], 2)
        meals = pf.parse_meal_specs(["18:00=2", "08:00=1"])
        self.assertEqual([meal["time"] for meal in meals], ["08:00", "18:00"])
        for bad in ("24:00=1", "08:60=1", "08:00=0", "08:00=6", "08:00", "8=1", "08:00=x"):
            with self.subTest(bad=bad), self.assertRaises(pf.UsageError):
                pf.parse_meal_spec(bad)
        with self.assertRaises(pf.UsageError):
            pf.parse_meal_specs(["08:00=1", "08:00=2"])

    def test_plan_model_handles_empty_and_unordered_days(self) -> None:
        self.assertEqual(pf.plan_to_model(None), pf.empty_plan())
        self.assertEqual(pf.plan_to_model({"feedDailyList": []}), pf.empty_plan())
        raw = {
            "feedDailyList": [
                {"repeats": "2", "suspended": 1, "items": [{"time": 28800, "amount": 10}]},
                {"repeats": 1, "items": []},
            ]
        }
        parsed = pf.plan_to_model(raw)
        self.assertEqual(parsed[1]["items"], [])
        self.assertEqual(parsed[2]["suspended"], 1)
        self.assertEqual(parsed[2]["items"][0]["id"], 28800)
        self.assertEqual(parsed[3]["items"], [])

    def test_serialize_plan_has_seven_days_and_device_identity(self) -> None:
        parsed = pf.plan_to_model({"feedDailyList": [{"repeats": "2", "items": [{"time": 28800, "amount": 10}]}]})
        serialized = pf.serialize_plan(parsed, DEVICE_ID, DEVICE_TYPE_ID)
        self.assertEqual(len(serialized), 7)
        self.assertEqual([day["repeats"] for day in serialized], [str(i) for i in range(1, 8)])
        item = serialized[1]["items"][0]
        self.assertEqual(item["deviceId"], DEVICE_ID)
        self.assertEqual(item["deviceType"], DEVICE_TYPE_ID)
        self.assertEqual(item["id"], 28800)
        self.assertEqual(serialized[1]["count"], 1)
        self.assertEqual(serialized[1]["totalAmount"], 10)

    def test_state_directory_falls_back_to_repo_when_home_is_unwritable(self) -> None:
        self.assertEqual(
            pf.project_local_state_dir(), SKILL_ROOT.parents[2] / ".petkit-feeder"
        )
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            blocked_parent = root / "blocked"
            blocked_parent.write_text("not a directory", encoding="utf-8")
            home_candidate = blocked_parent / ".petkit-feeder"
            local_candidate = root / "repo" / ".petkit-feeder"
            chosen = pf.choose_state_directory(home_candidate, local_candidate)
            self.assertEqual(chosen, local_candidate)
            self.assertTrue(local_candidate.is_dir())
            self.assertFalse((local_candidate / "state.json").exists())
            store = pf.StateStore(directory=chosen)
            store.save({"version": 1, "session": None})
            self.assertEqual(stat.S_IMODE(store.path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(local_candidate.stat().st_mode), 0o700)

    def test_existing_writable_state_is_preferred_over_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home_candidate = root / "home" / ".petkit-feeder"
            local_candidate = root / "repo" / ".petkit-feeder"
            home_candidate.mkdir(parents=True)
            (home_candidate / "state.json").write_text("{}", encoding="utf-8")
            self.assertEqual(
                pf.choose_state_directory(home_candidate, local_candidate),
                home_candidate,
            )

            blocked_parent = root / "blocked"
            blocked_parent.write_text("not a directory", encoding="utf-8")
            local_candidate.mkdir(parents=True)
            (local_candidate / "state.json").write_text("{}", encoding="utf-8")
            self.assertEqual(
                pf.choose_state_directory(
                    blocked_parent / ".petkit-feeder", local_candidate
                ),
                local_candidate,
            )


if __name__ == "__main__":
    unittest.main()
