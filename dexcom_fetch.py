#!/usr/bin/env python3
"""Fetch latest Dexcom Share glucose. Credentials loaded from a JSON file only."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import select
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
AUTH_REJECT_MESSAGE = (
    "Dexcom rejected the username or password. Fix the credentials file; "
    "retries are paused to avoid locking the account."
)
AUTH_REJECT_CODES = {
    "AccountPasswordInvalid",
    "SSO_AuthenticatePasswordInvalid",
    "SSO_AuthenticateAccountNotFound",
    "SSO_AuthenticateMaxAttemptsExceeed",
    "SSO_AuthenticateMaxAttemptsExceeded",
    "InvalidPassword",
    "AccountNotFound",
    "AuthenticatePasswordInvalid",
}
_CODE_MESSAGES = {
    "AccountPasswordInvalid": AUTH_REJECT_MESSAGE,
    "SSO_AuthenticatePasswordInvalid": AUTH_REJECT_MESSAGE,
    "SSO_AuthenticateAccountNotFound": AUTH_REJECT_MESSAGE,
    "SSO_AuthenticateMaxAttemptsExceeed": AUTH_REJECT_MESSAGE,
    "SSO_AuthenticateMaxAttemptsExceeded": AUTH_REJECT_MESSAGE,
    "InvalidPassword": AUTH_REJECT_MESSAGE,
    "AccountNotFound": AUTH_REJECT_MESSAGE,
    "SessionNotValid": "Dexcom session expired",
    "SessionIdNotFound": "Dexcom session expired",
}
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


def _secret_variants(secret: str) -> set[str]:
    variants = {secret, secret.lower(), secret.upper()}
    escaped = json.dumps(secret)[1:-1]
    if escaped and escaped != secret:
        variants.add(escaped)
        variants.add(escaped.lower())
    return {item for item in variants if len(item) >= 3}


def _redact(message: str, *secrets: str) -> str:
    """Strip credential material and session ids from a user-visible error."""
    redacted = message
    for secret in secrets:
        if not isinstance(secret, str):
            continue
        for variant in _secret_variants(secret):
            redacted = re.compile(re.escape(variant), re.IGNORECASE).sub("****", redacted)
    return UUID_IN_TEXT_RE.sub("****", redacted)


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects off HTTPS so a Share POST body cannot follow to cleartext."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not str(newurl).startswith("https://"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


urllib.request.install_opener(urllib.request.build_opener(_HttpsOnlyRedirectHandler))


_emit_guard = False
_run_active = False
MAX_EMIT_BYTES = 200_000
MAX_STDIN_PATH = 4096
STDIN_PATH_WAIT_SEC = 5.0


def emit(payload: dict, code: int = 0) -> NoReturn:
    """Write exactly one JSON line per helper process, capped at 200 KB."""
    global _emit_guard
    if _run_active and _emit_guard:
        raise SystemExit(code)
    if _run_active:
        _emit_guard = True
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_EMIT_BYTES:
        encoded = json.dumps(
            {"ok": False, "error": "Fetch response too large", "retryAfterSec": 0},
            separators=(",", ":"),
        ).encode("utf-8")
        code = 1
    sys.stdout.write(encoded.decode("utf-8") + "\n")
    raise SystemExit(code)


def _is_null_id(value: object) -> bool:
    """Dexcom's explicit null account or session id.

    A maintenance page or unexpected JSON is not this. Treating those as a
    rejected password would pause monitoring until the credentials file changed.
    """
    if value is None:
        return True
    if isinstance(value, str) and value.strip().lower() == NULL_SESSION:
        return True
    return False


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


class CredentialSnapshot:
    """One validated read of the credentials file.

    `tag` is the source identity or a status (`missing`, `invalid`, `too_large`,
    `unreadable`). `creds` is set only when that same byte string is a usable
    login. Nothing here reads the file again.
    """

    def __init__(self, tag: str, creds: dict | None = None, problem: str | None = None):
        self.tag = tag
        self.creds = creds
        self.problem = problem


def _creds_from_mapping(data: dict) -> tuple[dict | None, str | None]:
    account = str(data.get("accountName") or data.get("username") or "").strip()
    password = str(data.get("password") or "")
    region = str(data.get("region") or "us").strip().lower()
    application_id = str(data.get("applicationId") or APP_ID).strip() or APP_ID
    account_id = str(data.get("accountId") or "").strip()
    if not account or not password:
        return None, "Credentials need accountName and password"
    if account.lower() in PLACEHOLDER_ACCOUNTS or password.lower() in PLACEHOLDER_PASSWORDS:
        return None, "Edit ~/.config/omarchy/dexcom-share.json with your Dexcom Share login"
    if region not in HOSTS:
        return None, "region must be us or ous"
    return {
        "accountName": account,
        "password": password,
        "region": region,
        "applicationId": application_id,
        "accountId": account_id,
        "base": HOSTS[region],
    }, None


def snapshot_from_bytes(raw: bytes) -> CredentialSnapshot:
    """Derive the source tag and the login from one byte string."""
    try:
        data = json.loads(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return CredentialSnapshot("invalid")
    if not isinstance(data, dict):
        return CredentialSnapshot("invalid")
    try:
        tag = identity_source_tag(data)
    except (PrivateReadError, OSError):
        return CredentialSnapshot("unreadable")
    creds, problem = _creds_from_mapping(data)
    return CredentialSnapshot(tag, creds, problem)


def read_credentials_snapshot(path: Path) -> CredentialSnapshot:
    """Read the credentials file once. The tag describes these exact bytes."""
    try:
        raw = _read_private_bytes(path, max_bytes=MAX_CREDENTIAL_BYTES, label="Credentials file")
    except PrivateReadError as exc:
        return CredentialSnapshot(exc.tag)
    return snapshot_from_bytes(raw)


def load_credentials(path: Path) -> dict:
    snap = read_credentials_snapshot(path)
    if snap.creds is None:
        emit(
            {
                "ok": False,
                "error": snap.problem or _credential_problem(snap.tag, path),
                "sourceTag": snap.tag,
                "retryAfterSec": 0,
            },
            2,
        )
    return snap.creds


def _dexcom_code(payload: object) -> str | None:
    if isinstance(payload, dict):
        code = payload.get("Code") or payload.get("code")
        return str(code) if code else None
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            match = re.search(r'"Code"\s*:\s*"([^"]+)"', payload)
            return match.group(1) if match else None
        return _dexcom_code(parsed)
    return None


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
        return None, "Refusing non-HTTPS URL", None
    deadline = time.monotonic() + max(0.1, float(deadline_sec))
    try:
        with _wall_clock_deadline(max(0.1, float(deadline_sec))):
            open_timeout = min(float(timeout), _deadline_remaining(deadline))
            with urllib.request.urlopen(request, timeout=open_timeout) as response:
                raw = _read_limited(response, deadline=deadline).decode("utf-8", errors="replace").strip()
                status = getattr(response, "status", 200)
    except ValueError as exc:
        return None, str(exc), None
    except urllib.error.HTTPError as exc:
        try:
            with exc, _wall_clock_deadline(max(0.1, _deadline_remaining(deadline))):
                detail = _read_limited(exc, deadline=deadline).decode("utf-8", errors="replace").strip()
        except (ValueError, TimeoutError):
            detail = f"HTTP {exc.code}"
        code = _dexcom_code(detail)
        if exc.code in (401, 500) and code in ("SessionNotValid", "SessionIdNotFound"):
            return None, "session_invalid", code
        # Known Dexcom codes get a fixed message. Never echo the server body:
        # it can repeat the account name or password.
        if code:
            message = _CODE_MESSAGES.get(code) or f"Dexcom error {code}"
        else:
            message = detail or f"HTTP {exc.code}"
        return None, message[:240], code
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, TimeoutError):
            return None, "Request timed out", None
        return None, f"Network error: {reason}", None
    except TimeoutError:
        return None, "Request timed out", None
    if not raw:
        return (None if status >= 400 else ""), None, None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        if raw.startswith('"') and raw.endswith('"'):
            return json.loads(raw), None, None
        return None, "Unexpected non-JSON response", None
    return parsed, None, _dexcom_code(parsed) if isinstance(parsed, dict) else None


def _http(url: str, body: dict, timeout: float = REQUEST_TIMEOUT_SEC, deadline_sec: float = REQUEST_DEADLINE_SEC):
    """Call http_json and accept older 2-tuples from tests."""
    result = http_json(url, body, timeout=timeout, deadline_sec=deadline_sec)
    if isinstance(result, tuple) and len(result) >= 3:
        return result[0], result[1], result[2]
    if isinstance(result, tuple) and len(result) == 2:
        return result[0], result[1], None
    return None, "Fetch failed", None


class AuthRejected(Exception):
    pass


def _emit_auth_rejected(creds: dict, source_tag: str) -> NoReturn:
    emit(
        {
            "ok": False,
            "authRejected": True,
            "error": AUTH_REJECT_MESSAGE,
            "retryAfterSec": 0,
            "sourceTag": source_tag,
        },
        1,
    )


def _emit_login_failure(creds: dict, source_tag: str, error: str) -> NoReturn:
    emit(
        {
            "ok": False,
            "error": _redact(
                f"Login failed: {error}",
                creds.get("password", ""),
                creds.get("accountName", ""),
            ),
            "retryAfterSec": LOGIN_BACKOFF_SEC,
            "sourceTag": source_tag,
        },
        1,
    )


def login(creds: dict, source_tag: str = "") -> str:
    # Account-id auth first. A credential rejection must not fall through to ByName.
    try:
        account_id = authenticate_account_id(creds)
    except AuthRejected:
        _emit_auth_rejected(creds, source_tag)
    if account_id:
        try:
            session_id = login_with_id(creds, account_id)
        except AuthRejected:
            _emit_auth_rejected(creds, source_tag)
        if session_id:
            return session_id

    url = f"{creds['base']}/ShareWebServices/Services/General/LoginPublisherAccountByName"
    body = {
        "accountName": creds["accountName"],
        "password": creds["password"],
        "applicationId": creds["applicationId"],
    }
    data, error, code = _http(url, body)
    if code in AUTH_REJECT_CODES or (not error and _is_null_id(data)):
        _emit_auth_rejected(creds, source_tag)
    if error:
        _emit_login_failure(creds, source_tag, error)
    session_id = data if isinstance(data, str) else None
    if not valid_session(session_id):
        _emit_login_failure(creds, source_tag, error or "Unexpected login response")
    return session_id


def authenticate_account_id(creds: dict) -> str | None:
    url = f"{creds['base']}/ShareWebServices/Services/General/AuthenticatePublisherAccount"
    body = {
        "accountName": creds["accountName"],
        "password": creds["password"],
        "applicationId": creds["applicationId"],
    }
    data, error, code = _http(url, body)
    if code in AUTH_REJECT_CODES:
        raise AuthRejected(code or "")
    # Only the null UUID is a rejected account. HTML or unexpected JSON is a
    # hiccup: the caller tries ByName, then backs off, and does not pause
    # until the credentials file changes.
    if not error and _is_null_id(data):
        raise AuthRejected(code or "")
    if error or not isinstance(data, str) or not valid_session(data):
        return None
    return data


def login_with_id(creds: dict, account_id: str) -> str | None:
    url = f"{creds['base']}/ShareWebServices/Services/General/LoginPublisherAccountById"
    body = {
        "accountId": account_id,
        "password": creds["password"],
        "applicationId": creds["applicationId"],
    }
    data, error, code = _http(url, body)
    session_id = data if isinstance(data, str) else None
    if code in AUTH_REJECT_CODES or (not error and _is_null_id(data)):
        raise AuthRejected(code or "")
    if error or not valid_session(session_id):
        return None
    return session_id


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
        data, error, _code = _http(url, body)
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


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "omarchy-dexcom"


TAG_KEY_BYTES = 32


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PrivateReadError("unreadable", "Cache directory must be a directory you own")
    if stat.S_IMODE(info.st_mode) & PRIVATE_MODE_MASK:
        os.chmod(path, 0o700)


def _read_tag_key(path: Path) -> bytes:
    """Return a 32-byte key, or b'' when the file is missing or short.

    A mode, owner, or symlink failure still raises. An empty or short file is
    not a usable key: HMAC with b'' is guessable offline.
    """
    try:
        raw = _read_private_bytes(path, max_bytes=TAG_KEY_BYTES, label="Tag key")
    except PrivateReadError as exc:
        if exc.tag != "missing":
            raise
        return b""
    if len(raw) != TAG_KEY_BYTES:
        return b""
    return raw


def _publish_tag_key(path: Path) -> None:
    """Write 32 bytes to a 0600 temp file, then os.link() it into place.

    link() fails if the destination exists, which is the O_EXCL behaviour.
    The bytes are on disk before the name appears, so a crash cannot leave
    an empty key at the final path.
    """
    _ensure_private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=".tag.key.", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        written = os.write(fd, os.urandom(TAG_KEY_BYTES))
        if written != TAG_KEY_BYTES:
            raise OSError("short tag key write")
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        try:
            os.link(tmp_name, path)
        except FileExistsError:
            pass
    finally:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass


def tag_key(directory: Path | None = None) -> bytes:
    """Random per-user key for source tags. Exactly 32 bytes, mode 0600."""
    directory = directory or cache_dir()
    path = directory / "tag.key"
    raw = _read_tag_key(path)
    if len(raw) == TAG_KEY_BYTES:
        return raw
    # Missing or short. A short file we could read is a regular file we own.
    if path.exists() or path.is_symlink():
        _unlink_regular_owned(path)
    _publish_tag_key(path)
    raw = _read_tag_key(path)
    if len(raw) != TAG_KEY_BYTES:
        _unlink_regular_owned(path)
        _publish_tag_key(path)
        raw = _read_tag_key(path)
    if len(raw) != TAG_KEY_BYTES:
        raise PrivateReadError("unreadable", "Tag key must be 32 bytes")
    return raw


def _identity_material(data: dict) -> bytes:
    account = str(data.get("accountName") or data.get("username") or "").strip()
    password = "" if data.get("password") is None else str(data.get("password"))
    region = str(data.get("region") or "us").strip().lower()
    application_id = str(data.get("applicationId") or APP_ID).strip() or APP_ID
    account_id = str(data.get("accountId") or "").strip()
    return "\0".join([account, password, region, application_id, account_id]).encode("utf-8")


def identity_source_tag(data: dict, key: bytes | None = None) -> str:
    """Keyed HMAC-SHA256 of the normalized Share identity. Not guessable without the 0600 key."""
    if key is None:
        key = tag_key()
    return hmac.new(key, _identity_material(data), hashlib.sha256).hexdigest()


def compute_source_tag(path: Path) -> str:
    """Classify a credentials file without returning its contents."""
    return read_credentials_snapshot(path).tag


def _unlink_regular_owned(path: Path) -> None:
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
            os.unlink(path)
    finally:
        os.close(fd)


def load_cached_session(cache_path: Path, creds: dict, snapshot_tag: str) -> str | None:
    """Return a cached session only when its stored tag is this snapshot's tag."""
    try:
        raw = _read_private_bytes(cache_path, max_bytes=MAX_CREDENTIAL_BYTES, label="Session cache")
    except PrivateReadError as exc:
        if exc.tag != "missing":
            _unlink_regular_owned(cache_path)
        return None
    try:
        cached = json.loads(raw.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        _unlink_regular_owned(cache_path)
        return None
    if not isinstance(cached, dict) or cached.get("sourceTag") != snapshot_tag:
        _unlink_regular_owned(cache_path)
        return None
    if (
        cached.get("accountName") == creds["accountName"]
        and cached.get("region") == creds["region"]
        and valid_session(str(cached.get("sessionId") or ""))
    ):
        return str(cached["sessionId"])
    return None


def save_cached_session(cache_path: Path, creds: dict, session_id: str, snapshot_tag: str) -> None:
    try:
        _write_private_json(
            cache_path,
            {
                "accountName": creds["accountName"],
                "region": creds["region"],
                "sessionId": session_id,
                "sourceTag": snapshot_tag,
            },
        )
    except OSError:
        pass


def _credential_problem(tag: str, path: Path) -> str:
    if tag == "missing":
        return f"Credentials file not found: {path.name}"
    if tag == "invalid":
        return "Credentials file is not valid JSON"
    if tag == "too_large":
        return "Credentials file is over 64 KB"
    return "Credentials file must be a regular file you own, not a symlink, chmod 600"


def _emit_failure(message: str, creds: dict | None, source_tag: str, code: int, *, login: bool) -> NoReturn:
    secrets: list[str] = []
    if creds:
        secrets.extend([str(creds.get("password") or ""), str(creds.get("accountName") or "")])
    payload: dict = {
        "ok": False,
        "error": _redact(message, *secrets),
        "sourceTag": source_tag,
        "retryAfterSec": LOGIN_BACKOFF_SEC if login else (0 if source_tag in SOURCE_TAG_STATES else NETWORK_BACKOFF_SEC),
    }
    emit(payload, code)


MAX_STDIN_REQUEST = 8192
_EXPECT_TAG_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _stdin_lines(blob: bytes, needed: int, eof: bool) -> list[str] | None:
    """Split one stdin buffer. None if a required line never arrived."""
    if len(blob) > MAX_STDIN_REQUEST or needed < 1:
        return None
    newlines = blob.count(b"\n")
    parts = blob.split(b"\n")
    if newlines >= needed or (eof and newlines == needed - 1 and parts[needed - 1] != b""):
        return [parts[index].decode("utf-8", errors="replace").strip() for index in range(needed)]
    return None


def _valid_expect_tag(tag: str) -> bool:
    return tag in SOURCE_TAG_STATES or _EXPECT_TAG_RE.fullmatch(tag) is not None


def _read_stdin_bytes(lines_needed: int) -> tuple[bytes, bool]:
    """Read stdin with os.read so one readline cannot hide the next line.

    One 5 s deadline for the whole request. Stops at the needed newlines, EOF,
    or the size cap. Stdin is left open; nothing here waits for it to close.
    """
    deadline = time.monotonic() + STDIN_PATH_WAIT_SEC
    stream = getattr(sys.stdin, "buffer", sys.stdin)
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        try:
            data = stream.read(MAX_STDIN_REQUEST)
        except Exception:
            data = b""
        return data if isinstance(data, bytes) else str(data).encode(), True
    blob = b""
    eof = False
    while blob.count(b"\n") < lines_needed and len(blob) <= MAX_STDIN_REQUEST:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            readable, _, _ = select.select([fd], [], [], remaining)
        except (TypeError, ValueError, OSError):
            break
        if not readable:
            break
        try:
            chunk = os.read(fd, max(1, MAX_STDIN_REQUEST + 1 - len(blob)))
        except OSError:
            break
        if not chunk:
            eof = True
            break
        blob += chunk
    return blob, eof


def _read_stdin_request(lines_needed: int) -> list[str]:
    blob, eof = _read_stdin_bytes(lines_needed)
    parsed = _stdin_lines(blob, lines_needed, eof)
    if parsed is None:
        missing_tag = lines_needed > 1 and b"\n" in blob
        emit(
            {
                "ok": False,
                "error": "Expected credentials tag was missing" if missing_tag else "Credentials path was not provided",
                "sourceTag": "unreadable",
                "retryAfterSec": 0,
            },
            2,
        )
    return parsed


def _run() -> None:
    parser = argparse.ArgumentParser(description="Fetch Dexcom Share glucose")
    parser.add_argument(
        "--credentials",
        default=os.path.expanduser("~/.config/omarchy/dexcom-share.json"),
        help="Path to credentials JSON. Prefer --credentials-stdin so the path is not on argv.",
    )
    parser.add_argument(
        "--credentials-stdin",
        action="store_true",
        help="Read one credentials-file path from stdin instead of argv or the environment",
    )
    parser.add_argument(
        "--session-cache",
        default=str(cache_dir() / "session.json"),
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
    parser.add_argument(
        "--expect-tag",
        default="",
        help="Tag the caller believes is current. A different snapshot does not log in.",
    )
    args = parser.parse_args()
    expected_tag = args.expect_tag.strip()
    if args.credentials_stdin:
        needed = 1 if args.source_tag else 2
        path_line, *rest = _read_stdin_request(needed)
        if not path_line or len(path_line) > MAX_STDIN_PATH:
            emit(
                {
                    "ok": False,
                    "error": "Credentials path was not provided",
                    "sourceTag": "unreadable",
                    "retryAfterSec": 0,
                },
                2,
            )
        credentials_path = Path(path_line).expanduser()
        if not args.source_tag:
            stdin_tag = rest[0] if rest else ""
            if not _valid_expect_tag(stdin_tag):
                emit(
                    {
                        "ok": False,
                        "error": "Expected credentials tag was missing",
                        "sourceTag": "unreadable",
                        "retryAfterSec": 0,
                    },
                    2,
                )
            expected_tag = stdin_tag
    else:
        credentials_path = Path(args.credentials).expanduser()
    snap = read_credentials_snapshot(credentials_path)
    if args.source_tag:
        emit({"ok": True, "sourceTag": snap.tag}, 0)
    if snap.tag in SOURCE_TAG_STATES or snap.creds is None:
        _emit_failure(
            snap.problem or _credential_problem(snap.tag, credentials_path),
            snap.creds,
            snap.tag,
            2,
            login=False,
        )
    if expected_tag and expected_tag != snap.tag:
        emit(
            {
                "ok": False,
                "sourceChanged": True,
                "error": "Credentials changed during fetch",
                "sourceTag": snap.tag,
                "retryAfterSec": 0,
            },
            1,
        )
    source_tag = snap.tag
    creds = snap.creds
    assert creds is not None
    minutes = max(5, min(1440, int(args.minutes)))
    max_count = max(1, min(288, int(args.max_count)))
    cache_path = Path(args.session_cache).expanduser()

    session_id = load_cached_session(cache_path, creds, source_tag)
    if not session_id:
        session_id = login(creds, source_tag)

    entries, error = read_glucose(creds, session_id, minutes=minutes, max_count=max_count)
    if error == "session_invalid":
        # One re-login per process. A rejected login does not try again here.
        session_id = login(creds, source_tag)
        entries, error = read_glucose(creds, session_id, minutes=minutes, max_count=max_count)
    fresh = read_credentials_snapshot(credentials_path)
    if fresh.tag != source_tag:
        emit(
            {
                "ok": False,
                "sourceChanged": True,
                "error": "Credentials changed during fetch",
                "sourceTag": fresh.tag,
                "retryAfterSec": 0,
            },
            1,
        )
    if error or not isinstance(entries, list):
        _emit_failure(
            f"Glucose fetch failed: {error or 'No glucose data'}",
            creds,
            source_tag,
            1,
            login=False,
        )

    save_cached_session(cache_path, creds, session_id, source_tag)
    payload = normalize(entries)
    payload["sourceTag"] = source_tag
    emit(payload, 0)


def main() -> None:
    global _emit_guard, _run_active
    _emit_guard = False
    _run_active = True
    try:
        _run()
    except SystemExit:
        raise
    except Exception:
        # Never print a traceback: it can include request bodies or file text.
        emit({"ok": False, "error": "Fetch failed"}, 1)
    finally:
        _run_active = False


if __name__ == "__main__":
    main()
