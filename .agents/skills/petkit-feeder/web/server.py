#!/usr/bin/env python3
"""Local-only web panel for the P*KIT D4 feeder skill.

No third-party dependencies. The server binds to loopback by default, serves
static assets from this directory, and uses the already-tested CLI module as
its core. A random per-run token protects state-changing API calls from other
web pages.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import mimetypes
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit


HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
CORE_PATH = SKILL_ROOT / "scripts" / "petkit_feeder.py"


def _load_core() -> Any:
    spec = importlib.util.spec_from_file_location("petkit_feeder_web_core", CORE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError("找不到 petkit_feeder.py 核心模块")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


core = _load_core()

MAX_BODY_BYTES = 64 * 1024
STATIC_FILES = {
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml; charset=utf-8"),
}
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "script-src 'self'; connect-src 'self'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
}


def _public_device(device: dict[str, Any]) -> dict[str, Any]:
    return {"id": device["id"], "name": device["name"], "type": device["type"]}


def _plan_payload(
    device: dict[str, Any], detail: dict[str, Any], factor: int, days: dict[int, dict[str, Any]]
) -> dict[str, Any]:
    day_payloads, summary = core.describe_plan(days, factor)
    return {
        "device": core.device_payload(device, detail, factor),
        "days": day_payloads,
        "summary": summary,
        "pausedDays": core.paused_days(days),
        "pausedNote": core.paused_note(days).strip(),
    }


def overview_for(client: Any, requested_device_id: int | None) -> dict[str, Any]:
    devices = core.list_d4_devices(client)
    public_devices = [_public_device(device) for device in devices]
    result: dict[str, Any] = {
        "ok": True,
        "devices": public_devices,
        "plan": None,
        "session": core.session_expiry_payload(client),
    }
    if not devices:
        result["message"] = "这个账号下还没有 D4 喂食机。"
        return result

    selected: dict[str, Any] | None = None
    if requested_device_id is not None:
        selected = next(
            (device for device in devices if device["id"] == int(requested_device_id)),
            None,
        )
        if selected is None:
            raise core.PetkitError(
                "device_not_found",
                f"账号下没有 ID 为 {requested_device_id} 的 D4 喂食机。",
                details={"devices": public_devices},
            )
    else:
        last_id = client.state.get("lastDeviceId")
        if last_id is not None:
            try:
                last_id_int = int(last_id)
            except (TypeError, ValueError):
                last_id_int = None
            if last_id_int is not None:
                selected = next(
                    (device for device in devices if device["id"] == last_id_int),
                    None,
                )
        if selected is None and len(devices) == 1:
            selected = devices[0]
    if selected is None:
        result["message"] = "找到多台 D4，请先选择要管理的设备。"
        return result

    core.persist_last_device(client, selected["id"])
    detail = core.fetch_device_detail(client, selected["id"])
    factor = core.factor_from_detail(detail)
    days = core.fetch_plan(client, selected["id"])
    result["plan"] = _plan_payload(selected, detail, factor, days)
    return result


def _auth_required_payload(exc: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "error": exc.code,
        "message": exc.message,
    }
    payload.update(exc.details)
    if exc.code == "auth_required":
        payload["message"] = "登录已过期或尚未登录，请输入 P*KIT 账号和密码重新登录。"
    return payload


def _error_status(exc: Any) -> int:
    if exc.code in ("auth_required", "auth_failed"):
        return 401
    if exc.code == "usage_error":
        return 400
    if exc.code == "state_error":
        return 500
    return 502


def _parse_portions(raw: Any) -> int:
    if isinstance(raw, bool) or isinstance(raw, float):
        raise core.UsageError("份数应为整数。")
    try:
        portions = int(raw)
    except (TypeError, ValueError) as exc:
        raise core.UsageError("份数应为整数。") from exc
    if portions < 1 or portions > core.MAX_PORTIONS:
        raise core.UsageError(
            f"每餐份数应在 1–{core.MAX_PORTIONS} 之间，收到 {portions}。"
        )
    return portions


class FeederAppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], app_token: str) -> None:
        self.app_token = app_token
        super().__init__(address, FeederHandler)


class FeederHandler(BaseHTTPRequestHandler):
    server_version = "PetkitFeederUI/1.0"

    @property
    def app(self) -> FeederAppServer:
        return self.server  # type: ignore[return-value]

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        # Keep the terminal clean and never log request bodies or headers.
        return

    def _send(
        self,
        status: int,
        body: bytes,
        *,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        self._send(
            status,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            content_type="application/json; charset=utf-8",
        )

    def _authorized(self) -> bool:
        provided = self.headers.get("X-App-Token", "")
        if not provided or not secrets.compare_digest(provided, self.app.app_token):
            return False
        origin = self.headers.get("Origin")
        if origin:
            origin_netloc = urlsplit(origin).netloc
            if origin_netloc != self.headers.get("Host"):
                return False
        return True

    def _require_api_token(self) -> bool:
        if self._authorized():
            return True
        self._json(
            403,
            {
                "ok": False,
                "error": "forbidden",
                "message": "请求来源未通过本机校验，请刷新页面后重试。",
            },
        )
        return False

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise core.UsageError("请求长度不正确。") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise core.UsageError("请求内容过大。")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise core.UsageError("请求内容不是有效的 JSON。") from exc
        if not isinstance(payload, dict):
            raise core.UsageError("请求内容格式不正确。")
        return payload

    def _serve_index(self) -> None:
        try:
            template = (HERE / "index.html").read_text(encoding="utf-8")
        except OSError:
            self._json(500, {"ok": False, "error": "missing_asset", "message": "缺少界面文件。"})
            return
        body = template.replace("__APP_TOKEN__", self.app.app_token).encode("utf-8")
        self._send(200, body, content_type="text/html; charset=utf-8")

    def _serve_static(self, path: str) -> bool:
        entry = STATIC_FILES.get(path)
        if entry is None:
            return False
        filename, content_type = entry
        try:
            body = (HERE / filename).read_bytes()
        except OSError:
            self._json(404, {"ok": False, "error": "not_found", "message": "找不到该资源。"})
            return True
        self._send(200, body, content_type=content_type)
        return True

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == "/":
            self._serve_index()
            return
        if path == "/favicon.ico":
            self._send(204, b"", content_type="image/x-icon")
            return
        if self._serve_static(path):
            return
        if path == "/api/overview":
            if not self._require_api_token():
                return
            try:
                query = parse_qs(parsed.query)
                raw_device_id = (query.get("device_id") or [None])[-1]
                device_id = int(raw_device_id) if raw_device_id not in (None, "") else None
                client = core.build_client()
                result = overview_for(client, device_id)
                self._json(200, result)
            except core.PetkitError as exc:
                self._json(_error_status(exc), _auth_required_payload(exc))
            except (TypeError, ValueError) as exc:
                self._json(
                    400,
                    {"ok": False, "error": "usage_error", "message": f"设备 ID 不正确：{exc}"},
                )
            except Exception as exc:
                self._json(
                    500,
                    {
                        "ok": False,
                        "error": "internal_error",
                        "message": f"内部错误（{type(exc).__name__}）。",
                    },
                )
            return
        self._json(404, {"ok": False, "error": "not_found", "message": "找不到该页面。"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        routes = {
            "/api/login": self._api_login,
            "/api/logout": self._api_logout,
            "/api/plan/save": self._api_plan_save,
            "/api/feed-now": self._api_feed_now,
        }
        handler = routes.get(path)
        if handler is None:
            self._json(404, {"ok": False, "error": "not_found", "message": "找不到该接口。"})
            return
        if not self._require_api_token():
            return
        try:
            data = self._read_json()
            result = handler(data)
            self._json(200, result)
        except core.PetkitError as exc:
            self._json(_error_status(exc), _auth_required_payload(exc))
        except Exception as exc:
            self._json(
                500,
                {
                    "ok": False,
                    "error": "internal_error",
                    "message": f"内部错误（{type(exc).__name__}）。",
                },
            )

    def _api_login(self, data: dict[str, Any]) -> dict[str, Any]:
        username = str(data.get("username") or "").strip()
        password = str(data.get("password") or "")
        if not username or not password:
            raise core.UsageError("请输入 P*KIT 账号和密码。")
        store = core.StateStore()
        try:
            existing = store.load()
        except core.StateError:
            existing = {"version": core.STATE_VERSION, "session": None}
        client = core.PetkitClient(store, existing)
        session = client.login(username, password)
        expires_local = core.format_local_datetime(session.get("expiresAt"), client.timezone)
        return {
            "ok": True,
            "message": f"登录成功，会话有效期至 {expires_local or '服务器指定时间'}。密码未保存。",
            "account": {
                "username": core.mask_account(username),
                "userId": session.get("userId"),
            },
            "session": {
                "expiresAt": session.get("expiresAt"),
                "expiresAtLocal": expires_local,
            },
        }

    def _api_logout(self, _data: dict[str, Any]) -> dict[str, Any]:
        store = core.StateStore()
        try:
            state = store.load()
        except core.StateError:
            state = {"version": core.STATE_VERSION, "session": None}
        state["session"] = None
        state["authRequiredAt"] = core.now_utc().isoformat().replace("+00:00", "Z")
        store.save(state)
        return {
            "ok": True,
            "message": "已退出本机登录。P*KIT 账号密码没有被保存。",
        }

    @staticmethod
    def _device_id(data: dict[str, Any]) -> int | None:
        raw = data.get("device_id")
        if raw in (None, ""):
            return None
        if isinstance(raw, bool) or isinstance(raw, float):
            raise core.UsageError("设备 ID 不正确。")
        try:
            return int(raw)
        except (TypeError, ValueError) as exc:
            raise core.UsageError("设备 ID 不正确。") from exc

    def _api_plan_save(self, data: dict[str, Any]) -> dict[str, Any]:
        device_id = self._device_id(data)
        days_expr = str(data.get("days") or "daily")
        raw_meals = data.get("meals")
        if not isinstance(raw_meals, list):
            raise core.UsageError("餐次列表格式不正确。")
        specs: list[str] = []
        for raw_meal in raw_meals:
            if not isinstance(raw_meal, dict):
                raise core.UsageError("餐次格式不正确。")
            time_text = str(raw_meal.get("time") or "").strip()
            portions_int = _parse_portions(raw_meal.get("portions"))
            specs.append(f"{time_text}={portions_int}")
        if specs:
            args = SimpleNamespace(device_id=device_id, days=days_expr, meal=specs)
            result = core.command_plan_set(args)
        else:
            args = SimpleNamespace(device_id=device_id, days=days_expr, yes=True)
            result = core.command_plan_clear(args)
        plan = {
            "device": result["device"],
            "days": result["days"],
            "summary": result.get("summary", ""),
            "pausedDays": result.get("pausedDays", []),
            "pausedNote": result.get("pausedNote", ""),
        }
        return {
            "ok": True,
            "message": result["message"],
            "plan": plan,
            "changedDays": result.get("changedDays", []),
            "session": result.get("session"),
        }

    def _api_feed_now(self, data: dict[str, Any]) -> dict[str, Any]:
        if data.get("confirm") is not True:
            raise core.UsageError("请确认后再立即出粮。")
        portions = _parse_portions(data.get("portions", 1))
        args = SimpleNamespace(
            device_id=self._device_id(data),
            portions=portions,
            yes=True,
        )
        return core.command_feed_now(args)


def create_server(host: str = "127.0.0.1", port: int = 8765) -> FeederAppServer:
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("为了账号安全，Web 面板只允许监听本机回环地址。")
    return FeederAppServer((host, int(port)), secrets.token_urlsafe(24))


def _bind_first_available(host: str, start_port: int, attempts: int = 20) -> FeederAppServer:
    last_error: OSError | None = None
    for port in range(start_port, start_port + attempts):
        try:
            return create_server(host, port)
        except OSError as exc:
            last_error = exc
    raise OSError(f"端口 {start_port}–{start_port + attempts - 1} 都不可用：{last_error}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P*KIT D4 喂食机本地网页面板")
    parser.add_argument("--host", default="127.0.0.1", help="只允许本机回环地址")
    parser.add_argument("--port", type=int, default=8765, help="起始端口，默认 8765")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args(argv)
    try:
        server = _bind_first_available(args.host, args.port)
    except (OSError, ValueError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 1
    display_host = f"[{args.host}]" if ":" in args.host else args.host
    url = f"http://{display_host}:{server.server_port}/"
    print("")
    print("  P*KIT D4 喂食机面板已启动")
    print(f"  在浏览器打开：{url}")
    print("  这个窗口保持打开即可；关闭窗口或按 Ctrl+C 停止。")
    print("")
    sys.stdout.flush()
    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n面板已停止。")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
