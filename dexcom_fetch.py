#!/usr/bin/env python3
"""Fetch latest Dexcom Share glucose. Credentials loaded from a JSON file only."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import NoReturn, TypeGuard

APP_ID = "d89443d2-327c-4a6f-89e5-496bbb0317db"
HOSTS = {
    "us": "https://share2.dexcom.com",
    "ous": "https://shareous1.dexcom.com",
}
USER_AGENT = "Dexcom Share/3.0.2.11"
NULL_SESSION = "00000000-0000-0000-0000-000000000000"
_UUID_TEXT = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
SESSION_RE = re.compile(rf"^{_UUID_TEXT}$")
UUID_IN_TEXT_RE = re.compile(_UUID_TEXT)
PLACEHOLDER_ACCOUNTS = {
    "your-dexcom-share-username",
    "your-username",
    "username",
    "account",
}
PLACEHOLDER_PASSWORDS = {
    "your-dexcom-share-password",
    "your-password",
    "password",
    "changeme",
}
MAX_CREDENTIAL_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 1 * 1024 * 1024
PRIVATE_MODE_MASK = 0o077
# Per-op socket timeout alone is not enough: a peer that trickles a few bytes
# within each timeout window can stall body reads indefinitely. Bound each HTTP
# exchange (connect + headers + body) with a wall-clock deadline.
REQUEST_TIMEOUT_SEC = 12.0
REQUEST_DEADLINE_SEC = 20.0
READ_CHUNK_BYTES = 8192
# A Share clock a few minutes ahead of this machine is skew, not a future
# reading. Further ahead is not a usable timestamp.
FUTURE_TOLERANCE_SEC = 300
# Back off after a rejected login so a short refresh interval cannot lock the account.
LOGIN_BACKOFF_SEC = 90
NETWORK_BACKOFF_SEC = 30
SOURCE_TAG_STATES = ("missing", "invalid", "too_large", "unreadable")


class PrivateReadError(Exception):
    def __init__(self, tag: str, message: str):
        self.tag = tag
        self.message = message
        super().__init__(message)


class CredentialError(Exception):
    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


def _redact(message: str, *secrets: str) -> str:
    """Strip credential material and session ids from a user-visible error."""
    redacted = message
    for secret in secrets:
        if isinstance(secret, str) and len(secret) >= 8 and secret in redacted:
            redacted = redacted.replace(secret, "****")
    return UUID_IN_TEXT_RE.sub("****", redacted)


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects off HTTPS so a Share POST body cannot follow to cleartext."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).startswith("https://"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


urllib.request.install_opener(urllib.request.build_opener(_HttpsOnlyRedirectHandler))


def emit(payload: dict, code: int = 0) -> NoReturn:
    sys.stdout.write(json.dumps(payload, separators=(",", ":")))
    sys.stdout.write("\n")
    raise SystemExit(code)


def valid_session(session_id: object) -> TypeGuard[str]:
    if not isinstance(session_id, str):
        return False
    if session_id == NULL_SESSION:
        return False
    return bool(SESSION_RE.match(session_id))


def _read_private_bytes(path: Path, *, max_bytes: int, label: str) -> bytes:
    """Open a private regular file with O_NOFOLLOW and validate ownership/mode/size.

    Checks run on the opened descriptor so a swap after a path stat cannot
    widen what is read. Failures raise PrivateReadError and do not include
    file bytes.
    """
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except FileNotFoundError as exc:
        raise PrivateReadError("missing", f"{label} missing") from exc
    except OSError as exc:
        raise PrivateReadError("unreadable", f"Cannot open {label}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PrivateReadError("unreadable", f"{label} must be a regular file")
        if info.st_uid != os.getuid():
            raise PrivateReadError("unreadable", f"{label} must be owned by the current user")
        if info.st_nlink != 1:
            raise PrivateReadError("unreadable", f"{label} must have exactly one hard link")
        if stat.S_IMODE(info.st_mode) & PRIVATE_MODE_MASK:
            raise PrivateReadError("unreadable", f"{label} must not be group/world accessible")
        if info.st_size > max_bytes:
            raise PrivateReadError("too_large", f"{label} exceeds {max_bytes} byte limit")
        raw = os.read(fd, max_bytes + 1)
        if len(raw) > max_bytes:
            raise PrivateReadError("too_large", f"{label} exceeds {max_bytes} byte limit")
    finally:
        os.close(fd)
    return raw


def _read_private_file(path: Path, *, max_bytes: int, label: str) -> str:
    """Read a private file or emit a non-zero JSON error without its contents."""
    try:
        raw = _read_private_bytes(path, max_bytes=max_bytes, label=label)
    except PrivateReadError as exc:
        emit({"ok": False, "error": exc.message}, 2)
    try:
        return raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        emit({"ok": False, "error": f"{label} is not valid UTF-8"}, 2)


def _deadline_remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Request deadline exceeded")
    return remaining


@contextmanager
def _wall_clock_deadline(seconds: float):
    """Enforce a hard wall-clock deadline around blocking socket I/O.

    urllib's per-operation timeout alone cannot stop a peer that trickles a few
    bytes inside each timeout window; buffered reads keep succeeding and never
    surface TimeoutError. SIGALRM interrupts the blocked read on Linux.
    """
    seconds = float(seconds)
    if seconds <= 0:
        raise TimeoutError("Request deadline exceeded")
    if not (hasattr(signal, "setitimer") and hasattr(signal, "SIGALRM")):
        yield
        return

    def _handler(_signum, _frame):
        raise TimeoutError("Request deadline exceeded")

    previous = signal.signal(signal.SIGALRM, _handler)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, previous)


def _read_limited(
    stream,
    *,
    max_bytes: int = MAX_RESPONSE_BYTES,
    deadline: float | None = None,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        if deadline is not None:
            _deadline_remaining(deadline)
        to_read = min(READ_CHUNK_BYTES, max_bytes - total + 1)
        try:
            chunk = stream.read(to_read)
        except TimeoutError as exc:
            raise TimeoutError("Request timed out while reading response") from exc
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"Response exceeds {max_bytes} byte limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _write_private_json(path: Path, payload: dict) -> None:
    parent = path.parent
    created = not parent.exists()
    parent.mkdir(parents=True, exist_ok=True)
    try:
        if created or parent.name == "omarchy-dexcom":
            if parent.stat().st_uid == os.getuid():
                os.chmod(parent, 0o700)
    except OSError:
        pass
    data = json.dumps(payload).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_credentials(path: Path) -> dict:
    try:
        raw = _read_private_file(path, max_bytes=MAX_CREDENTIAL_BYTES, label="Credentials file")
    except UnicodeDecodeError:
        emit({"ok": False, "error": "Credentials file is not valid UTF-8"}, 2)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        emit({"ok": False, "error": "Credentials file is not valid JSON"}, 2)
    if not isinstance(data, dict):
        emit({"ok": False, "error": "Credentials file must be a JSON object"}, 2)
    account = str(data.get("accountName") or data.get("username") or "").strip()
    password = str(data.get("password") or "")
    region = str(data.get("region") or "us").strip().lower()
    application_id = str(data.get("applicationId") or APP_ID).strip() or APP_ID
    account_id = str(data.get("accountId") or "").strip()
    if not account or not password:
        emit({"ok": False, "error": "Credentials need accountName and password"}, 2)
    if account.lower() in PLACEHOLDER_ACCOUNTS or password.lower() in PLACEHOLDER_PASSWORDS:
        emit(
            {
                "ok": False,
                "error": "Edit ~/.config/omarchy/dexcom-share.json with your Dexcom Share login",
            },
            2,
        )
    if region not in HOSTS:
        emit({"ok": False, "error": "region must be us or ous"}, 2)
    return {
        "accountName": account,
        "password": password,
        "region": region,
        "applicationId": application_id,
        "accountId": account_id,
        "base": HOSTS[region],
    }


def http_json(
    url: str,
    body: dict,
    timeout: float = REQUEST_TIMEOUT_SEC,
    deadline_sec: float = REQUEST_DEADLINE_SEC,
):
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    if not url.startswith("https://"):
        return None, "Refusing non-HTTPS URL"
    deadline = time.monotonic() + max(0.1, float(deadline_sec))
    try:
        with _wall_clock_deadline(max(0.1, float(deadline_sec))):
            open_timeout = min(float(timeout), _deadline_remaining(deadline))
            with urllib.request.urlopen(request, timeout=open_timeout) as response:
                raw = _read_limited(response, deadline=deadline).decode("utf-8", errors="replace").strip()
                status = getattr(response, "status", 200)
    except ValueError as exc:
        return None, str(exc)
    except urllib.error.HTTPError as exc:
        try:
            with exc, _wall_clock_deadline(max(0.1, _deadline_remaining(deadline))):
                detail = _read_limited(exc, deadline=deadline).decode("utf-8", errors="replace").strip()
        except (ValueError, TimeoutError):
            detail = f"HTTP {exc.code}"
        message = detail or f"HTTP {exc.code}"
        if exc.code in (401, 500) and any(
            code in detail for code in ("SessionNotValid", "SessionIdNotFound")
        ):
            return None, "session_invalid"
        return None, message[:240]
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, TimeoutError):
            return None, "Request timed out"
        return None, f"Network error: {reason}"
    except TimeoutError:
        return None, "Request timed out"
    if not raw:
        return None if status >= 400 else "", None
    try:
        return json.loads(raw), None
    except json.JSONDecodeError:
        if raw.startswith('"') and raw.endswith('"'):
            return json.loads(raw), None
        return None, "Unexpected non-JSON response"


def login(creds: dict) -> str:
    # Prefer account-id auth (works for Share follower/publisher), fall back to name login.
    account_id = authenticate_account_id(creds)
    if account_id:
        session_id = login_with_id(creds, account_id)
        if session_id:
            return session_id

    url = f"{creds['base']}/ShareWebServices/Services/General/LoginPublisherAccountByName"
    body = {
        "accountName": creds["accountName"],
        "password": creds["password"],
        "applicationId": creds["applicationId"],
    }
    data, error = http_json(url, body)
    if error:
        emit(
            {
                "ok": False,
                "error": _redact(
                    f"Login failed: {error}",
                    creds.get("password", ""),
                    creds.get("accountName", ""),
                ),
                "retryAfterSec": LOGIN_BACKOFF_SEC,
            },
            1,
        )
    session_id = data if isinstance(data, str) else None
    if not valid_session(session_id):
        emit(
            {
                "ok": False,
                "error": "Login failed: check Dexcom Share username/password and region (us|ous)",
            },
            1,
        )
    return session_id


def authenticate_account_id(creds: dict) -> str | None:
    url = f"{creds['base']}/ShareWebServices/Services/General/AuthenticatePublisherAccount"
    body = {
        "accountName": creds["accountName"],
        "password": creds["password"],
        "applicationId": creds["applicationId"],
    }
    data, error = http_json(url, body)
    if error or not isinstance(data, str) or not SESSION_RE.match(data) or data == NULL_SESSION:
        return None
    return data


def login_with_id(creds: dict, account_id: str) -> str | None:
    url = f"{creds['base']}/ShareWebServices/Services/General/LoginPublisherAccountById"
    body = {
        "accountId": account_id,
        "password": creds["password"],
        "applicationId": creds["applicationId"],
    }
    data, error = http_json(url, body)
    if error or not valid_session(data):
        return None
    return data


def read_glucose(creds: dict, session_id: str, minutes: int = 1440, max_count: int = 1):
    # Share glucose endpoints accept sessionId/minutes/maxCount in a JSON POST body.
    # Keep credentials out of the URL (unlike some Share clients that use query params).
    paths = [
        "/ShareWebServices/Services/Publisher/ReadPublisherLatestGlucoseValues",
        "/ShareWebServices/Services/Subscriber/ReadSubscriberLatestGlucoseValues",
    ]
    last_error = "No recent glucose values"
    for path in paths:
        url = f"{creds['base']}{path}"
        body = {"sessionId": session_id, "minutes": int(minutes), "maxCount": int(max_count)}
        data, error = http_json(url, body)
        if error == "session_invalid":
            return None, "session_invalid"
        if error:
            # 404 means this account role does not expose that endpoint.
            if "HTTP 404" in error or '"Code":"ResourceNotFound"' in error or "ResourceNotFound" in error:
                last_error = error
                continue
            return None, error
        if data == "" or data is None:
            last_error = "Empty glucose response"
            continue
        if not isinstance(data, list):
            last_error = "Unexpected glucose response"
            continue
        if not data:
            last_error = "No recent glucose values"
            continue
        return data, None
    return None, last_error


def parse_stamp(entry: dict) -> tuple[int | None, int]:
    """Return ``(epoch_seconds, age_seconds)`` for a Share glucose entry.

    Prefer WT, then ST, then DT. Share encodes these as ``Date(milliseconds)``
    with an optional numeric zone suffix; the milliseconds are already a UTC
    epoch, so the suffix is not applied again. A missing or unparseable stamp
    returns ``(None, -1)``. The current time is never substituted. A stamp more
    than ``FUTURE_TOLERANCE_SEC`` ahead of this machine is skipped so a later
    field can still supply a usable time.
    """
    now = int(time.time())
    for key in ("WT", "ST", "DT"):
        value = entry.get(key)
        if not isinstance(value, str):
            continue
        match = re.search(r"Date\((\d+)(?:[+-]\d{4})?\)", value)
        if not match:
            continue
        number = int(match.group(1))
        # Share sends UTC epoch milliseconds. A 10-digit value is already seconds.
        stamped = number if number < 100_000_000_000 else number // 1000
        if stamped <= 0:
            continue
        # A future WT must not hide a usable ST or DT.
        if stamped - now > FUTURE_TOLERANCE_SEC:
            continue
        return stamped, max(0, now - stamped)
    return None, -1


def normalize_entry(entry: dict) -> dict | None:
    mgdl = entry.get("Value")
    if mgdl is None:
        return None
    try:
        mgdl_int = int(mgdl)
    except (TypeError, ValueError):
        return None
    trend = entry.get("Trend")
    if trend is None:
        trend = entry.get("TrendArrow") or "None"
    stamped_at, age_sec = parse_stamp(entry)
    if stamped_at is None:
        return {
            "mgdl": mgdl_int,
            "trend": trend,
            "stampedAt": "",
            "ageSec": -1,
            "epochSec": None,
        }
    return {
        "mgdl": mgdl_int,
        "trend": trend,
        "stampedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamped_at)),
        "ageSec": age_sec,
        "epochSec": stamped_at,
    }


def normalize(entries: list) -> dict:
    points = []
    for entry in entries:
        point = normalize_entry(entry)
        if point is not None:
            points.append(point)
    if not points:
        emit({"ok": False, "error": "Glucose value missing"}, 1)
    # Stamped rows are sorted by time for the chart, independent of Share's
    # row order. Any untimed row might be newer than the newest stamp, and
    # without a clock we cannot tell, so the live value stays unknown and the
    # stamped rows are kept only as history.
    stamped_points = [point for point in points if point["epochSec"] is not None]
    unstamped_points = [point for point in points if point["epochSec"] is None]
    stamped_points.sort(key=lambda item: item["epochSec"])
    deduped: list[dict] = []
    for point in stamped_points:
        if deduped and deduped[-1]["epochSec"] == point["epochSec"]:
            deduped[-1] = point
        else:
            deduped.append(point)
    stamped_points = deduped
    if unstamped_points:
        return {
            "ok": True,
            "mgdl": unstamped_points[0]["mgdl"],
            "trend": unstamped_points[0]["trend"],
            "stampedAt": "",
            "ageSec": -1,
            "epochSec": None,
            "history": stamped_points,
        }
    latest = stamped_points[-1]
    return {
        "ok": True,
        "mgdl": latest["mgdl"],
        "trend": latest["trend"],
        "stampedAt": latest["stampedAt"],
        "ageSec": latest["ageSec"],
        "epochSec": latest["epochSec"],
        "history": stamped_points,
    }


def identity_source_tag(data: dict) -> str:
    """SHA-256 of the normalized Share identity. The password is an input, not an output."""
    account = str(data.get("accountName") or data.get("username") or "").strip()
    password = "" if data.get("password") is None else str(data.get("password"))
    region = str(data.get("region") or "us").strip().lower()
    application_id = str(data.get("applicationId") or APP_ID).strip() or APP_ID
    account_id = str(data.get("accountId") or "").strip()
    material = "\0".join([account, password, region, application_id, account_id])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def compute_source_tag(path: Path) -> str:
    """Classify a credentials file without returning its contents."""
    try:
        raw = _read_private_bytes(path, max_bytes=MAX_CREDENTIAL_BYTES, label="Credentials file")
    except PrivateReadError as exc:
        return exc.tag
    try:
        data = json.loads(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "invalid"
    if not isinstance(data, dict):
        return "invalid"
    return identity_source_tag(data)


def load_cached_session(cache_path: Path, creds: dict) -> str | None:
    if not cache_path.exists():
        return None
    expected = identity_source_tag(creds)
    try:
        raw = _read_private_file(cache_path, max_bytes=MAX_CREDENTIAL_BYTES, label="Session cache")
        cached = json.loads(raw)
    except (SystemExit, UnicodeDecodeError, json.JSONDecodeError, TypeError, OSError):
        return None
    if not isinstance(cached, dict) or cached.get("sourceTag") != expected:
        try:
            os.unlink(cache_path)
        except OSError:
            pass
        return None
    if (
        cached.get("accountName") == creds["accountName"]
        and cached.get("region") == creds["region"]
        and valid_session(str(cached.get("sessionId") or ""))
    ):
        return str(cached["sessionId"])
    return None


def save_cached_session(cache_path: Path, creds: dict, session_id: str) -> None:
    try:
        _write_private_json(
            cache_path,
            {
                "accountName": creds["accountName"],
                "region": creds["region"],
                "sessionId": session_id,
                "sourceTag": identity_source_tag(creds),
            },
        )
    except OSError:
        pass


def _emit_failure(message: str, creds: dict | None, source_tag: str, code: int, *, login: bool) -> NoReturn:
    secrets: list[str] = []
    if creds:
        secrets.extend([str(creds.get("password") or ""), str(creds.get("accountName") or "")])
    payload: dict = {
        "ok": False,
        "error": _redact(message, *secrets),
        "sourceTag": source_tag,
        "retryAfterSec": LOGIN_BACKOFF_SEC if login else NETWORK_BACKOFF_SEC,
    }
    emit(payload, code)


def _run() -> None:
    parser = argparse.ArgumentParser(description="Fetch Dexcom Share glucose")
    parser.add_argument(
        "--credentials",
        default=os.environ.get("DEXCOM_SHARE_CREDENTIALS")
        or os.path.expanduser("~/.config/omarchy/dexcom-share.json"),
        help="Path to credentials JSON (never pass the password on argv or in the environment)",
    )
    parser.add_argument(
        "--session-cache",
        default=os.path.expanduser("~/.cache/omarchy-dexcom/session.json"),
        help="Optional session cache path",
    )
    parser.add_argument(
        "--minutes",
        type=int,
        default=1440,
        help="History window in minutes (default 1440 = 24h)",
    )
    parser.add_argument(
        "--max-count",
        type=int,
        default=288,
        help="Max readings to fetch (default 288 ~= 24h at 5 min)",
    )
    parser.add_argument(
        "--source-tag",
        action="store_true",
        help="Print only a source tag for the credentials file and exit",
    )
    args = parser.parse_args()
    credentials_path = Path(args.credentials).expanduser()
    source_tag = compute_source_tag(credentials_path)
    if args.source_tag:
        emit({"ok": True, "sourceTag": source_tag}, 0)
    if source_tag in SOURCE_TAG_STATES:
        _emit_failure("Credentials are not usable", None, source_tag, 2, login=True)
    minutes = max(5, min(1440, int(args.minutes)))
    max_count = max(1, min(288, int(args.max_count)))
    creds = load_credentials(credentials_path)
    cache_path = Path(args.session_cache).expanduser()

    session_id = load_cached_session(cache_path, creds)
    if not session_id:
        session_id = login(creds)

    entries, error = read_glucose(creds, session_id, minutes=minutes, max_count=max_count)
    if error == "session_invalid":
        # One re-login per process. A rejected login does not try again here.
        session_id = login(creds)
        entries, error = read_glucose(creds, session_id, minutes=minutes, max_count=max_count)
    if error or not isinstance(entries, list):
        _emit_failure(
            f"Glucose fetch failed: {error or 'No glucose data'}",
            creds,
            identity_source_tag(creds),
            1,
            login=False,
        )

    save_cached_session(cache_path, creds, session_id)
    payload = normalize(entries)
    payload["sourceTag"] = identity_source_tag(creds)
    emit(payload, 0)


def main() -> None:
    try:
        _run()
    except SystemExit:
        raise
    except Exception:
        # Never print a traceback: it can include request bodies or file text.
        emit({"ok": False, "error": "Fetch failed"}, 1)


if __name__ == "__main__":
    main()
