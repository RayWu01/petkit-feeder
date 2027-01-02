#!/usr/bin/env python3
"""Manage timed feeding plans for a P*KIT D4 feeder on api.petkit.cn.

The tool only uses the Python standard library. Session state is kept in a
0600 file; the account password is sent to P*KIT for login and is never saved.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shlex
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_BASE_URL = "https://api.petkit.cn/6/"
DEFAULT_REGION = "cn"
DEFAULT_TIMEZONE = "Asia/Shanghai"
API_VERSION = "13.2.1"
CLIENT_HEADER = "android(16.1;23127PN0CG)"
USER_AGENT = "okhttp/3.14.9"
STATE_DIR_ENV = "PETKIT_FEEDER_STATE_DIR"
BASE_URL_ENV = "PETKIT_FEEDER_BASE_URL"
TIMEZONE_ENV = "PETKIT_TIMEZONE"
STATE_VERSION = 1
MAX_PORTIONS = 5
REQUEST_TIMEOUT = 30

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_AUTH_REQUIRED = 3
EXIT_AUTH_FAILED = 4
EXIT_VERIFY_FAILED = 5

WEEKDAY_LABELS = {
    1: "周日",
    2: "周一",
    3: "周二",
    4: "周三",
    5: "周四",
    6: "周五",
    7: "周六",
}

DAY_ALIASES: dict[str, list[int]] = {
    "daily": [1, 2, 3, 4, 5, 6, 7],
    "everyday": [1, 2, 3, 4, 5, 6, 7],
    "all": [1, 2, 3, 4, 5, 6, 7],
    "每天": [1, 2, 3, 4, 5, 6, 7],
    "每日": [1, 2, 3, 4, 5, 6, 7],
    "workdays": [2, 3, 4, 5, 6],
    "weekdays": [2, 3, 4, 5, 6],
    "工作日": [2, 3, 4, 5, 6],
    "weekend": [1, 7],
    "weekends": [1, 7],
    "周末": [1, 7],
    "sun": [1],
    "sunday": [1],
    "周日": [1],
    "周天": [1],
    "星期日": [1],
    "星期天": [1],
    "mon": [2],
    "monday": [2],
    "周一": [2],
    "星期一": [2],
    "tue": [3],
    "tuesday": [3],
    "周二": [3],
    "星期二": [3],
    "wed": [4],
    "wednesday": [4],
    "周三": [4],
    "星期三": [4],
    "thu": [5],
    "thursday": [5],
    "周四": [5],
    "星期四": [5],
    "fri": [6],
    "friday": [6],
    "周五": [6],
    "星期五": [6],
    "sat": [7],
    "saturday": [7],
    "周六": [7],
    "星期六": [7],
}


class PetkitError(Exception):
    """Base error that the CLI can serialize without exposing secrets."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int = EXIT_ERROR,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.details = details or {}


class UsageError(PetkitError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__("usage_error", message, exit_code=EXIT_USAGE, details=details)


class StateError(PetkitError):
    def __init__(self, message: str) -> None:
        super().__init__("state_error", message, exit_code=EXIT_ERROR)


class NetworkError(PetkitError):
    def __init__(self, message: str) -> None:
        super().__init__("network_error", message, exit_code=EXIT_ERROR)


class AuthRequired(PetkitError):
    def __init__(self, reason: str) -> None:
        script = Path(__file__).resolve()
        command = f"python3 {shlex.quote(str(script))} login"
        message = (
            f"{reason}。请在你的终端运行 `{command}`，按提示输入 P*KIT 账号和密码；"
            "密码输入时不回显，也不会被保存。登录成功后重试刚才的操作。"
        )
        super().__init__(
            "auth_required",
            message,
            exit_code=EXIT_AUTH_REQUIRED,
            details={"authRequired": True, "reason": reason, "loginCommand": command},
        )


class AuthFailed(PetkitError):
    def __init__(self, message: str) -> None:
        super().__init__("auth_failed", message, exit_code=EXIT_AUTH_FAILED)


class RemoteError(Exception):
    """An error object returned by P*KIT, or an auth-related HTTP status."""

    def __init__(
        self,
        *,
        code: int | None = None,
        message: str = "",
        http_status: int | None = None,
    ) -> None:
        super().__init__(message or f"error code {code}")
        self.code = code
        self.message = message or "未知错误"
        self.http_status = http_status


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise UsageError(message)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_api_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed = None
        for fmt in (
            "%Y-%m-%dT%H:%M:%S.%f%z",
            "%Y-%m-%dT%H:%M:%S%z",
            "%Y-%m-%d %H:%M:%S",
        ):
            try:
                parsed = datetime.strptime(value, fmt)
                break
            except ValueError:
                continue
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_local_datetime(value: str | None, tz_name: str) -> str | None:
    parsed = parse_api_datetime(value)
    if parsed is None:
        return None
    try:
        return parsed.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M:%S %Z")
    except ZoneInfoNotFoundError:
        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def mask_account(username: str) -> str:
    text = str(username)
    if len(text) <= 4:
        return "*" * len(text)
    visible = 2 if len(text) < 9 else 3
    return text[:visible] + "*" * (len(text) - visible - 2) + text[-2:]


def default_timezone() -> str:
    return os.environ.get(TIMEZONE_ENV, "").strip() or DEFAULT_TIMEZONE


def validate_timezone(tz_name: str) -> str:
    candidate = (tz_name or "").strip() or DEFAULT_TIMEZONE
    try:
        ZoneInfo(candidate)
    except ZoneInfoNotFoundError as exc:
        raise UsageError(
            f"无法识别时区 {candidate!r}。请使用 IANA 时区名，例如 Asia/Shanghai。"
        ) from exc
    return candidate


def timezone_offset_string(tz_name: str) -> str:
    offset = datetime.now(ZoneInfo(tz_name)).utcoffset()
    if offset is None:
        return "0.0"
    return str(offset.total_seconds() / 3600)


def client_info_string(tz_name: str) -> str:
    # The Android client sends the Python-style dict representation below.
    info = {
        "locale": "en-US",
        "name": "23127PN0CG",
        "osVersion": "16.1",
        "phoneBrand": "Xiaomi",
        "platform": "android",
        "source": "app.petkit-android",
        "version": API_VERSION,
        "timezoneId": tz_name,
        "timezone": timezone_offset_string(tz_name),
    }
    return str(info)


def project_local_state_dir() -> Path | None:
    """Return the repo-local state directory for sandboxed environments."""
    script = Path(__file__).resolve()
    try:
        root = script.parents[4]
    except IndexError:
        return None
    if (root / ".agents" / "skills" / "petkit-feeder").is_dir():
        return root / ".petkit-feeder"
    return None


def _state_directory_ready(directory: Path) -> bool:
    """Check that we can create a private directory and write a probe file."""
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not directory.is_dir():
            return False
        os.chmod(directory, 0o700)
        fd, probe = tempfile.mkstemp(prefix=".probe-", dir=str(directory))
        os.close(fd)
        os.unlink(probe)
        return True
    except OSError:
        return False


def choose_state_directory(
    home_candidate: Path, local_candidate: Path | None
) -> Path:
    """Prefer an existing writable state, then the home dir, then repo-local.

    macOS sandboxes (including some AI agent workspaces) can read the home
    directory but refuse writes to it. Falling back to the gitignored
    repo-local directory keeps the web panel and CLI working there, while a
    normal installation still uses ~/.petkit-feeder.
    """
    candidates = [
        candidate
        for candidate in (home_candidate, local_candidate)
        if candidate is not None
    ]
    for candidate in candidates:
        if (candidate / "state.json").exists() and _state_directory_ready(candidate):
            return candidate
    for candidate in candidates:
        if _state_directory_ready(candidate):
            return candidate
    return home_candidate


class StateStore:
    def __init__(self, directory: Path | None = None) -> None:
        raw = os.environ.get(STATE_DIR_ENV, "").strip()
        if directory is not None:
            self.directory = directory
        elif raw:
            self.directory = Path(raw).expanduser()
        else:
            home_candidate = Path.home() / ".petkit-feeder"
            local_candidate = project_local_state_dir()
            self.directory = (
                choose_state_directory(home_candidate, local_candidate)
                if local_candidate is not None
                else home_candidate
            )
        self.path = self.directory / "state.json"

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"version": STATE_VERSION, "session": None}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StateError(
                f"无法读取登录状态文件 {self.path}。请检查权限；若文件损坏，"
                "可运行 login 重新登录并覆盖它。"
            ) from exc
        if not isinstance(data, dict):
            raise StateError(f"登录状态文件 {self.path} 格式不正确，请重新登录。")
        data.setdefault("version", STATE_VERSION)
        data.setdefault("session", None)
        return data

    def save(self, state: dict[str, Any]) -> None:
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.directory, 0o700)
            fd, temporary = tempfile.mkstemp(
                prefix=".state-", suffix=".tmp", dir=str(self.directory)
            )
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    fd = -1
                    json.dump(state, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
                os.chmod(self.path, 0o600)
            finally:
                if fd != -1:
                    os.close(fd)
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
        except OSError as exc:
            raise StateError(
                f"无法保存登录状态到 {self.path}：{exc.strerror or exc}"
            ) from exc


def session_from_result(
    result: dict[str, Any], default_xclient: str | None = None
) -> dict[str, Any]:
    session = result.get("session") if isinstance(result, dict) else None
    if not isinstance(session, dict):
        raise PetkitError("invalid_response", "登录响应中缺少 session。")
    token = session.get("id")
    if not isinstance(token, str) or not token:
        raise PetkitError("invalid_response", "登录响应中缺少 session.id。")
    expires_in: int | None
    try:
        expires_in = int(session.get("expiresIn"))
    except (TypeError, ValueError):
        expires_in = None
    created_at = session.get("createdAt")
    created_dt = parse_api_datetime(created_at)
    expires_at: str | None = None
    if created_dt is not None and expires_in is not None:
        expires_at = (created_dt + timedelta(seconds=expires_in)).isoformat().replace(
            "+00:00", "Z"
        )
    return {
        "token": token,
        "userId": str(session.get("userId") or ""),
        "createdAt": str(created_at or ""),
        "expiresIn": expires_in,
        "expiresAt": expires_at,
        # P*KIT binds a session to the X-Client that created it. An iOS
        # session is rejected with code 5 if an Android fingerprint is sent.
        "xclient": str(session.get("xclient") or default_xclient or CLIENT_HEADER),
    }


class PetkitClient:
    def __init__(self, store: StateStore, state: dict[str, Any]) -> None:
        self.store = store
        self.state = state
        base = os.environ.get(BASE_URL_ENV, "").strip() or DEFAULT_BASE_URL
        if not base.endswith("/"):
            base += "/"
        self.base_url = base
        self.timezone = validate_timezone(
            os.environ.get(TIMEZONE_ENV, "").strip()
            or str(state.get("timezone") or DEFAULT_TIMEZONE)
        )
        self._refresh_count = 0

    def _session_xclient(self) -> str:
        session = self.state.get("session")
        if isinstance(session, dict):
            xclient = session.get("xclient")
            if isinstance(xclient, str) and xclient:
                return xclient
        return CLIENT_HEADER

    def base_headers(self, xclient: str | None = None) -> dict[str, str]:
        return {
            "Accept": "*/*",
            "Accept-Language": "en-US;q=1, it-US;q=0.9",
            "Accept-Encoding": "gzip, deflate",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": USER_AGENT,
            "X-Img-Version": "1",
            "X-Locale": "en-US",
            "X-Client": xclient or self._session_xclient(),
            "X-Hour": "24",
            "X-TimezoneId": self.timezone,
            "X-Api-Version": API_VERSION,
            "X-Timezone": timezone_offset_string(self.timezone),
        }

    def _raw_http(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        form: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        url = self.base_url + path.lstrip("/")
        if params:
            url += "?" + urllib.parse.urlencode(params)
        body: bytes | None = None
        if method.upper() == "POST":
            body = urllib.parse.urlencode(form or {}).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers=headers or {},
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                status = int(response.status)
                raw = response.read()
                response_headers = {k.lower(): v for k, v in response.headers.items()}
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            raw = exc.read()
            response_headers = {k.lower(): v for k, v in exc.headers.items()}
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise NetworkError(
                f"无法连接 P*KIT 服务器：{reason}。请检查网络后重试；"
                "如果是立即出粮失败，请先查看计划/状态，不要盲目重复发送。"
            ) from exc

        encoding = response_headers.get("content-encoding", "").lower()
        try:
            if encoding == "gzip":
                raw = gzip.decompress(raw)
            elif encoding == "deflate":
                try:
                    raw = zlib.decompress(raw)
                except zlib.error:
                    raw = zlib.decompress(raw, -zlib.MAX_WBITS)
        except (OSError, zlib.error) as exc:
            raise PetkitError("invalid_response", "服务器返回了无法解压的数据。") from exc
        return status, raw, response_headers

    def _remote_call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        form: dict[str, Any] | None = None,
        token: str | None = None,
        xclient: str | None = None,
    ) -> Any:
        headers = self.base_headers(xclient)
        if token:
            headers["F-Session"] = token
            headers["X-Session"] = token
        status, raw, _ = self._raw_http(
            method, path, params=params, form=form, headers=headers
        )
        payload: Any = None
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                payload = None
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            error = payload["error"]
            try:
                code = int(error.get("code"))
            except (TypeError, ValueError):
                code = None
            raise RemoteError(
                code=code,
                message=str(error.get("msg") or "未知错误"),
                http_status=status,
            )
        if status in (401, 403):
            raise RemoteError(message="登录状态无效", http_status=status)
        if status >= 400:
            raise RemoteError(
                message=f"服务器返回 HTTP {status}",
                http_status=status,
            )
        if not isinstance(payload, dict) or "result" not in payload:
            raise PetkitError(
                "invalid_response",
                "P*KIT 服务器返回了无法识别的响应（缺少 result）。",
            )
        return payload["result"]

    def _current_token(self) -> str | None:
        session = self.state.get("session")
        if isinstance(session, dict):
            token = session.get("token")
            if isinstance(token, str) and token:
                return token
        return None

    def _clear_session(self) -> None:
        self.state["session"] = None
        self.state["authRequiredAt"] = now_utc().isoformat().replace("+00:00", "Z")
        try:
            self.store.save(self.state)
        except StateError:
            pass

    def _session_is_expired(self) -> bool:
        session = self.state.get("session")
        if not isinstance(session, dict):
            return True
        expires_at = parse_api_datetime(session.get("expiresAt"))
        return expires_at is not None and now_utc() >= expires_at

    def login(self, username: str, password: str) -> dict[str, Any]:
        form = {
            "oldVersion": API_VERSION,
            "client": client_info_string(self.timezone),
            "encrypt": "1",
            "region": DEFAULT_REGION,
            "username": username,
            "password": hashlib.md5(password.encode("utf-8")).hexdigest(),
        }
        try:
            result = self._remote_call(
                "POST",
                "user/login",
                form=form,
                xclient=CLIENT_HEADER,
            )
        except RemoteError as exc:
            self._raise_login_error(exc)
        session = session_from_result(result, CLIENT_HEADER)
        self.state.update(
            {
                "version": STATE_VERSION,
                "username": username,
                "region": DEFAULT_REGION,
                "timezone": self.timezone,
                "session": session,
                "updatedAt": now_utc().isoformat().replace("+00:00", "Z"),
            }
        )
        self.state.pop("authRequiredAt", None)
        self.store.save(self.state)
        return session

    @staticmethod
    def _raise_login_error(exc: RemoteError) -> None:
        if exc.http_status in (401, 403) or exc.code in (5, 122, 125):
            if exc.code == 125:
                detail = "该账号未注册或未绑定登录方式"
            elif exc.code == 122:
                detail = "账号或密码不正确"
            elif exc.code == 5:
                detail = "登录状态已失效"
            else:
                detail = exc.message
            raise AuthFailed(f"登录失败：{detail}。请重新输入账号和密码。")
        raise PetkitError(
            "api_error",
            f"登录接口返回错误（代码 {exc.code}）：{exc.message}",
        )

    def _refresh_session(self) -> None:
        if self._refresh_count >= 1:
            raise AuthRequired("登录已过期")
        self._refresh_count += 1
        token = self._current_token()
        if not token:
            raise AuthRequired("尚未登录")
        try:
            old_session = self.state.get("session")
            old_xclient = (
                old_session.get("xclient")
                if isinstance(old_session, dict) and old_session.get("xclient")
                else CLIENT_HEADER
            )
            result = self._remote_call(
                "POST",
                "user/refreshsession",
                form={"oldVersion": API_VERSION},
                token=token,
            )
            session = session_from_result(result, str(old_xclient))
        except RemoteError as exc:
            if exc.http_status in (401, 403) or exc.code in (5, 122, 125):
                self._clear_session()
                raise AuthRequired("登录已过期，刷新会话失败") from exc
            raise PetkitError(
                "api_error",
                f"刷新登录状态失败（代码 {exc.code}）：{exc.message}",
            ) from exc
        self.state["session"] = session
        self.state["updatedAt"] = now_utc().isoformat().replace("+00:00", "Z")
        self.state.pop("authRequiredAt", None)
        self.store.save(self.state)

    def protected_call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        form: dict[str, Any] | None = None,
    ) -> Any:
        if not self._current_token():
            raise AuthRequired("尚未登录或登录信息已失效")
        if self._session_is_expired():
            self._refresh_session()

        def attempt() -> Any:
            token = self._current_token()
            if not token:
                raise AuthRequired("登录信息已失效")
            return self._remote_call(
                method, path, params=params, form=form, token=token
            )

        try:
            return attempt()
        except RemoteError as exc:
            if exc.http_status in (401, 403) or exc.code in (5, 122, 125):
                if exc.code == 5 and self._refresh_count < 1:
                    try:
                        self._refresh_session()
                        return attempt()
                    except RemoteError as retry_exc:
                        if retry_exc.http_status in (401, 403) or retry_exc.code in (
                            5,
                            122,
                            125,
                        ):
                            self._clear_session()
                            raise AuthRequired("登录已过期，重新读取会话后仍无效") from retry_exc
                        raise PetkitError(
                            "api_error",
                            f"接口返回错误（代码 {retry_exc.code}）：{retry_exc.message}",
                        ) from retry_exc
                self._clear_session()
                raise AuthRequired("登录已过期或会话已失效") from exc
            raise PetkitError(
                "api_error",
                f"接口返回错误（代码 {exc.code}）：{exc.message}",
                details={"apiCode": exc.code},
            ) from exc


# ---------------------------------------------------------------------------
# Schedule helpers


def parse_hhmm(value: str) -> int:
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value))
    if not match:
        raise UsageError(f"时间 {value!r} 格式不正确，请使用 HH:MM（例如 08:00）。")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise UsageError(f"时间 {value!r} 超出范围，小时应为 00–23，分钟应为 00–59。")
    return hour * 3600 + minute * 60


def format_seconds(seconds: int) -> str:
    seconds = int(seconds)
    hour, remainder = divmod(seconds, 3600)
    minute, second = divmod(remainder, 60)
    if second:
        return f"{hour:02d}:{minute:02d}:{second:02d}"
    return f"{hour:02d}:{minute:02d}"


def parse_days(expression: str | None) -> list[int]:
    if expression is None or not str(expression).strip():
        return [1, 2, 3, 4, 5, 6, 7]
    tokens = [
        part.strip()
        for part in re.split(r"[,，\s]+", str(expression).strip())
        if part.strip()
    ]
    selected: set[int] = set()
    for token in tokens:
        key = token.lower()
        if key in DAY_ALIASES:
            selected.update(DAY_ALIASES[key])
            continue
        if re.fullmatch(r"[1-7]", key):
            selected.add(int(key))
            continue
        raise UsageError(
            f"无法识别星期 {token!r}。可用：daily、workdays、weekends，"
            "或 sun/mon/tue/wed/thu/fri/sat、周日/周一…周六，也可用数字 1–7（1=周日）。"
        )
    if not selected:
        raise UsageError("请至少指定一个星期。")
    return sorted(selected)


def parse_meal_spec(spec: str) -> dict[str, Any]:
    text = str(spec).strip()
    if "=" in text:
        time_text, portion_text = text.split("=", 1)
    elif ":" in text and text.count(":") >= 2:
        time_text, portion_text = text.rsplit(":", 1)
    else:
        raise UsageError(
            f"餐次 {spec!r} 格式不正确，请使用 HH:MM=份数，例如 08:00=1。"
        )
    seconds = parse_hhmm(time_text)
    try:
        portions = int(str(portion_text).strip())
    except ValueError as exc:
        raise UsageError(f"份数 {portion_text!r} 应为整数。") from exc
    if portions < 1 or portions > MAX_PORTIONS:
        raise UsageError(f"每餐份数应在 1–{MAX_PORTIONS} 之间，收到 {portions}。")
    return {
        "time": format_seconds(seconds),
        "seconds": seconds,
        "portions": portions,
    }


def parse_meal_specs(specs: list[str]) -> list[dict[str, Any]]:
    meals = [parse_meal_spec(spec) for spec in specs]
    seen: set[int] = set()
    for meal in meals:
        if meal["seconds"] in seen:
            raise UsageError(f"同一天内时间 {meal['time']} 重复。")
        seen.add(meal["seconds"])
    meals.sort(key=lambda item: item["seconds"])
    return meals


def integer(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def factor_from_detail(detail: dict[str, Any]) -> int:
    settings = detail.get("settings") if isinstance(detail.get("settings"), dict) else {}
    factor = integer(settings.get("factor"), 0)
    if factor <= 0:
        factor = integer(detail.get("factor"), 0)
    if factor <= 0:
        raise PetkitError(
            "missing_factor",
            "设备详情中没有返回每份克数（settings.factor），无法把份数换算成克数。",
        )
    return factor


def portions_from_grams(amount: int, factor: int) -> int | float:
    if amount % factor == 0:
        return amount // factor
    return round(amount / factor, 2)


def normalize_existing_item(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise PetkitError("invalid_plan", "定时计划里出现了无法识别的餐次条目。")
    time_value = integer(item.get("time"), -1)
    if time_value < 0 or time_value >= 86400:
        raise PetkitError(
            "invalid_plan", f"定时计划中存在无效时间值：{item.get('time')!r}。"
        )
    item_id = item.get("id")
    if item_id in (None, "", 0, "0"):
        item_id = time_value
    return {
        "amount": integer(item.get("amount"), 0),
        "amount1": integer(item.get("amount1"), 0),
        "amount2": integer(item.get("amount2"), 0),
        "time": time_value,
        "id": item_id,
        "name": item.get("name") or "",
        "petAmount": item.get("petAmount") or [],
    }


def empty_plan() -> dict[int, dict[str, Any]]:
    return {
        weekday: {"suspended": 0, "items": []}
        for weekday in range(1, 8)
    }


def plan_to_model(raw_plan: Any) -> dict[int, dict[str, Any]]:
    if isinstance(raw_plan, str):
        try:
            raw_plan = json.loads(raw_plan)
        except ValueError as exc:
            raise PetkitError("invalid_plan", "定时计划响应不是有效 JSON。") from exc
    if raw_plan is None:
        return empty_plan()
    if isinstance(raw_plan, dict):
        raw_days = raw_plan.get("feedDailyList")
        if raw_days is None:
            raw_days = raw_plan.get("feed_daily_list")
    elif isinstance(raw_plan, list):
        raw_days = raw_plan
    else:
        raise PetkitError("invalid_plan", "定时计划响应格式无法识别。")
    if isinstance(raw_days, str):
        try:
            raw_days = json.loads(raw_days)
        except ValueError as exc:
            raise PetkitError("invalid_plan", "feedDailyList 不是有效 JSON。") from exc
    if raw_days is None:
        return empty_plan()
    if not isinstance(raw_days, list):
        raise PetkitError("invalid_plan", "feedDailyList 应为列表。")

    days = empty_plan()
    seen: set[int] = set()
    for raw_day in raw_days:
        if not isinstance(raw_day, dict):
            raise PetkitError("invalid_plan", "定时计划中存在格式不正确的日期条目。")
        try:
            weekday = int(str(raw_day.get("repeats", "")).strip())
        except ValueError as exc:
            raise PetkitError(
                "invalid_plan", f"无法识别日期条目的 repeats：{raw_day.get('repeats')!r}。"
            ) from exc
        if weekday not in WEEKDAY_LABELS or weekday in seen:
            raise PetkitError(
                "invalid_plan", f"定时计划中的 repeats 值异常或重复：{weekday}。"
            )
        seen.add(weekday)
        raw_items = raw_day.get("items") or []
        if not isinstance(raw_items, list):
            raise PetkitError("invalid_plan", "某一天的 items 不是列表。")
        days[weekday] = {
            "suspended": 1 if integer(raw_day.get("suspended"), 0) else 0,
            "items": [normalize_existing_item(item) for item in raw_items],
        }
    return days


def serialize_plan(
    days: dict[int, dict[str, Any]],
    device_id: int,
    device_type_id: int,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for weekday in range(1, 8):
        day = days[weekday]
        items: list[dict[str, Any]] = []
        for raw_item in day["items"]:
            item = normalize_existing_item(raw_item)
            items.append(
                {
                    "amount": item["amount"],
                    "amount1": item["amount1"],
                    "amount2": item["amount2"],
                    "deviceId": device_id,
                    "deviceType": device_type_id,
                    "id": item["id"],
                    "name": item["name"],
                    "petAmount": item["petAmount"],
                    "time": item["time"],
                }
            )
        items.sort(key=lambda entry: entry["time"])
        total_amount = sum(entry["amount"] for entry in items)
        result.append(
            {
                "count": len(items),
                "items": items,
                "repeats": str(weekday),
                "suspended": 1 if day.get("suspended") else 0,
                "totalAmount": total_amount,
                "totalAmount1": sum(entry["amount1"] for entry in items),
                "totalAmount2": sum(entry["amount2"] for entry in items),
            }
        )
    return result


def new_plan_item(
    seconds: int,
    grams: int,
    *,
    template: dict[str, Any] | None = None,
) -> dict[str, Any]:
    template = template or {}
    return {
        "amount": grams,
        "amount1": integer(template.get("amount1"), 0),
        "amount2": integer(template.get("amount2"), 0),
        "time": seconds,
        "id": seconds,
        "name": template.get("name") or "",
        "petAmount": template.get("petAmount") or [],
    }


def plan_signature(days: dict[int, dict[str, Any]], selected: list[int]) -> list[Any]:
    signature: list[Any] = []
    for weekday in selected:
        items = sorted(
            (
                int(item["time"]),
                int(item["amount"]),
                int(item.get("amount1", 0)),
                int(item.get("amount2", 0)),
            )
            for item in days[weekday]["items"]
        )
        signature.append((weekday, bool(days[weekday].get("suspended")), items))
    return signature


def compose_day_label(weekdays: list[int]) -> str:
    ordered = sorted(weekdays)
    if ordered == [1, 2, 3, 4, 5, 6, 7]:
        return "每天"
    if ordered == [2, 3, 4, 5, 6]:
        return "工作日"
    if ordered == [1, 7]:
        return "周末"
    return "、".join(WEEKDAY_LABELS[day] for day in ordered)


def describe_plan(
    days: dict[int, dict[str, Any]], factor: int
) -> tuple[list[dict[str, Any]], str]:
    day_payloads: list[dict[str, Any]] = []
    for weekday in range(1, 8):
        day = days[weekday]
        meals: list[dict[str, Any]] = []
        for item in sorted(day["items"], key=lambda entry: int(entry["time"])):
            grams = int(item["amount"])
            meals.append(
                {
                    "time": format_seconds(int(item["time"])),
                    "seconds": int(item["time"]),
                    "portions": portions_from_grams(grams, factor),
                    "grams": grams,
                    "id": item.get("id"),
                }
            )
        day_payloads.append(
            {
                "weekday": weekday,
                "label": WEEKDAY_LABELS[weekday],
                "suspended": bool(day.get("suspended")),
                "meals": meals,
            }
        )

    groups: dict[tuple[Any, ...], list[int]] = {}
    for day in day_payloads:
        key = (
            day["suspended"],
            tuple((meal["seconds"], meal["grams"]) for meal in day["meals"]),
        )
        groups.setdefault(key, []).append(day["weekday"])

    lines: list[str] = []
    for key, weekdays in groups.items():
        suspended, meal_key = key
        label = compose_day_label(weekdays)
        if suspended:
            label += "（已暂停）"
        if not meal_key:
            lines.append(f"{label}：无定时餐次")
            continue
        rendered: list[str] = []
        for seconds, grams in meal_key:
            portions = portions_from_grams(grams, factor)
            approx = "约 " if isinstance(portions, float) else ""
            rendered.append(
                f"{format_seconds(seconds)} × {approx}{portions} 份（{grams}g）"
            )
        lines.append(f"{label}：{'、'.join(rendered)}")
    return day_payloads, "\n".join(lines) if lines else "当前没有定时出粮计划。"


def paused_days(days: dict[int, dict[str, Any]]) -> list[int]:
    return [
        weekday
        for weekday in range(1, 8)
        if days[weekday].get("suspended")
    ]


def paused_note(days: dict[int, dict[str, Any]]) -> str:
    paused = paused_days(days)
    if not paused:
        return ""
    labels = "、".join(WEEKDAY_LABELS[weekday] for weekday in paused)
    return (
        f"\n注意：{labels}的定时计划处于暂停状态（suspended=1），"
        "本次保存不会自动恢复；如需恢复正常出粮，请先在 P*KIT App 中恢复计划。"
    )


def list_d4_devices(client: PetkitClient) -> list[dict[str, Any]]:
    families = client.protected_call("GET", "group/family/list")
    if not isinstance(families, list):
        raise PetkitError("invalid_response", "设备列表响应格式不正确。")
    found: dict[int, dict[str, Any]] = {}
    for family in families:
        if not isinstance(family, dict):
            continue
        for device in family.get("deviceList") or []:
            if not isinstance(device, dict):
                continue
            try:
                current_id = int(device.get("deviceId"))
            except (TypeError, ValueError):
                continue
            if str(device.get("deviceType") or "").upper() != "D4":
                continue
            found[current_id] = {
                "id": current_id,
                "name": str(device.get("deviceName") or f"D4-{current_id}"),
                "type": "D4",
                "type_id": integer(device.get("type"), 11),
            }
    return [found[key] for key in sorted(found)]


def resolve_device(
    client: PetkitClient, device_id: int | None
) -> dict[str, Any]:
    devices = list_d4_devices(client)
    if device_id is not None:
        for device in devices:
            if device["id"] == int(device_id):
                return device
        raise PetkitError(
            "device_not_found",
            f"账号下没有找到 ID 为 {device_id} 的 D4 喂食机。",
            details={"devices": devices},
        )
    if len(devices) == 1:
        return devices[0]
    if not devices:
        raise PetkitError("no_device", "账号下没有找到 D4 喂食机。")
    raise UsageError(
        "账号下有多台 D4 喂食机，请用 --device-id 指定其中一台。",
        details={"devices": devices},
    )


def fetch_device_detail(client: PetkitClient, device_id: int) -> dict[str, Any]:
    detail = client.protected_call(
        "POST", "d4/device_detail", form={"id": str(device_id)}
    )
    if not isinstance(detail, dict):
        raise PetkitError("invalid_response", "设备详情响应格式不正确。")
    return detail


def fetch_plan(client: PetkitClient, device_id: int) -> dict[int, dict[str, Any]]:
    raw_plan = client.protected_call(
        "POST", "d4/feed", params={"deviceId": str(device_id)}
    )
    return plan_to_model(raw_plan)


def save_plan(
    client: PetkitClient,
    device: dict[str, Any],
    days: dict[int, dict[str, Any]],
) -> None:
    payload = serialize_plan(days, device["id"], device["type_id"])
    client.protected_call(
        "POST",
        "d4/saveFeed",
        form={
            "deviceId": str(device["id"]),
            "feedDailyList": json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ),
        },
    )


def device_payload(device: dict[str, Any], detail: dict[str, Any], factor: int) -> dict[str, Any]:
    return {
        "id": device["id"],
        "name": str(detail.get("name") or device["name"]),
        "type": device["type"],
        "factor": factor,
        "gramsPerPortion": factor,
        "timezone": str(detail.get("locale") or ""),
    }


def persist_last_device(client: PetkitClient, device_id: int) -> None:
    if client.state.get("lastDeviceId") == device_id:
        return
    client.state["lastDeviceId"] = device_id
    client.store.save(client.state)


def session_expiry_payload(client: PetkitClient) -> dict[str, Any]:
    session = client.state.get("session") if isinstance(client.state, dict) else {}
    expires_at = session.get("expiresAt") if isinstance(session, dict) else None
    return {
        "expiresAt": expires_at,
        "expiresAtLocal": format_local_datetime(expires_at, client.timezone),
    }


def verify_saved(
    client: PetkitClient,
    device: dict[str, Any],
    expected_days: dict[int, dict[str, Any]],
    selected: list[int],
) -> dict[int, dict[str, Any]]:
    actual_days = fetch_plan(client, device["id"])
    expected = plan_signature(expected_days, selected)
    actual = plan_signature(actual_days, selected)
    if actual != expected:
        raise PetkitError(
            "verification_failed",
            "已提交保存，但重新读取的定时计划与预期不一致，请用 plan show 核对。",
            exit_code=EXIT_VERIFY_FAILED,
            details={"expected": expected, "actual": actual},
        )
    return actual_days


def command_login(args: argparse.Namespace) -> dict[str, Any]:
    store = StateStore()
    try:
        existing = store.load()
    except StateError:
        # A corrupt state file must not prevent re-authentication; a successful
        # login atomically replaces it with a fresh state document.
        existing = {"version": STATE_VERSION, "session": None}
    tz_name = validate_timezone(
        os.environ.get(TIMEZONE_ENV, "").strip()
        or args.timezone
        or str(existing.get("timezone") or DEFAULT_TIMEZONE)
    )
    username = (args.username or "").strip()
    password_stdin = bool(args.password_stdin)
    if not username:
        if not sys.stdin.isatty():
            raise UsageError(
                "login 需要交互式终端来输入账号。请在终端直接运行 login 命令，"
                "或仅对受控自动化使用 --username 与 --password-stdin。"
            )
        username = input("P*KIT 账号（手机号/邮箱）：").strip()
    if not username:
        raise UsageError("账号不能为空。")

    if password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        if not sys.stdin.isatty():
            raise UsageError(
                "请输入密码时需要在交互式终端中运行 login（输入不回显）。"
            )
        import getpass

        password = getpass.getpass("P*KIT 密码（输入时不回显）：")
    if not password:
        raise UsageError("密码不能为空。")

    os.environ[TIMEZONE_ENV] = tz_name
    client = PetkitClient(store, existing)
    session = client.login(username, password)
    expires_local = format_local_datetime(session.get("expiresAt"), tz_name)
    return {
        "ok": True,
        "action": "login",
        "message": (
            f"登录成功。账号 {mask_account(username)} 的会话有效期至 "
            f"{expires_local or '服务器指定时间'}；密码未保存。"
        ),
        "account": {"username": mask_account(username), "userId": session.get("userId")},
        "expiresAt": session.get("expiresAt"),
        "expiresAtLocal": expires_local,
        "stateDirectory": str(store.directory),
    }


def build_client() -> PetkitClient:
    store = StateStore()
    return PetkitClient(store, store.load())


def command_devices(_args: argparse.Namespace) -> dict[str, Any]:
    client = build_client()
    devices = [
        {"id": device["id"], "name": device["name"], "type": device["type"]}
        for device in list_d4_devices(client)
    ]
    return {
        "ok": True,
        "action": "devices",
        "devices": devices,
        "message": (
            f"找到 {len(devices)} 台 D4 喂食机。"
            if devices
            else "账号下没有找到 D4 喂食机。"
        ),
        "session": session_expiry_payload(client),
    }


def command_plan_show(args: argparse.Namespace) -> dict[str, Any]:
    client = build_client()
    device = resolve_device(client, args.device_id)
    persist_last_device(client, device["id"])
    detail = fetch_device_detail(client, device["id"])
    factor = factor_from_detail(detail)
    days = fetch_plan(client, device["id"])
    day_payloads, description = describe_plan(days, factor)
    detail_payload = device_payload(device, detail, factor)
    return {
        "ok": True,
        "action": "plan.show",
        "device": detail_payload,
        "days": day_payloads,
        "summary": description,
        "pausedDays": paused_days(days),
        "pausedNote": paused_note(days).strip(),
        "message": f"{detail_payload['name']} 当前定时计划：\n{description}",
        "session": session_expiry_payload(client),
    }


def command_plan_set(args: argparse.Namespace) -> dict[str, Any]:
    selected = parse_days(args.days)
    meals = parse_meal_specs(args.meal or [])
    if not meals:
        raise UsageError("plan set 至少需要一个 --meal HH:MM=份数；清空计划请用 plan clear。")
    client = build_client()
    device = resolve_device(client, args.device_id)
    persist_last_device(client, device["id"])
    detail = fetch_device_detail(client, device["id"])
    factor = factor_from_detail(detail)
    days = fetch_plan(client, device["id"])
    for weekday in selected:
        days[weekday]["items"] = [
            new_plan_item(meal["seconds"], meal["portions"] * factor)
            for meal in meals
        ]
    save_plan(client, device, days)
    actual_days = verify_saved(client, device, days, selected)
    day_payloads, description = describe_plan(actual_days, factor)
    detail_payload = device_payload(device, detail, factor)
    label = compose_day_label(selected)
    rendered = "、".join(
        f"{meal['time']} × {meal['portions']} 份（{meal['portions'] * factor}g）"
        for meal in meals
    )
    return {
        "ok": True,
        "action": "plan.set",
        "device": detail_payload,
        "changedDays": selected,
        "days": day_payloads,
        "summary": description,
        "pausedDays": paused_days(actual_days),
        "pausedNote": paused_note(actual_days).strip(),
        "message": (
            f"已保存并核对 {detail_payload['name']} 的定时计划：{label} -> {rendered}。\n"
            f"当前完整计划：\n{description}{paused_note(actual_days)}"
        ),
        "session": session_expiry_payload(client),
    }


def command_plan_change(args: argparse.Namespace) -> dict[str, Any]:
    old_seconds = parse_hhmm(args.from_time)
    new_seconds = parse_hhmm(args.to_time) if args.to_time else old_seconds
    if args.to_time is None and args.portions is None:
        raise UsageError("plan change 至少要修改时间（--to）或份数（--portions）中的一项。")
    if args.portions is not None and (
        args.portions < 1 or args.portions > MAX_PORTIONS
    ):
        raise UsageError(f"每餐份数应在 1–{MAX_PORTIONS} 之间，收到 {args.portions}。")
    explicit_days = args.days is not None
    selected = parse_days(args.days)
    client = build_client()
    device = resolve_device(client, args.device_id)
    persist_last_device(client, device["id"])
    detail = fetch_device_detail(client, device["id"])
    factor = factor_from_detail(detail)
    days = fetch_plan(client, device["id"])

    matching = [
        weekday
        for weekday in selected
        if any(int(item["time"]) == old_seconds for item in days[weekday]["items"])
    ]
    if explicit_days:
        missing = [WEEKDAY_LABELS[weekday] for weekday in selected if weekday not in matching]
        if missing:
            raise UsageError(
                f"{'、'.join(missing)} 的定时计划中没有 {format_seconds(old_seconds)} 这一餐，未做修改。"
            )
        target_days = selected
    else:
        if not matching:
            raise UsageError(
                f"定时计划中没有 {format_seconds(old_seconds)} 这一餐，未做修改。"
            )
        target_days = matching

    if new_seconds != old_seconds:
        for weekday in target_days:
            if any(int(item["time"]) == new_seconds for item in days[weekday]["items"]):
                raise UsageError(
                    f"{WEEKDAY_LABELS[weekday]} 已存在 {format_seconds(new_seconds)} 的餐次，未做修改。"
                )

    for weekday in target_days:
        items = days[weekday]["items"]
        for index, item in enumerate(items):
            if int(item["time"]) != old_seconds:
                continue
            if args.portions is not None:
                item["amount"] = args.portions * factor
            item["time"] = new_seconds
            item["id"] = new_seconds
            items[index] = item
            break
        items.sort(key=lambda entry: int(entry["time"]))

    save_plan(client, device, days)
    actual_days = verify_saved(client, device, days, target_days)
    day_payloads, description = describe_plan(actual_days, factor)
    detail_payload = device_payload(device, detail, factor)
    pieces: list[str] = []
    if new_seconds != old_seconds:
        pieces.append(f"时间 {format_seconds(old_seconds)} → {format_seconds(new_seconds)}")
    if args.portions is not None:
        pieces.append(f"份数 → {args.portions} 份（{args.portions * factor}g）")
    label = compose_day_label(target_days)
    return {
        "ok": True,
        "action": "plan.change",
        "device": detail_payload,
        "changedDays": target_days,
        "days": day_payloads,
        "summary": description,
        "pausedDays": paused_days(actual_days),
        "pausedNote": paused_note(actual_days).strip(),
        "message": (
            f"已保存并核对 {detail_payload['name']} 的变更（{label}）：{'，'.join(pieces)}。\n"
            f"当前完整计划：\n{description}{paused_note(actual_days)}"
        ),
        "session": session_expiry_payload(client),
    }


def command_plan_remove(args: argparse.Namespace) -> dict[str, Any]:
    target_seconds = parse_hhmm(args.time)
    explicit_days = args.days is not None
    selected = parse_days(args.days)
    client = build_client()
    device = resolve_device(client, args.device_id)
    persist_last_device(client, device["id"])
    detail = fetch_device_detail(client, device["id"])
    factor = factor_from_detail(detail)
    days = fetch_plan(client, device["id"])
    matching = [
        weekday
        for weekday in selected
        if any(int(item["time"]) == target_seconds for item in days[weekday]["items"])
    ]
    if not matching:
        raise UsageError(
            f"定时计划中没有 {format_seconds(target_seconds)} 这一餐，未做修改。"
        )
    if explicit_days:
        missing = [WEEKDAY_LABELS[weekday] for weekday in selected if weekday not in matching]
        if missing:
            raise UsageError(
                f"{'、'.join(missing)} 的定时计划中没有 {format_seconds(target_seconds)} 这一餐，未做修改。"
            )
        target_days = selected
    else:
        target_days = matching
    for weekday in target_days:
        days[weekday]["items"] = [
            item
            for item in days[weekday]["items"]
            if int(item["time"]) != target_seconds
        ]
    save_plan(client, device, days)
    actual_days = verify_saved(client, device, days, target_days)
    day_payloads, description = describe_plan(actual_days, factor)
    detail_payload = device_payload(device, detail, factor)
    return {
        "ok": True,
        "action": "plan.remove",
        "device": detail_payload,
        "changedDays": target_days,
        "days": day_payloads,
        "summary": description,
        "pausedDays": paused_days(actual_days),
        "pausedNote": paused_note(actual_days).strip(),
        "message": (
            f"已删除 {detail_payload['name']} 在{compose_day_label(target_days)}的 "
            f"{format_seconds(target_seconds)} 餐次，并重新读取核对。\n"
            f"当前完整计划：\n{description}{paused_note(actual_days)}"
        ),
        "session": session_expiry_payload(client),
    }


def command_plan_clear(args: argparse.Namespace) -> dict[str, Any]:
    if not args.yes:
        raise UsageError("plan clear 会清空所选日期的全部定时餐次，请确认后加 --yes。")
    selected = parse_days(args.days)
    client = build_client()
    device = resolve_device(client, args.device_id)
    persist_last_device(client, device["id"])
    detail = fetch_device_detail(client, device["id"])
    factor = factor_from_detail(detail)
    days = fetch_plan(client, device["id"])
    for weekday in selected:
        days[weekday]["items"] = []
    save_plan(client, device, days)
    actual_days = verify_saved(client, device, days, selected)
    day_payloads, description = describe_plan(actual_days, factor)
    detail_payload = device_payload(device, detail, factor)
    return {
        "ok": True,
        "action": "plan.clear",
        "device": detail_payload,
        "changedDays": selected,
        "days": day_payloads,
        "summary": description,
        "pausedDays": paused_days(actual_days),
        "pausedNote": paused_note(actual_days).strip(),
        "message": (
            f"已清空 {detail_payload['name']} 在{compose_day_label(selected)}的定时餐次，并重新读取核对。\n"
            f"当前完整计划：\n{description}{paused_note(actual_days)}"
        ),
        "session": session_expiry_payload(client),
    }


def command_feed_now(args: argparse.Namespace) -> dict[str, Any]:
    if not args.yes:
        raise UsageError("立即出粮是物理动作，请确认用户明确要求出粮后再加 --yes。")
    if args.portions < 1 or args.portions > MAX_PORTIONS:
        raise UsageError(f"每餐份数应在 1–{MAX_PORTIONS} 之间，收到 {args.portions}。")
    client = build_client()
    device = resolve_device(client, args.device_id)
    persist_last_device(client, device["id"])
    detail = fetch_device_detail(client, device["id"])
    factor = factor_from_detail(detail)
    grams = args.portions * factor
    device_tz = str(detail.get("locale") or client.timezone)
    try:
        ZoneInfo(device_tz)
    except ZoneInfoNotFoundError:
        device_tz = client.timezone
    day = datetime.now(ZoneInfo(device_tz)).strftime("%Y%m%d")
    result = client.protected_call(
        "POST",
        "d4/saveDailyFeed",
        form={
            "day": day,
            "deviceId": str(device["id"]),
            "name": "",
            "time": "-1",
            "amount": str(grams),
        },
    )
    name = str(detail.get("name") or device["name"])
    item: dict[str, Any] = {}
    if isinstance(result, dict):
        for key in ("id", "time", "amount", "src", "status", "isExecuted"):
            if key in result:
                item[key] = result[key]
    return {
        "ok": True,
        "action": "feed_now",
        "device": device_payload(device, detail, factor),
        "portions": args.portions,
        "grams": grams,
        "item": item,
        "message": (
            f"已向「{name}」提交立即出粮 {args.portions} 份（{grams}g）。"
            "这是立即出粮，不会修改定时计划。"
        ),
        "session": session_expiry_payload(client),
    }


def build_parser() -> JsonArgumentParser:
    parser = JsonArgumentParser(
        prog="petkit_feeder.py",
        description="P*KIT D4 喂食机定时出粮工具（计划、份数、立即出粮、登录过期提示）",
    )
    subparsers = parser.add_subparsers(
        dest="command", required=True, parser_class=JsonArgumentParser
    )

    login = subparsers.add_parser(
        "login", help="登录 P*KIT 账号（建议在交互式终端中运行，密码不回显）"
    )
    login.add_argument("--username", help="P*KIT 账号；省略时在终端提示输入")
    login.add_argument(
        "--password-stdin",
        action="store_true",
        help="仅用于受控自动化：从标准输入读取一行密码；日常使用请交互输入",
    )
    login.add_argument(
        "--timezone", help=f"IANA 时区，默认 {DEFAULT_TIMEZONE}（也可用 {TIMEZONE_ENV}）"
    )
    login.set_defaults(handler=command_login)

    devices = subparsers.add_parser("devices", help="列出账号下的 D4 喂食机")
    devices.set_defaults(handler=command_devices)

    plan = subparsers.add_parser("plan", help="查看或修改每一定时餐次")
    plan_sub = plan.add_subparsers(
        dest="plan_command", required=True, parser_class=JsonArgumentParser
    )

    show = plan_sub.add_parser("show", help="读取当前定时计划")
    show.add_argument("--device-id", type=int, help="D4 设备 ID；只有一台时可省略")
    show.set_defaults(handler=command_plan_show)

    set_parser = plan_sub.add_parser(
        "set", help="替换所选日期的全部餐次（其他日期保持不变）"
    )
    set_parser.add_argument("--device-id", type=int, help="D4 设备 ID")
    set_parser.add_argument(
        "--days",
        help="daily（默认）、workdays、weekends，或周一到周日列表（1=周日）",
    )
    set_parser.add_argument(
        "--meal",
        action="append",
        metavar="HH:MM=份数",
        help="可重复，例如 --meal 08:00=1 --meal 18:00=2",
    )
    set_parser.set_defaults(handler=command_plan_set)

    change = plan_sub.add_parser(
        "change", help="修改已有餐次的时间或份数，保留其他餐次"
    )
    change.add_argument("--device-id", type=int, help="D4 设备 ID")
    change.add_argument("--from", dest="from_time", required=True, help="要修改的现有时间 HH:MM")
    change.add_argument("--to", dest="to_time", help="新时间 HH:MM；只改份数时可省略")
    change.add_argument(
        "--portions", type=int, help=f"新份数（1–{MAX_PORTIONS}）；只改时间时可省略"
    )
    change.add_argument(
        "--days",
        help="限定日期（默认修改所有包含 --from 餐次的日期；显式指定时每天都必须存在）",
    )
    change.set_defaults(handler=command_plan_change)

    remove = plan_sub.add_parser("remove", help="删除一个已有餐次")
    remove.add_argument("--device-id", type=int, help="D4 设备 ID")
    remove.add_argument("--time", required=True, help="要删除的时间 HH:MM")
    remove.add_argument(
        "--days",
        help="限定日期（默认删除所有包含该餐次的日期；显式指定时每天都必须存在）",
    )
    remove.set_defaults(handler=command_plan_remove)

    clear = plan_sub.add_parser(
        "clear", help="清空所选日期的全部餐次（必须加 --yes）"
    )
    clear.add_argument("--device-id", type=int, help="D4 设备 ID")
    clear.add_argument("--days", help="daily（默认）、workdays、weekends 或日期列表")
    clear.add_argument("--yes", action="store_true", help="确认清空所选日期")
    clear.set_defaults(handler=command_plan_clear)

    feed_now = subparsers.add_parser(
        "feed-now", help="立即出粮（必须加 --yes，不会改动定时计划）"
    )
    feed_now.add_argument("--device-id", type=int, help="D4 设备 ID")
    feed_now.add_argument("--portions", type=int, required=True, help="立即出粮份数（1–5）")
    feed_now.add_argument("--yes", action="store_true", help="确认立即出粮")
    feed_now.set_defaults(handler=command_feed_now)
    return parser


def emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        result = args.handler(args)
        emit(result)
        return EXIT_OK
    except PetkitError as exc:
        payload: dict[str, Any] = {
            "ok": False,
            "error": exc.code,
            "message": exc.message,
        }
        payload.update(exc.details)
        emit(payload)
        return exc.exit_code
    except KeyboardInterrupt:
        emit({"ok": False, "error": "interrupted", "message": "操作已取消。"})
        return 130
    except BrokenPipeError:
        return EXIT_OK
    except Exception as exc:  # Avoid dumping request objects or secrets.
        emit(
            {
                "ok": False,
                "error": "internal_error",
                "message": f"内部错误（{type(exc).__name__}）。请检查 Python 版本和状态文件权限。",
            }
        )
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
