#!/usr/bin/env python3
"""Comprehensive unit tests for check_expensify.py, build_proposals_secret.py, and scan_targets.py."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from email.message import Message
from unittest import mock

import build_proposals_secret
import check_expensify
import scan_targets


class _FakeHttpResponse:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None, status: int = 200) -> None:
        self._body = body
        self.headers = headers or {}
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _make_http_error(
    url: str,
    code: int,
    body: str,
    headers: dict[str, str] | None = None,
) -> urllib.error.HTTPError:
    msg = Message()
    for key, val in (headers or {}).items():
        msg[key] = val
    return urllib.error.HTTPError(
        url=url,
        code=code,
        msg=f"HTTP {code}",
        hdrs=msg,
        fp=io.BytesIO(body.encode("utf-8")),
    )


class ParseIssueInputTests(unittest.TestCase):
    def test_accepts_numeric_and_hash_and_whitespace(self) -> None:
        self.assertEqual(check_expensify.parse_issue_input("110386", [110469]), 110386)
        self.assertEqual(check_expensify.parse_issue_input("#110386", [110469]), 110386)
        self.assertEqual(check_expensify.parse_issue_input("  #110386  ", [110469]), 110386)

    def test_accepts_expensify_issue_urls(self) -> None:
        self.assertEqual(
            check_expensify.parse_issue_input(
                "https://github.com/Expensify/App/issues/110386#new_comment_field",
                [],
            ),
            110386,
        )
        self.assertEqual(
            check_expensify.parse_issue_input(
                "https://github.com/expensify/app/issues/110469?foo=bar",
                [],
            ),
            110469,
        )

    def test_auto_and_blank_select_first_armed(self) -> None:
        self.assertEqual(check_expensify.parse_issue_input("auto", [110386, 110469]), 110386)
        self.assertEqual(check_expensify.parse_issue_input("AUTO", [110386, 110469]), 110386)
        self.assertEqual(check_expensify.parse_issue_input("", [110386, 110469]), 110386)
        self.assertEqual(check_expensify.parse_issue_input("   ", [110386]), 110386)

    def test_auto_without_armed_raises(self) -> None:
        with self.assertRaises(ValueError):
            check_expensify.parse_issue_input("auto", [])

    def test_rejects_evil_urls_and_invalid_inputs(self) -> None:
        bad_inputs = [
            "https://evil.com/Expensify/App/issues/110386",
            "https://github.com/OtherOrg/App/issues/110386",
            "abc",
            "0",
            "-5",
            "110386; rm -rf /",
        ]
        for bad in bad_inputs:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    check_expensify.parse_issue_input(bad, [110386])


class LoadProposalsTests(unittest.TestCase):
    def test_valid_and_hash_keys_and_trimming(self) -> None:
        raw = json.dumps({"110386": "  ## Proposal\nBody A  ", "#110469": "## Proposal\nBody B"})
        with mock.patch.dict(os.environ, {"PROPOSALS_JSON": raw}):
            parsed, returned_raw = check_expensify.load_proposals_from_env()
        self.assertEqual(returned_raw, raw)
        self.assertEqual(
            parsed,
            {
                110386: "## Proposal\nBody A",
                110469: "## Proposal\nBody B",
            },
        )

    def test_empty_malformed_and_non_dict(self) -> None:
        for raw in ("", "   ", "{bad json", '["not", "a", "dict"]'):
            with self.subTest(raw=raw):
                with mock.patch.dict(os.environ, {"PROPOSALS_JSON": raw}):
                    stderr = io.StringIO()
                    with contextlib.redirect_stderr(stderr):
                        parsed, _ = check_expensify.load_proposals_from_env()
                self.assertEqual(parsed, {})


class NtfyAndRetryTests(unittest.TestCase):
    def test_send_ntfy_posts_json_with_copy_action(self) -> None:
        captured: list[urllib.request.Request] = []

        def fake_urlopen(req: urllib.request.Request, timeout: int = 15) -> _FakeHttpResponse:
            captured.append(req)
            return _FakeHttpResponse(b'{"id":"ok"}')

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            check_expensify.send_ntfy(
                "secret-topic-xyz",
                "Test Title",
                "Test Message",
                priority=5,
                tags=["rotating_light", "moneybag"],
                click_url="https://github.com/Expensify/App/issues/110386#new_comment_field",
                actions=[{"action": "copy", "label": "Copy Proposal", "value": "## Proposal\nExact"}],
            )

        self.assertEqual(len(captured), 1)
        req = captured[0]
        self.assertEqual(req.full_url, "https://ntfy.sh/")
        self.assertEqual(req.get_header("Content-type"), "application/json; charset=utf-8")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["topic"], "secret-topic-xyz")
        self.assertEqual(body["title"], "Test Title")
        self.assertEqual(body["message"], "Test Message")
        self.assertEqual(body["priority"], 5)
        self.assertEqual(body["tags"], ["rotating_light", "moneybag"])
        self.assertEqual(
            body["click"], "https://github.com/Expensify/App/issues/110386#new_comment_field"
        )
        self.assertEqual(body["actions"][0]["action"], "copy")
        self.assertEqual(body["actions"][0]["value"], "## Proposal\nExact")

    def test_urlopen_with_retry_handles_429_503_and_urlerror(self) -> None:
        sleeps: list[float] = []
        url = "https://ntfy.sh/"
        req = urllib.request.Request(url, data=b"{}", method="POST")
        side_effects = [
            _make_http_error(url, 429, "rate limited", {"Retry-After": "3"}),
            _make_http_error(url, 503, "unavailable"),
            urllib.error.URLError("temporary dns"),
            _FakeHttpResponse(b'{"ok":true}'),
        ]
        with mock.patch("urllib.request.urlopen", side_effect=side_effects):
            data, _ = check_expensify.urlopen_with_retry(
                req, max_attempts=4, sleep_fn=sleeps.append, secrets=["MY_SECRET_TOKEN"]
            )
        self.assertEqual(data, b'{"ok":true}')
        self.assertEqual(len(sleeps), 3)
        self.assertEqual(sleeps[0], 3.0)

    def test_urlopen_with_retry_scrubs_secrets_on_failure(self) -> None:
        url = "https://ntfy.sh/"
        req = urllib.request.Request(url, data=b"{}", method="POST")
        err = _make_http_error(url, 400, "bad payload containing SUPER_SECRET_XYZ_999")
        try:
            with mock.patch("urllib.request.urlopen", side_effect=err):
                with self.assertRaises(check_expensify.HttpRequestError) as ctx:
                    check_expensify.urlopen_with_retry(
                        req, max_attempts=2, sleep_fn=lambda _: None, secrets=["SUPER_SECRET_XYZ_999"]
                    )
        finally:
            err.close()
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertNotIn("SUPER_SECRET_XYZ_999", str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))

    def test_graceful_degradation_when_copy_action_gets_413(self) -> None:
        posted_payloads: list[dict[str, object]] = []
        call_count = 0

        def fake_send_ntfy(topic, title, message, **kwargs):
            nonlocal call_count
            call_count += 1
            posted_payloads.append({"title": title, "message": message, "actions": kwargs.get("actions")})
            if call_count == 1:
                raise check_expensify.HttpRequestError(413, "payload too large")
            return None

        proposal = "## Proposal\n\n### Root cause\nClean verified fix."
        stderr = io.StringIO()
        stdout = io.StringIO()
        with mock.patch.object(check_expensify, "send_ntfy", side_effect=fake_send_ntfy):
            with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout):
                check_expensify.send_armed_alert(
                    "topic-secret",
                    110386,
                    "[$175] Test bug",
                    "https://github.com/Expensify/App/issues/110386",
                    comments=2,
                    proposal_text=proposal,
                    is_drill=False,
                    dry_run=False,
                    sleep_fn=lambda _: None,
                )

        # Call 1 failed 413 with copy, call 2 retried Alert #1 without copy, call 3 sent Alert #2 backup.
        self.assertEqual(len(posted_payloads), 3)
        self.assertTrue(any(a["action"] == "copy" for a in posted_payloads[0]["actions"]))
        self.assertFalse(any(a["action"] == "copy" for a in posted_payloads[1]["actions"]))
        self.assertEqual(posted_payloads[2]["message"], proposal)


class StateAndIsolationTests(unittest.TestCase):
    def test_corrupt_state_recovers_and_saves_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "seen.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{corrupt json!!!")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                loaded = check_expensify.load_state(path)
            self.assertEqual(loaded, {"initialized": False, "alerted_help_wanted": []})

            check_expensify.save_state(path, initialized=True, alerted_ids={110386, 110469})
            reloaded = check_expensify.load_state(path)
            self.assertEqual(reloaded, {"initialized": True, "alerted_help_wanted": [110386, 110469]})

    def test_per_issue_isolation_and_no_mark_on_alert_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "seen.json")
            check_expensify.save_state(state_path, initialized=True, alerted_ids=set())

            def fake_github_get(url: str, token, **kwargs):
                if url.endswith("/issues/110111"):
                    raise check_expensify.HttpRequestError(500, "boom")
                if url.endswith("/issues/110222"):
                    return {
                        "state": "open",
                        "labels": [{"name": "Help Wanted"}],
                        "comments": 3,
                        "title": "[$175] Fail send",
                        "html_url": "https://github.com/Expensify/App/issues/110222",
                    }
                if url.endswith("/issues/110333"):
                    return {
                        "state": "open",
                        "labels": [{"name": "Help Wanted"}],
                        "comments": 1,
                        "title": "[$175] Good alert",
                        "html_url": "https://github.com/Expensify/App/issues/110333",
                    }
                return {"total_count": 0, "items": []}

            def fake_send_armed(topic, num, title, html_url, **kwargs):
                if num == 110222:
                    raise check_expensify.HttpRequestError(503, "ntfy down")
                return None

            with mock.patch.object(check_expensify, "github_get", side_effect=fake_github_get):
                with mock.patch.object(check_expensify, "send_armed_alert", side_effect=fake_send_armed):
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        result = check_expensify.run_once(
                            token=None,
                            topic="t",
                            proposals={},
                            watched_issues=[110111, 110222, 110333],
                            state_path=state_path,
                            dry_run=False,
                            sent_live_ping=False,
                            secrets=[],
                            telemetry={},
                            sleep_fn=lambda _: None,
                        )

            self.assertFalse(result["all_failed"])
            self.assertEqual(result["new_alerts_sent"], 1)
            saved = check_expensify.load_state(state_path)
            # Only 110333 succeeded; 110222 MUST NOT be marked alerted!
            self.assertEqual(saved["alerted_help_wanted"], [110333])


class SecurityAndDrillAndLoopTests(unittest.TestCase):
    def test_zero_leak_across_drill_ping_and_errors(self) -> None:
        secret_topic = "ULTRA_PRIVATE_TOPIC_42918"
        proposal = (
            "## Proposal\n\n### What is the root cause of that problem?\n"
            "UNIQUE_PROPOSAL_CANARY_ALPHA_9876543210 details that must never appear in logs."
        )
        proposals_json = json.dumps({"110386": proposal})

        with tempfile.TemporaryDirectory() as tmp:
            summary_path = os.path.join(tmp, "summary.md")
            env = {
                "NTFY_TOPIC": secret_topic,
                "PROPOSALS_JSON": proposals_json,
                "GITHUB_STEP_SUMMARY": summary_path,
                "GITHUB_REPOSITORY": "surfingtheinanimatesenses/expensify-alerts",
            }
            stdout = io.StringIO()
            stderr = io.StringIO()

            def fake_urlopen(req: urllib.request.Request, timeout: int = 20):
                if "api.github.com" in req.full_url:
                    return _FakeHttpResponse(b'{"title":"[$175] Bug","comments":1,"resources":{"core":{"remaining":49,"limit":60}}}')
                # Force an error containing secrets to verify redaction.
                raise _make_http_error(req.full_url, 400, f"leak attempt {secret_topic} {proposal[:40]}")

            with mock.patch.dict(os.environ, env, clear=False):
                with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                    with mock.patch("time.sleep", return_value=None):
                        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                            rc_drill = check_expensify.main(["--test-issue", "auto"])
                            rc_ping = check_expensify.main(["--test-ping"])

            self.assertEqual(rc_drill, 1)
            self.assertEqual(rc_ping, 1)
            with open(summary_path, "r", encoding="utf-8") as fh:
                summary_text = fh.read()
            combined = stdout.getvalue() + stderr.getvalue() + summary_text
            self.assertNotIn(secret_topic, combined)
            self.assertNotIn("UNIQUE_PROPOSAL_CANARY_ALPHA_9876543210", combined)
            self.assertNotIn(proposal[:40], combined)

    def test_auto_drill_and_unarmed_drill(self) -> None:
        proposal = "## Proposal\n\n### What is the root cause of that problem?\nVerified root cause."
        posted: list[dict[str, object]] = []

        def fake_send_ntfy(topic, title, message, **kwargs):
            posted.append({"title": title, "message": message, "actions": kwargs.get("actions")})

        env = {"NTFY_TOPIC": "drill-topic", "PROPOSALS_JSON": json.dumps({"110386": proposal})}
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch.object(check_expensify, "github_get", return_value={"title": "[$175] Chat", "comments": 4}):
                with mock.patch.object(check_expensify, "send_ntfy", side_effect=fake_send_ntfy):
                    with mock.patch("time.sleep", return_value=None):
                        with contextlib.redirect_stdout(io.StringIO()):
                            rc_auto = check_expensify.main(["--test-issue", "auto"])

        self.assertEqual(rc_auto, 0)
        self.assertEqual(len(posted), 2)
        self.assertEqual(posted[0]["actions"][0]["action"], "copy")
        self.assertEqual(posted[0]["actions"][0]["label"], "Copy #110386 Proposal")
        self.assertEqual(posted[0]["actions"][0]["value"], proposal)
        self.assertEqual(posted[0]["actions"][1]["label"], "Open #110386 Comment")
        self.assertEqual(posted[1]["message"], proposal)
        self.assertIn("BACKUP COPY #110386", posted[1]["title"])

        # Unarmed drill sends diagnostic notice and returns exit code 1.
        posted.clear()
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch.object(check_expensify, "send_ntfy", side_effect=fake_send_ntfy):
                with contextlib.redirect_stderr(io.StringIO()):
                    rc_unarmed = check_expensify.main(["--test-issue", "#999999"])
        self.assertEqual(rc_unarmed, 1)
        self.assertEqual(len(posted), 1)
        self.assertIn("999999", posted[0]["title"])

    def test_strict_one_to_one_issue_binding_across_multiple_simultaneous_flips(self) -> None:
        proposal_a = "## Proposal\n\n### Root cause\nProposal A ONLY for 110386."
        proposal_b = "## Proposal\n\n### Root cause\nProposal B ONLY for 110469."
        sent: list[dict[str, object]] = []

        def fake_github_get(url: str, token, **kwargs):
            if url.endswith("/issues/110386"):
                return {
                    "state": "open",
                    "labels": [{"name": "Help Wanted"}],
                    "comments": 2,
                    "title": "[$175] Unread marker issue",
                    "html_url": "https://github.com/Expensify/App/issues/110386",
                }
            if url.endswith("/issues/110469"):
                return {
                    "state": "open",
                    "labels": [{"name": "Help Wanted"}],
                    "comments": 3,
                    "title": "[$175] Group by skeleton issue",
                    "html_url": "https://github.com/Expensify/App/issues/110469",
                }
            return {
                "total_count": 1,
                "items": [
                    {
                        "number": 110999,
                        "title": "[$250] Fresh unarmed web bug",
                        "body": "[x] Windows: Chrome",
                        "comments": 0,
                        "html_url": "https://github.com/Expensify/App/issues/110999",
                    }
                ],
            }

        def fake_send_ntfy(topic, title, message, **kwargs):
            sent.append(
                {
                    "title": title,
                    "message": message,
                    "click_url": kwargs.get("click_url"),
                    "actions": kwargs.get("actions") or [],
                }
            )

        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "seen.json")
            check_expensify.save_state(state_path, initialized=True, alerted_ids=set())
            with mock.patch.object(check_expensify, "github_get", side_effect=fake_github_get):
                with mock.patch.object(check_expensify, "send_ntfy", side_effect=fake_send_ntfy):
                    with contextlib.redirect_stdout(io.StringIO()):
                        result = check_expensify.run_once(
                            token=None,
                            topic="t",
                            proposals={110386: proposal_a, 110469: proposal_b},
                            watched_issues=[110386, 110469],
                            state_path=state_path,
                            dry_run=False,
                            sent_live_ping=False,
                            secrets=[],
                            telemetry={},
                            sleep_fn=lambda _: None,
                        )

        self.assertEqual(result["new_alerts_sent"], 3)
        # 2 alerts for #110386, 2 alerts for #110469, 1 unarmed alert for #110999.
        self.assertEqual(len(sent), 5)

        a1, a2, b1, b2, u1 = sent
        self.assertIn("#110386", a1["title"])
        self.assertEqual(a1["actions"][0]["label"], "Copy #110386 Proposal")
        self.assertEqual(a1["actions"][0]["value"], proposal_a)
        self.assertEqual(a1["actions"][1]["label"], "Open #110386 Comment")
        self.assertEqual(a2["message"], proposal_a)
        self.assertIn("BACKUP COPY #110386", a2["title"])

        self.assertIn("#110469", b1["title"])
        self.assertEqual(b1["actions"][0]["label"], "Copy #110469 Proposal")
        self.assertEqual(b1["actions"][0]["value"], proposal_b)
        self.assertEqual(b1["actions"][1]["label"], "Open #110469 Comment")
        self.assertEqual(b2["message"], proposal_b)
        self.assertIn("BACKUP COPY #110469", b2["title"])

        self.assertIn("UNARMED", u1["title"])
        self.assertIn("#110999", u1["title"])
        self.assertFalse(any(act.get("action") == "copy" for act in u1["actions"]))

    def test_micro_burst_loop_exits_early_on_change(self) -> None:
        calls = 0

        def fake_run_once(**kwargs):
            nonlocal calls
            calls += 1
            return {
                "changed": calls == 2,
                "watched_rows": [],
                "errors": [],
                "all_failed": False,
                "new_alerts_sent": 1 if calls == 2 else 0,
            }

        with mock.patch.dict(os.environ, {"NTFY_TOPIC": "t", "PROPOSALS_JSON": ""}, clear=False):
            with mock.patch.object(check_expensify, "run_once", side_effect=fake_run_once):
                with mock.patch("time.sleep", return_value=None) as sleep_mock:
                    with contextlib.redirect_stdout(io.StringIO()):
                        rc = check_expensify.main(["--loop-seconds", "200", "--interval-seconds", "10"])

        self.assertEqual(rc, 0)
        self.assertEqual(calls, 2)
        sleep_mock.assert_called_once_with(10)


class BuildProposalsSecretTests(unittest.TestCase):
    def test_validation_rejects_non_ascii_missing_header_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "100-proposal.md"), "w", encoding="utf-8") as fh:
                fh.write("## Proposal\nContains em-dash \u2014 bad.")
            with open(os.path.join(tmp, "101-proposal.md"), "w", encoding="utf-8") as fh:
                fh.write("Missing header text.")
            with open(os.path.join(tmp, "102-proposal.md"), "w", encoding="utf-8") as fh:
                fh.write("## Proposal\n" + ("a" * 4050))
            with contextlib.redirect_stdout(io.StringIO()):
                mapping, errors = build_proposals_secret.collect_and_validate_proposals(tmp)
        self.assertEqual(mapping, {})
        self.assertEqual(len(errors), 3)

    def test_duplicate_proposal_content_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            shared = "## Proposal\n\n### Root cause\nIdentical body copied twice."
            with open(os.path.join(tmp, "110386-proposal.md"), "w", encoding="utf-8") as fh:
                fh.write(shared)
            with open(os.path.join(tmp, "110469-proposal.md"), "w", encoding="utf-8") as fh:
                fh.write(shared)
            with contextlib.redirect_stdout(io.StringIO()):
                mapping, errors = build_proposals_secret.collect_and_validate_proposals(tmp)
        self.assertTrue(any("Duplicate proposal content between #110386 and #110469" in err for err in errors))
        self.assertEqual(sorted(mapping.keys()), ["110386"])

    def test_valid_proposal_round_trips_into_watcher_loader(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            text = "## Proposal\n\n### What is the root cause of that problem?\nPure ASCII body."
            with open(os.path.join(tmp, "110386-proposal.md"), "w", encoding="utf-8") as fh:
                fh.write(text)
            with contextlib.redirect_stdout(io.StringIO()):
                mapping, errors = build_proposals_secret.collect_and_validate_proposals(tmp)
        self.assertEqual(errors, [])
        payload = json.dumps(mapping, separators=(",", ":"), ensure_ascii=True)
        with mock.patch.dict(os.environ, {"PROPOSALS_JSON": payload}):
            loaded, _ = check_expensify.load_proposals_from_env()
        self.assertEqual(loaded, {110386: text})


class ScanTargetsTests(unittest.TestCase):
    def test_classify_platform(self) -> None:
        self.assertEqual(scan_targets.classify_platform("[x] Windows\n[ ] iOS"), (True, "Web"))
        self.assertEqual(scan_targets.classify_platform("[x] MacOS\n[x] Android"), (True, "Web+Mobile"))
        self.assertEqual(scan_targets.classify_platform("[ ] Windows\n[x] iOS"), (False, "Mobile-only"))
        self.assertEqual(scan_targets.classify_platform("no boxes"), (True, "Unspecified"))

    def test_analyze_comments(self) -> None:
        comments = [
            {"user": {"login": "melvin-bot[bot]"}, "body": "### Issue Analysis\nCould not solve"},
            {"user": {"login": "alice"}, "body": "## Proposal\nMy fix"},
            {"user": {"login": "alice"}, "body": "## Proposal\nUpdated fix"},
            {"user": {"login": "bob"}, "body": "Just bumping"},
        ]
        melvin, authors = scan_targets.analyze_comments(comments)
        self.assertEqual(melvin, "Melvin: FAILED (Issue Analysis)")
        self.assertEqual(authors, ["alice"])


if __name__ == "__main__":
    unittest.main()
