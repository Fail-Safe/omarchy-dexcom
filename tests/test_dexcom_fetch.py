#!/usr/bin/env python3
"""Unit tests for dexcom_fetch.py (no network)."""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import io
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "dexcom_fetch.py"
_SAVED_XDG = os.environ.get("XDG_CACHE_HOME")
_XDG_DIR = tempfile.mkdtemp(prefix="dexcom-xdg-")
os.environ["XDG_CACHE_HOME"] = _XDG_DIR


def tearDownModule():
    if _SAVED_XDG is None:
        os.environ.pop("XDG_CACHE_HOME", None)
    else:
        os.environ["XDG_CACHE_HOME"] = _SAVED_XDG
    shutil.rmtree(_XDG_DIR, ignore_errors=True)


def load_module():
    spec = importlib.util.spec_from_file_location("dexcom_fetch", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["dexcom_fetch"] = module
    spec.loader.exec_module(module)
    return module


df = load_module()


class ValidSessionTests(unittest.TestCase):
    def test_accepts_uuid(self):
        sid = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        self.assertTrue(df.valid_session(sid))

    def test_rejects_null_and_garbage(self):
        self.assertFalse(df.valid_session(df.NULL_SESSION))
        self.assertFalse(df.valid_session(None))
        self.assertFalse(df.valid_session(123))
        self.assertFalse(df.valid_session("not-a-uuid"))


class ParseStampTests(unittest.TestCase):
    def test_parses_wt_millis(self):
        stamped, age = df.parse_stamp({"WT": "Date(1700000000000)"})
        self.assertEqual(stamped, 1700000000)
        self.assertGreaterEqual(age, 0)

    def test_seconds_stamp_is_not_divided_again(self):
        stamped, _age = df.parse_stamp({"ST": "Date(1700000000)"})
        self.assertEqual(stamped, 1700000000)

    def test_prefers_wt_over_st(self):
        stamped, _ = df.parse_stamp(
            {
                "WT": "Date(1700000000000)",
                "ST": "Date(1600000000000)",
            }
        )
        self.assertEqual(stamped, 1700000000)

    def test_missing_stamp_returns_negative_age(self):
        with unittest.mock.patch.object(df.time, "time", return_value=1_700_000_000):
            for entry in ({}, {"WT": "not-a-date"}, {"WT": 12}, {"DT": None}, {"ST": "Date(nope)"}):
                stamped, age = df.parse_stamp(entry)
                self.assertIsNone(stamped)
                self.assertEqual(age, -1)
                self.assertNotEqual(stamped, 1_700_000_000)

    def test_unparseable_wt_falls_through_to_st(self):
        stamped, age = df.parse_stamp({"WT": "nope", "ST": "Date(1700000000000)"})
        self.assertEqual(stamped, 1700000000)
        self.assertGreaterEqual(age, 0)

    def test_parses_zone_suffix_without_applying_it_again(self):
        stamped, _age = df.parse_stamp({"DT": "/Date(1700000000000-0400)/"})
        self.assertEqual(stamped, 1700000000)

    def test_non_positive_stamp_is_not_a_clock_time(self):
        with unittest.mock.patch.object(df.time, "time", return_value=1_700_000_000):
            stamped, age = df.parse_stamp({"WT": "Date(0)"})
        self.assertIsNone(stamped)
        self.assertEqual(age, -1)

    def test_future_stamp_within_tolerance_is_kept(self):
        now = 1_700_000_000
        ahead = now + 60
        with unittest.mock.patch.object(df.time, "time", return_value=now):
            stamped, age = df.parse_stamp({"WT": f"Date({ahead * 1000})"})
        self.assertEqual(stamped, ahead)
        self.assertEqual(age, 0)

    def test_future_stamp_beyond_tolerance_is_unknown(self):
        now = 1_700_000_000
        ahead = now + 3600
        with unittest.mock.patch.object(df.time, "time", return_value=now):
            stamped, age = df.parse_stamp({"WT": f"Date({ahead * 1000})"})
        self.assertIsNone(stamped)
        self.assertEqual(age, -1)
        self.assertNotEqual(stamped, ahead)

    def test_future_wt_does_not_hide_a_usable_st(self):
        now = 1_700_000_000
        ahead = now + 3600
        recent = now - 90
        with unittest.mock.patch.object(df.time, "time", return_value=now):
            stamped, age = df.parse_stamp(
                {"WT": f"Date({ahead * 1000})", "ST": f"Date({recent * 1000})"}
            )
        self.assertEqual(stamped, recent)
        self.assertEqual(age, 90)


class NormalizeEntryTests(unittest.TestCase):
    def test_normalizes_value_and_trend(self):
        point = df.normalize_entry(
            {
                "Value": 120,
                "Trend": "Flat",
                "WT": "Date(1700000000000)",
            }
        )
        assert point is not None
        self.assertEqual(point["mgdl"], 120)
        self.assertEqual(point["trend"], "Flat")
        self.assertEqual(point["epochSec"], 1700000000)

    def test_falls_back_to_trend_arrow(self):
        with unittest.mock.patch.object(df.time, "time", return_value=1_700_000_000):
            point = df.normalize_entry({"Value": "95", "TrendArrow": "SingleUp"})
        assert point is not None
        self.assertEqual(point["mgdl"], 95)
        self.assertEqual(point["trend"], "SingleUp")
        self.assertIsNone(point["epochSec"])
        self.assertEqual(point["stampedAt"], "")
        self.assertEqual(point["ageSec"], -1)

    def test_rejects_missing_or_bad_value(self):
        self.assertIsNone(df.normalize_entry({}))
        self.assertIsNone(df.normalize_entry({"Value": "nope"}))
        self.assertIsNone(df.normalize_entry({"Value": None}))


class NormalizeTests(unittest.TestCase):
    def test_sorts_and_picks_latest(self):
        payload = df.normalize(
            [
                {"Value": 100, "Trend": "Flat", "WT": "Date(1700000000000)"},
                {"Value": 110, "Trend": "SingleUp", "WT": "Date(1700000300000)"},
            ]
        )
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mgdl"], 110)
        self.assertEqual(payload["trend"], "SingleUp")
        self.assertEqual(payload["epochSec"], 1700000300)
        self.assertEqual(len(payload["history"]), 2)
        self.assertEqual(payload["history"][0]["mgdl"], 100)

    def test_old_reading_keeps_real_timestamp_and_history(self):
        now = 1_700_000_000
        latest = now - 3600
        earlier = now - 7200
        with unittest.mock.patch.object(df.time, "time", return_value=now):
            payload = df.normalize(
                [
                    {"Value": 130, "Trend": "Flat", "WT": f"Date({earlier * 1000})"},
                    {"Value": 140, "Trend": "SingleUp", "WT": f"Date({latest * 1000})"},
                ]
            )
        self.assertEqual(payload["mgdl"], 140)
        self.assertEqual(payload["epochSec"], latest)
        self.assertEqual(payload["ageSec"], 3600)
        self.assertNotEqual(payload["epochSec"], now)
        self.assertEqual(
            payload["stampedAt"],
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(latest)),
        )
        self.assertEqual([point["mgdl"] for point in payload["history"]], [130, 140])
        self.assertEqual(payload["history"][1]["epochSec"], latest)

    def test_fresh_reading_keeps_recent_timestamp(self):
        now = 1_700_000_000
        latest = now - 120
        with unittest.mock.patch.object(df.time, "time", return_value=now):
            payload = df.normalize(
                [{"Value": 108, "Trend": "Flat", "WT": f"Date({latest * 1000})"}]
            )
        self.assertEqual(payload["mgdl"], 108)
        self.assertEqual(payload["epochSec"], latest)
        self.assertEqual(payload["ageSec"], 120)
        self.assertLess(payload["ageSec"], 15 * 60)
        self.assertEqual(payload["history"][0]["epochSec"], latest)
        self.assertEqual(payload["history"][0]["mgdl"], 108)

    def test_missing_timestamp_is_not_replaced_with_now(self):
        now = 1_700_000_000
        with unittest.mock.patch.object(df.time, "time", return_value=now):
            payload = df.normalize(
                [
                    {"Value": 119, "Trend": "DoubleUp"},
                    {"Value": 121, "Trend": "Flat", "WT": "not-a-date"},
                ]
            )
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mgdl"], 119)
        self.assertIsNone(payload["epochSec"])
        self.assertEqual(payload["ageSec"], -1)
        self.assertEqual(payload["stampedAt"], "")
        self.assertEqual(payload["history"], [])
        self.assertNotEqual(
            payload["stampedAt"],
            time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        )

    def test_untimed_newest_row_keeps_stamped_history(self):
        now = 1_700_000_000
        earlier = now - 600
        older = earlier - 300
        with unittest.mock.patch.object(df.time, "time", return_value=now):
            payload = df.normalize(
                [
                    {"Value": 180, "Trend": "Flat"},
                    {"Value": 140, "Trend": "Flat", "WT": f"Date({earlier * 1000})"},
                    {"Value": 130, "Trend": "SingleUp", "WT": f"Date({older * 1000})"},
                ]
            )
        self.assertEqual(payload["mgdl"], 180)
        self.assertIsNone(payload["epochSec"])
        self.assertEqual(payload["ageSec"], -1)
        self.assertEqual(payload["stampedAt"], "")
        self.assertNotEqual(payload["epochSec"], now)
        self.assertEqual([point["mgdl"] for point in payload["history"]], [130, 140])
        self.assertEqual(payload["history"][1]["epochSec"], earlier)

    def test_untimed_row_in_any_position_is_not_shown_as_live(self):
        now = 1_700_000_000
        recent = now - 120
        with unittest.mock.patch.object(df.time, "time", return_value=now):
            payload = df.normalize(
                [
                    {"Value": 140, "Trend": "Flat", "WT": f"Date({recent * 1000})"},
                    {"Value": 180, "Trend": "SingleUp"},
                ]
            )
        self.assertIsNone(payload["epochSec"])
        self.assertEqual(payload["ageSec"], -1)
        self.assertEqual(payload["mgdl"], 180)
        self.assertEqual(payload["history"][0]["mgdl"], 140)
        self.assertEqual(payload["history"][0]["epochSec"], recent)
        self.assertNotEqual(payload["epochSec"], recent)

    def test_duplicate_epochs_keep_one_point(self):
        payload = df.normalize(
            [
                {"Value": 100, "Trend": "Flat", "WT": "Date(1700000000000)"},
                {"Value": 130, "Trend": "SingleUp", "WT": "Date(1700000000000)"},
            ]
        )
        self.assertEqual(len(payload["history"]), 1)
        self.assertEqual(payload["history"][0]["mgdl"], 130)
        self.assertEqual(payload["mgdl"], 130)

    def test_missing_points_exits(self):
        with unittest.mock.patch.object(df.sys.stdout, "write"):
            with self.assertRaises(SystemExit) as raised:
                df.normalize([{"Trend": "Flat"}])
        self.assertEqual(raised.exception.code, 1)


class LoadCredentialsTests(unittest.TestCase):
    def test_loads_valid_credentials(self):
        raw = json.dumps(
            {
                "accountName": "caregiver@example.com",
                "password": "secret-password",
                "region": "ous",
            }
        )
        with unittest.mock.patch.object(df, "_read_private_bytes", return_value=raw.encode()), \
                unittest.mock.patch.object(df, "identity_source_tag", return_value="ab" * 32):
            creds = df.load_credentials(Path("/tmp/fake-creds.json"))
        self.assertEqual(creds["accountName"], "caregiver@example.com")
        self.assertEqual(creds["region"], "ous")
        self.assertEqual(creds["base"], df.HOSTS["ous"])

    def test_rejects_placeholder_credentials(self):
        raw = json.dumps(
            {
                "accountName": "your-dexcom-share-username",
                "password": "your-dexcom-share-password",
                "region": "us",
            }
        )
        with unittest.mock.patch.object(df, "_read_private_bytes", return_value=raw.encode()), \
                unittest.mock.patch.object(df, "identity_source_tag", return_value="ab" * 32):
            with unittest.mock.patch.object(df.sys.stdout, "write"):
                with self.assertRaises(SystemExit) as raised:
                    df.load_credentials(Path("/tmp/fake-creds.json"))
        self.assertEqual(raised.exception.code, 2)

    def test_rejects_invalid_region(self):
        raw = json.dumps(
            {
                "accountName": "caregiver@example.com",
                "password": "secret-password",
                "region": "eu",
            }
        )
        with unittest.mock.patch.object(df, "_read_private_bytes", return_value=raw.encode()), \
                unittest.mock.patch.object(df, "identity_source_tag", return_value="ab" * 32):
            with unittest.mock.patch.object(df.sys.stdout, "write"):
                with self.assertRaises(SystemExit) as raised:
                    df.load_credentials(Path("/tmp/fake-creds.json"))
        self.assertEqual(raised.exception.code, 2)


class SessionCacheTests(unittest.TestCase):
    def test_round_trip_private_session_cache(self):
        creds = {
            "accountName": "caregiver@example.com",
            "region": "us",
            "password": "x",
            "applicationId": df.APP_ID,
            "base": df.HOSTS["us"],
        }
        sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "session.json"
            tag = df.identity_source_tag(creds)
            df.save_cached_session(cache_path, creds, sid, tag)
            self.assertEqual(cache_path.stat().st_mode & 0o777, 0o600)
            loaded = df.load_cached_session(cache_path, creds, tag)
            self.assertEqual(loaded, sid)

    def test_rejects_mismatched_account(self):
        creds = {
            "accountName": "caregiver@example.com",
            "region": "us",
            "password": "x",
            "applicationId": df.APP_ID,
            "base": df.HOSTS["us"],
        }
        other = dict(creds)
        other["accountName"] = "someone-else@example.com"
        sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "session.json"
            df.save_cached_session(cache_path, creds, sid, df.identity_source_tag(creds))
            self.assertIsNone(df.load_cached_session(cache_path, other, df.identity_source_tag(other)))
            self.assertFalse(cache_path.exists())

    def test_password_change_drops_session_cache(self):
        creds = {
            "accountName": "caregiver@example.com",
            "region": "us",
            "password": "secret-password",
            "applicationId": df.APP_ID,
            "base": df.HOSTS["us"],
        }
        other = dict(creds)
        other["password"] = "different-password"
        sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "omarchy-dexcom"
            cache_path = cache_dir / "session.json"
            tag = df.identity_source_tag(creds)
            df.save_cached_session(cache_path, creds, sid, tag)
            self.assertEqual(cache_dir.stat().st_mode & 0o777, 0o700)
            stored = cache_path.read_text()
            self.assertNotIn("secret-password", stored)
            self.assertIn("sourceTag", stored)
            self.assertIsNone(df.load_cached_session(cache_path, other, df.identity_source_tag(other)))
            self.assertFalse(cache_path.exists())


class ReadGlucoseTests(unittest.TestCase):
    def test_uses_publisher_list(self):
        entries = [{"Value": 100, "Trend": "Flat", "WT": "Date(1700000000000)"}]

        def fake_http(url, body, timeout=12.0, deadline_sec=20.0):
            if "Publisher" in url:
                return entries, None
            return None, "HTTP 404"

        with unittest.mock.patch.object(df, "http_json", side_effect=fake_http):
            data, error = df.read_glucose(
                {"base": df.HOSTS["us"]},
                "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            )
        self.assertIsNone(error)
        self.assertEqual(data, entries)

    def test_session_invalid_propagates(self):
        with unittest.mock.patch.object(df, "http_json", return_value=(None, "session_invalid")):
            data, error = df.read_glucose(
                {"base": df.HOSTS["us"]},
                "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            )
        self.assertIsNone(data)
        self.assertEqual(error, "session_invalid")


class SessionRecoveryTests(unittest.TestCase):
    def run_fetch(self, error_code, reject_new_session=False):
        old_session = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        new_session = "11111111-2222-3333-4444-555555555555"
        creds = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "region": "us",
        }
        requests = []

        def respond(request, timeout):
            body = json.loads(request.data)
            requests.append((request.full_url, body))
            if len(requests) > 4:
                self.fail("Session recovery exceeded one login and one retry")
            if "LatestGlucoseValues" in request.full_url:
                if body["sessionId"] == old_session or reject_new_session:
                    detail = json.dumps({"Code": error_code, "Message": "Session unavailable"})
                    raise df.urllib.error.HTTPError(
                        request.full_url, 500, "Server error", {}, io.BytesIO(detail.encode())
                    )
                payload = [{"Value": 108, "Trend": "Flat", "WT": "Date(1700000000000)"}]
            elif "AuthenticatePublisherAccount" in request.full_url:
                payload = "99999999-8888-7777-6666-555555555555"
            elif "LoginPublisherAccountById" in request.full_url:
                payload = new_session
            else:
                self.fail("Unexpected request during session recovery")
            return io.BytesIO(json.dumps(payload).encode())

        with tempfile.TemporaryDirectory() as tmp:
            credentials_path = Path(tmp) / "credentials.json"
            cache_path = Path(tmp) / "session.json"
            df._write_private_json(credentials_path, creds)
            loaded_creds = df.load_credentials(credentials_path)
            tag = df.identity_source_tag(loaded_creds)
            df.save_cached_session(cache_path, loaded_creds, old_session, tag)
            output = io.StringIO()
            argv = ["dexcom_fetch.py", "--credentials", str(credentials_path),
                    "--session-cache", str(cache_path)]
            with unittest.mock.patch.object(df.sys, "argv", argv), \
                    unittest.mock.patch.object(df.sys, "stdout", output), \
                    unittest.mock.patch.object(df.urllib.request, "urlopen", side_effect=respond):
                with self.assertRaises(SystemExit) as raised:
                    df.main()
            cached_session = df.load_cached_session(cache_path, loaded_creds, tag)
        return raised.exception.code, json.loads(output.getvalue()), cached_session, requests

    def test_invalid_cached_session_recovers_and_replaces_cache(self):
        for code in ("SessionNotValid", "SessionIdNotFound"):
            with self.subTest(code=code):
                exit_code, payload, cached, requests = self.run_fetch(code)
                self.assertEqual(exit_code, 0)
                self.assertEqual(payload["mgdl"], 108)
                self.assertEqual(payload["history"][0]["mgdl"], 108)
                self.assertEqual(cached, "11111111-2222-3333-4444-555555555555")
                self.assertEqual(len(requests), 4)

    def test_rejected_replacement_session_does_not_loop_or_replace_cache(self):
        exit_code, payload, cached, requests = self.run_fetch("SessionIdNotFound", True)
        self.assertEqual(exit_code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(cached, "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        self.assertEqual(len(requests), 4)

    def test_unrelated_server_error_does_not_reauthenticate(self):
        exit_code, payload, cached, requests = self.run_fetch("ServiceUnavailable")
        self.assertEqual(exit_code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(cached, "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        self.assertEqual(len(requests), 1)


class LoginTests(unittest.TestCase):
    def test_login_by_name_when_account_id_auth_fails(self):
        sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        creds = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "applicationId": df.APP_ID,
            "base": df.HOSTS["us"],
            "region": "us",
        }

        def fake_http(url, body, timeout=12.0, deadline_sec=20.0):
            if "AuthenticatePublisherAccount" in url:
                return None, "nope"
            if "LoginPublisherAccountByName" in url:
                return sid, None
            return None, "unexpected"

        with unittest.mock.patch.object(df, "http_json", side_effect=fake_http):
            self.assertEqual(df.login(creds), sid)

    def test_login_error_redacts_password(self):
        creds = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "applicationId": df.APP_ID,
            "base": df.HOSTS["us"],
            "region": "us",
        }

        def fake_http(url, body, timeout=12.0, deadline_sec=20.0):
            return None, "rejected secret-password for caregiver@example.com session aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

        output = io.StringIO()
        with unittest.mock.patch.object(df, "http_json", side_effect=fake_http), \
                unittest.mock.patch.object(df.sys, "stdout", output):
            with self.assertRaises(SystemExit) as raised:
                df.login(creds)
        self.assertEqual(raised.exception.code, 1)
        payload = json.loads(output.getvalue())
        self.assertNotIn("secret-password", payload["error"])
        self.assertNotIn("caregiver@example.com", payload["error"])
        self.assertNotIn("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", payload["error"])
        self.assertIn("Login failed", payload["error"])


class TransportTests(unittest.TestCase):
    def test_http_url_is_refused_without_connecting(self):
        data, error, code = df.http_json("http://share2.dexcom.com/ShareWebServices", {})
        self.assertIsNone(data)
        self.assertIsNone(code)
        self.assertEqual(error, "Refusing non-HTTPS URL")

    def test_redirect_off_https_is_refused(self):
        handler = df._HttpsOnlyRedirectHandler()
        request = df.urllib.request.Request("https://share2.dexcom.com/login")
        redirected = handler.redirect_request(
            request, None, 302, "Found", {}, "http://evil.example/collect"
        )
        self.assertIsNone(redirected)

    def test_https_redirect_is_allowed(self):
        handler = df._HttpsOnlyRedirectHandler()
        request = df.urllib.request.Request("https://share2.dexcom.com/login")
        redirected = handler.redirect_request(
            request, None, 302, "Found", {}, "https://share2.dexcom.com/next"
        )
        self.assertIsNotNone(redirected)
        self.assertTrue(redirected.full_url.startswith("https://"))

    def test_known_dexcom_code_does_not_echo_the_body(self):
        body = json.dumps({
            "Code": "AccountPasswordInvalid",
            "Message": "secret-password for caregiver@example.com",
        }).encode()
        error = df.urllib.error.HTTPError(
            "https://share2.dexcom.com/ShareWebServices",
            500,
            "Server Error",
            hdrs=None,
            fp=io.BytesIO(body),
        )
        with unittest.mock.patch.object(df.urllib.request, "urlopen", side_effect=error):
            data, message, code = df.http_json("https://share2.dexcom.com/ShareWebServices", {})
        self.assertIsNone(data)
        self.assertEqual(code, "AccountPasswordInvalid")
        self.assertNotIn("secret-password", message)
        self.assertNotIn("caregiver@example.com", message)
        self.assertIn("rejected", message.lower())


class SourceTagTests(unittest.TestCase):
    def write_creds(self, directory: Path, name: str, payload: dict) -> Path:
        path = directory / name
        df._write_private_json(path, payload)
        return path

    def test_source_tag_hides_secrets_and_ignores_formatting(self):
        password = "secret-password"
        account = {
            "accountName": "caregiver@example.com",
            "password": password,
            "region": "us",
        }
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            compact = self.write_creds(directory, "a.json", account)
            pretty = directory / "b.json"
            pretty.write_text(json.dumps({
                "region": "US",
                "password": password,
                "username": "caregiver@example.com",
            }, indent=2))
            os.chmod(pretty, 0o600)
            self.assertEqual(df.compute_source_tag(compact), df.compute_source_tag(pretty))
            output = io.StringIO()
            argv = ["dexcom_fetch.py", "--source-tag", "--credentials", str(compact)]
            with unittest.mock.patch.object(df.sys, "argv", argv), \
                    unittest.mock.patch.object(df.sys, "stdout", output):
                with self.assertRaises(SystemExit) as raised:
                    df.main()
            self.assertEqual(raised.exception.code, 0)
            text = output.getvalue()
            self.assertNotIn(password, text)
            self.assertNotIn("caregiver@example.com", text)
            payload = json.loads(text)
            self.assertTrue(payload["ok"])
            self.assertEqual(len(payload["sourceTag"]), 64)

    def test_identity_field_changes_the_tag(self):
        base = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "region": "us",
            "applicationId": df.APP_ID,
            "accountId": "",
        }
        original = df.identity_source_tag(base)
        for field, value in (
            ("password", "other-password"),
            ("region", "ous"),
            ("accountName", "other@example.com"),
            ("applicationId", "app-other"),
            ("accountId", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"),
        ):
            changed = dict(base)
            changed[field] = value
            self.assertNotEqual(original, df.identity_source_tag(changed), field)

    def test_source_tag_rejects_unsafe_files(self):
        password = "secret-password"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            good = self.write_creds(directory, "good.json", {
                "accountName": "caregiver@example.com",
                "password": password,
                "region": "us",
            })
            missing = directory / "missing.json"
            self.assertEqual(df.compute_source_tag(missing), "missing")
            invalid = directory / "invalid.json"
            invalid.write_text("{not-json")
            os.chmod(invalid, 0o600)
            self.assertEqual(df.compute_source_tag(invalid), "invalid")
            loose = directory / "loose.json"
            loose.write_text(good.read_text())
            os.chmod(loose, 0o644)
            self.assertEqual(df.compute_source_tag(loose), "unreadable")
            link = directory / "link.json"
            os.symlink(good, link)
            self.assertEqual(df.compute_source_tag(link), "unreadable")
            huge = directory / "huge.json"
            fd = os.open(huge, os.O_WRONLY | os.O_CREAT, 0o600)
            try:
                os.write(fd, b"x" * (df.MAX_CREDENTIAL_BYTES + 1))
            finally:
                os.close(fd)
            self.assertEqual(df.compute_source_tag(huge), "too_large")
            for path in (missing, invalid, loose, link, huge):
                output = io.StringIO()
                argv = ["dexcom_fetch.py", "--source-tag", "--credentials", str(path)]
                with unittest.mock.patch.object(df.sys, "argv", argv), \
                        unittest.mock.patch.object(df.sys, "stdout", output):
                    with self.assertRaises(SystemExit) as raised:
                        df.main()
                self.assertEqual(raised.exception.code, 0)
                self.assertNotIn(password, output.getvalue())

    def test_unexpected_exception_does_not_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_creds(Path(tmp), "creds.json", {
                "accountName": "caregiver@example.com",
                "password": "secret-password",
                "region": "us",
            })
            output = io.StringIO()
            error = io.StringIO()
            argv = ["dexcom_fetch.py", "--credentials", str(path), "--session-cache", str(Path(tmp) / "session.json")]
            with unittest.mock.patch.object(df.sys, "argv", argv), \
                    unittest.mock.patch.object(df.sys, "stdout", output), \
                    unittest.mock.patch.object(df.sys, "stderr", error), \
                    unittest.mock.patch.object(df, "login", return_value="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"), \
                    unittest.mock.patch.object(df, "read_glucose", return_value=([{"Value": 100}], None)), \
                    unittest.mock.patch.object(df, "normalize", side_effect=RuntimeError("secret-password")):
                with self.assertRaises(SystemExit) as raised:
                    df.main()
            self.assertEqual(raised.exception.code, 1)
            combined = output.getvalue() + error.getvalue()
            self.assertNotIn("Traceback", combined)
            self.assertNotIn("secret-password", combined)
            self.assertEqual(json.loads(output.getvalue())["error"], "Fetch failed")


class PluginSurfaceTests(unittest.TestCase):
    def test_service_does_not_read_credentials_in_qml(self):
        service = (ROOT / "Service.qml").read_text()
        model = (ROOT / "DexcomModel.js").read_text()
        self.assertIn("preload: false", service)
        self.assertNotIn(".text(", service)
        self.assertNotIn(".reload(", service)
        self.assertNotIn("blockLoading: true", service)
        self.assertNotIn("sourceFingerprint", service)
        self.assertNotIn("fnv1a", model)
        self.assertNotIn("DEXCOM_SHARE_CREDENTIALS", service)
        self.assertNotIn("environment:", service)
        self.assertIn("--credentials-stdin", service)
        self.assertIn("id: probeWatchdog", service)
        self.assertIn("probeWatchdog.restart()", service)
        self.assertNotIn("onReadingStateChanged", service)

    def test_panel_open_does_not_bypass_auth_block(self):
        widget = (ROOT / "BarWidget.qml").read_text()
        match = re.search(r"function open\(\) \{([\s\S]*?)\n  \}", widget)
        self.assertIsNotNone(match)
        body = match.group(1)
        self.assertIn("refreshFromTimer()", body)
        self.assertNotIn(".refresh()", body)
        self.assertEqual(widget.count("refreshFromTimer()"), 1)
        self.assertIn("Qt.MiddleButton) root.refresh()", widget)
        self.assertIn('text === "R") root.refresh()', widget)
        self.assertIn('Refresh  (R)"; enabled: !root.checking && !root.paused; onClicked: root.refresh()', widget)
        service = (ROOT / "Service.qml").read_text()
        self.assertIn("function refresh(): void { root.refresh() }", service)

    def test_no_property_change_signal_is_overridden(self):
        service = (ROOT / "Service.qml").read_text()
        properties = set(re.findall(r"property\s+\w+\s+(\w+)", service))
        functions = set(re.findall(r"function\s+(\w+)\s*\(", service))
        collisions = functions & {name + "Changed" for name in properties}
        self.assertEqual(collisions, set())


class AuthAndCacheHardeningTests(unittest.TestCase):
    def _creds_file(self, directory: Path) -> Path:
        path = directory / "creds.json"
        df._write_private_json(path, {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "region": "us",
        })
        return path

    def test_wrong_password_makes_one_auth_call(self):
        calls = []

        def fake(url, body, timeout=12.0, deadline_sec=20.0):
            calls.append(url)
            return None, "nope", "AccountPasswordInvalid"

        creds = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "applicationId": df.APP_ID,
            "base": df.HOSTS["us"],
            "region": "us",
        }
        output = io.StringIO()
        with unittest.mock.patch.object(df, "http_json", side_effect=fake), \
                unittest.mock.patch.object(df.sys, "stdout", output):
            with self.assertRaises(SystemExit) as raised:
                df.login(creds, "tag")
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(len(calls), 1)
        self.assertIn("AuthenticatePublisherAccount", calls[0])
        self.assertNotIn("ByName", calls[0])
        payload = json.loads(output.getvalue())
        self.assertTrue(payload["authRejected"])
        self.assertEqual(payload["retryAfterSec"], 0)
        self.assertNotIn("secret-password", payload["error"])

    def test_null_session_is_auth_rejected(self):
        def fake(url, body, timeout=12.0, deadline_sec=20.0):
            if "ByName" in url:
                return df.NULL_SESSION, None
            return None, "down"

        creds = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "applicationId": df.APP_ID,
            "base": df.HOSTS["us"],
            "region": "us",
        }
        output = io.StringIO()
        with unittest.mock.patch.object(df, "http_json", side_effect=fake), \
                unittest.mock.patch.object(df.sys, "stdout", output):
            with self.assertRaises(SystemExit):
                df.login(creds, "tag")
        payload = json.loads(output.getvalue())
        self.assertTrue(payload["authRejected"])

    def test_null_account_id_does_not_try_by_name(self):
        calls = []

        def fake(url, body, timeout=12.0, deadline_sec=20.0):
            calls.append(url)
            return df.NULL_SESSION, None

        creds = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "applicationId": df.APP_ID,
            "base": df.HOSTS["us"],
            "region": "us",
        }
        output = io.StringIO()
        with unittest.mock.patch.object(df, "http_json", side_effect=fake), \
                unittest.mock.patch.object(df.sys, "stdout", output):
            with self.assertRaises(SystemExit) as raised:
                df.login(creds, "tag")
        self.assertEqual(raised.exception.code, 1)
        self.assertEqual(len(calls), 1)
        self.assertIn("AuthenticatePublisherAccount", calls[0])
        self.assertNotIn("ByName", calls[0])
        self.assertTrue(json.loads(output.getvalue())["authRejected"])

    def _assert_login_backs_off(self, response):
        calls = []

        def fake(url, body_sent, timeout=12.0, deadline_sec=20.0):
            calls.append(url)
            code = response.get("Code") if isinstance(response, dict) else None
            return response, None, code

        creds = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "applicationId": df.APP_ID,
            "base": df.HOSTS["us"],
            "region": "us",
        }
        output = io.StringIO()
        with unittest.mock.patch.object(df, "http_json", side_effect=fake), \
                unittest.mock.patch.object(df.sys, "stdout", output):
            with self.assertRaises(SystemExit) as raised:
                df.login(creds, "tag")
        self.assertEqual(raised.exception.code, 1)
        payload = json.loads(output.getvalue())
        self.assertFalse(payload.get("authRejected"))
        self.assertEqual(payload["retryAfterSec"], df.LOGIN_BACKOFF_SEC)
        self.assertTrue(payload["error"].startswith("Login failed"))
        self.assertNotIn("retries are paused", payload["error"])
        self.assertGreaterEqual(len(calls), 1)
        return payload

    def test_maintenance_html_backs_off_instead_of_blocking(self):
        self._assert_login_backs_off("<html><body>Scheduled maintenance</body></html>")

    def test_unexpected_json_backs_off_instead_of_blocking(self):
        self._assert_login_backs_off({"status": "temporarily unavailable", "Code": "ServerBusy"})

    def test_empty_tag_key_is_replaced(self):
        data = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "region": "us",
        }
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.environ.get("XDG_CACHE_HOME")
            os.environ["XDG_CACHE_HOME"] = tmp
            try:
                directory = Path(tmp) / "omarchy-dexcom"
                directory.mkdir(mode=0o700)
                key = directory / "tag.key"
                key.write_bytes(b"")
                os.chmod(key, 0o600)
                tag = df.identity_source_tag(data)
                self.assertEqual(len(tag), 64)
                self.assertEqual(len(key.read_bytes()), 32)
                self.assertEqual(key.stat().st_mode & 0o777, 0o600)
                guessed = hmac.new(b"", df._identity_material(data), hashlib.sha256).hexdigest()
                self.assertNotEqual(tag, guessed)
            finally:
                if previous is None:
                    os.environ.pop("XDG_CACHE_HOME", None)
                else:
                    os.environ["XDG_CACHE_HOME"] = previous

    def test_expected_tag_mismatch_reads_once_and_does_not_log_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.environ.get("XDG_CACHE_HOME")
            os.environ["XDG_CACHE_HOME"] = tmp
            try:
                creds = Path(tmp) / "creds.json"
                df._write_private_json(creds, {
                    "accountName": "caregiver@example.com",
                    "password": "secret-password",
                    "region": "us",
                })
                reads = {"n": 0}
                original = df._read_private_bytes

                def counting(path, **kwargs):
                    if Path(path) == creds:
                        reads["n"] += 1
                    return original(path, **kwargs)

                output = io.StringIO()
                argv = [
                    "dexcom_fetch.py",
                    "--credentials", str(creds),
                    "--expect-tag", "f" * 64,
                    "--session-cache", str(Path(tmp) / "session.json"),
                ]
                with unittest.mock.patch.object(df, "_read_private_bytes", side_effect=counting), \
                        unittest.mock.patch.object(df, "login") as login, \
                        unittest.mock.patch.object(df.sys, "argv", argv), \
                        unittest.mock.patch.object(df.sys, "stdout", output):
                    with self.assertRaises(SystemExit) as raised:
                        df.main()
                self.assertEqual(raised.exception.code, 1)
                login.assert_not_called()
                self.assertEqual(reads["n"], 1)
                payload = json.loads(output.getvalue())
                self.assertTrue(payload["sourceChanged"])
                self.assertNotEqual(payload["sourceTag"], "f" * 64)
                self.assertFalse((Path(tmp) / "session.json").exists())
            finally:
                if previous is None:
                    os.environ.pop("XDG_CACHE_HOME", None)
                else:
                    os.environ["XDG_CACHE_HOME"] = previous

    def test_open_stdin_delivers_the_expected_tag_without_waiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            creds = Path(tmp) / "creds.json"
            df._write_private_json(creds, {
                "accountName": "caregiver@example.com",
                "password": "secret-password",
                "region": "us",
            })
            env = {**os.environ, "XDG_CACHE_HOME": tmp}
            proc = subprocess.Popen(
                [sys.executable, str(MODULE_PATH), "--credentials-stdin",
                 "--session-cache", str(Path(tmp) / "session.json")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
            assert proc.stdin is not None and proc.stdout is not None
            started = time.monotonic()
            proc.stdin.write((str(creds) + "\n" + ("f" * 64) + "\n").encode())
            proc.stdin.flush()
            ready, _, _ = select.select([proc.stdout], [], [], 2)
            elapsed = time.monotonic() - started
            self.assertTrue(ready, "helper did not answer while stdin stayed open")
            line = proc.stdout.readline()
            proc.kill()
            proc.stdin.close()
            proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
            proc.wait(timeout=2)
            self.assertLess(elapsed, 0.8)
            payload = json.loads(line.decode())
            self.assertTrue(payload["sourceChanged"])
            self.assertEqual(payload["error"], "Credentials changed during fetch")
            self.assertFalse((Path(tmp) / "session.json").exists())

    def test_stdin_lines_need_a_newline_before_the_deadline(self):
        self.assertEqual(df._stdin_lines(b"/tmp/creds.json\n" + b"ab" * 32 + b"\n", 2, False),
                         ["/tmp/creds.json", "ab" * 32])
        self.assertIsNone(df._stdin_lines(b"/tmp/creds.json\n", 2, False))
        self.assertEqual(df._stdin_lines(b"/tmp/creds.json\n", 1, False), ["/tmp/creds.json"])

    def test_stdin_path_times_out(self):
        output = io.StringIO()
        argv = ["dexcom_fetch.py", "--source-tag", "--credentials-stdin"]
        with unittest.mock.patch.object(df.sys, "argv", argv), \
                unittest.mock.patch.object(df.sys, "stdout", output), \
                unittest.mock.patch.object(df.select, "select", return_value=([], [], [])):
            with self.assertRaises(SystemExit) as raised:
                df.main()
        self.assertEqual(raised.exception.code, 2)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["error"], "Credentials path was not provided")
        self.assertEqual(payload["retryAfterSec"], 0)

    def test_backoff_doubles_until_cap(self):
        self.assertEqual([df.LOGIN_BACKOFF_SEC * (2 ** n) for n in range(5)], [90, 180, 360, 720, 1440])
        self.assertLessEqual(90 * (2 ** 6), 1800 * 4)

    def test_keyed_tag_is_not_plain_sha256_and_bad_key_is_unreadable(self):
        data = {
            "accountName": "caregiver@example.com",
            "password": "secret-password",
            "region": "us",
        }
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.environ.get("XDG_CACHE_HOME")
            os.environ["XDG_CACHE_HOME"] = tmp
            tag = df.identity_source_tag(data)
            plain = hashlib.sha256(df._identity_material(data)).hexdigest()
            self.assertNotEqual(tag, plain)
            key = df.cache_dir() / "tag.key"
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
            self.assertEqual(key.parent.stat().st_mode & 0o777, 0o700)
            os.chmod(key, 0o644)
            creds = Path(tmp) / "creds.json"
            df._write_private_json(creds, data)
            self.assertEqual(df.compute_source_tag(creds), "unreadable")
            os.unlink(key)
            os.symlink(creds, key)
            self.assertEqual(df.compute_source_tag(creds), "unreadable")
            if previous is None:
                os.environ.pop("XDG_CACHE_HOME", None)
            else:
                os.environ["XDG_CACHE_HOME"] = previous

    def test_credentials_changed_during_fetch_are_not_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.environ.get("XDG_CACHE_HOME")
            os.environ["XDG_CACHE_HOME"] = tmp
            creds = Path(tmp) / "creds.json"
            df._write_private_json(creds, {
                "accountName": "caregiver@example.com",
                "password": "secret-password",
                "region": "us",
            })
            cache = Path(tmp) / "session.json"
            first = df.read_credentials_snapshot(creds)
            second = df.CredentialSnapshot("b" * 64)
            output = io.StringIO()
            argv = ["dexcom_fetch.py", "--credentials", str(creds), "--session-cache", str(cache)]
            with unittest.mock.patch.object(df, "read_credentials_snapshot", side_effect=[first, second]), \
                    unittest.mock.patch.object(df, "login", return_value="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"), \
                    unittest.mock.patch.object(df, "read_glucose", return_value=([{"Value": 110, "Trend": "Flat", "WT": "Date(1700000000000)"}], None)), \
                    unittest.mock.patch.object(df.sys, "argv", argv), \
                    unittest.mock.patch.object(df.sys, "stdout", output):
                with self.assertRaises(SystemExit) as raised:
                    df.main()
            self.assertEqual(raised.exception.code, 1)
            payload = json.loads(output.getvalue())
            self.assertEqual(payload["error"], "Credentials changed during fetch")
            self.assertEqual(payload["sourceTag"], "b" * 64)
            self.assertFalse(cache.exists())
            if previous is None:
                os.environ.pop("XDG_CACHE_HOME", None)
            else:
                os.environ["XDG_CACHE_HOME"] = previous

    def test_loose_cache_still_produces_one_json_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.environ.get("XDG_CACHE_HOME")
            os.environ["XDG_CACHE_HOME"] = tmp
            creds = Path(tmp) / "creds.json"
            df._write_private_json(creds, {
                "accountName": "caregiver@example.com",
                "password": "secret-password",
                "region": "us",
            })
            cache = Path(tmp) / "session.json"
            cache.write_text('{"sessionId":"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee","sourceTag":"stale"}')
            os.chmod(cache, 0o644)
            output = io.StringIO()
            argv = ["dexcom_fetch.py", "--credentials", str(creds), "--session-cache", str(cache)]
            with unittest.mock.patch.object(df, "login", return_value="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"), \
                    unittest.mock.patch.object(df, "read_glucose", return_value=([{"Value": 110, "Trend": "Flat", "WT": "Date(1700000000000)"}], None)), \
                    unittest.mock.patch.object(df.sys, "argv", argv), \
                    unittest.mock.patch.object(df.sys, "stdout", output):
                with self.assertRaises(SystemExit) as raised:
                    df.main()
            self.assertEqual(raised.exception.code, 0)
            lines = [line for line in output.getvalue().splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            self.assertTrue(json.loads(lines[0])["ok"])
            self.assertNotIn("secret-password", lines[0])
            if previous is None:
                os.environ.pop("XDG_CACHE_HOME", None)
            else:
                os.environ["XDG_CACHE_HOME"] = previous

    def test_redacts_short_secrets_and_json_escapes(self):
        secret = 'a"b'
        message = "saw " + secret + " and " + json.dumps(secret)
        redacted = df._redact(message, secret)
        self.assertNotIn(secret, redacted)
        self.assertNotIn(json.dumps(secret)[1:-1], redacted)
        self.assertNotIn("abc", df._redact("prefix abc ABC suffix", "AbC").lower())

    def test_emit_caps_a_huge_payload_to_one_line(self):
        output = io.StringIO()
        with unittest.mock.patch.object(df.sys, "stdout", output):
            with self.assertRaises(SystemExit) as raised:
                df.emit({"ok": True, "blob": "x" * (df.MAX_EMIT_BYTES + 1)})
        self.assertEqual(raised.exception.code, 1)
        lines = [line for line in output.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["error"], "Fetch response too large")
        self.assertLess(len(lines[0]), 200)

    def test_credentials_path_is_read_from_stdin(self):
        with tempfile.TemporaryDirectory() as tmp:
            previous = os.environ.get("XDG_CACHE_HOME")
            os.environ["XDG_CACHE_HOME"] = tmp
            try:
                creds = Path(tmp) / "hidden-name.json"
                df._write_private_json(creds, {
                    "accountName": "caregiver@example.com",
                    "password": "secret-password",
                    "region": "us",
                })

                class Stdin:
                    buffer = io.BytesIO((str(creds) + "\n").encode())

                output = io.StringIO()
                argv = ["dexcom_fetch.py", "--source-tag", "--credentials-stdin"]
                with unittest.mock.patch.object(df.sys, "argv", argv), \
                        unittest.mock.patch.object(df.sys, "stdin", Stdin()), \
                        unittest.mock.patch.object(df.sys, "stdout", output):
                    with self.assertRaises(SystemExit) as raised:
                        df.main()
                self.assertEqual(raised.exception.code, 0)
                payload = json.loads(output.getvalue())
                self.assertEqual(len(payload["sourceTag"]), 64)
                self.assertNotIn(str(creds), " ".join(argv))
                self.assertNotEqual(
                    payload["sourceTag"],
                    hashlib.sha256(df._identity_material({
                        "accountName": "caregiver@example.com",
                        "password": "secret-password",
                        "region": "us",
                    })).hexdigest(),
                )
            finally:
                if previous is None:
                    os.environ.pop("XDG_CACHE_HOME", None)
                else:
                    os.environ["XDG_CACHE_HOME"] = previous


if __name__ == "__main__":
    unittest.main()
