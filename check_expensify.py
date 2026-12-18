#!/usr/bin/env python3
"""Alert-only Expensify/App Help Wanted watcher using ntfy.sh JSON Publish API.

NEVER posts comments or interacts with GitHub issues as a writer.
Designed to run on GitHub Actions (free on public repos) or locally.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterable

REPO = "Expensify/App"
WATCHED_ISSUES = [110386, 110469, 110174, 110390]
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen.json")
MAX_SEEN_IDS = 300
MAX_NTFY_MESSAGE_BYTES = 4000
MAX_NTFY_COPY_ACTION_BYTES = 8000
NTFY_JSON_URL = "https://ntfy.sh/"
RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}
USER_AGENT = "expensify-bounty-watcher"

WEB_PLATFORM_RE = re.compile(r"\[x\]\s*(Windows|MacOS)", re.IGNORECASE)
MOBILE_PLATFORM_RE = re.compile(r"\[x\]\s*(iOS|Android)", re.IGNORECASE)
PRICE_RE = re.compile(r"\[\$\s*(\d+)\]")
ISSUE_URL_RE = re.compile(
    r"^https://github\.com/Expensify/App/issues/(\d+)(?:[#/?].*)?$",
    re.IGNORECASE,
)


class HttpRequestError(RuntimeError):
    """Raised when an HTTP request fails after retries."""

    def __init__(self, status_code: int | None, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def collect_secrets(
    topic: str = "",
    raw_proposals_json: str = "",
    proposals: dict[int, str] | None = None,
) -> list[str]:
    """Collect sensitive values (and edge slices) so they are scrubbed from output."""
    candidates: set[str] = set()
    if topic and topic.strip():
        candidates.add(topic.strip())
    if raw_proposals_json and raw_proposals_json.strip():
        candidates.add(raw_proposals_json.strip())
    if proposals:
        for text in proposals.values():
            stripped = text.strip()
            if not stripped:
                continue
            candidates.add(stripped)
            if len(stripped) > 40:
                candidates.add(stripped[:40])
                candidates.add(stripped[-40:])
    # Scrub longest strings first so partial slices do not leave remnants.
    return sorted(candidates, key=len, reverse=True)


def sanitize_text(text: str, secrets: Iterable[str]) -> str:
    """Replace any occurrence of known secret strings with [REDACTED]."""
    out = str(text)
    for secret in secrets:
        if secret and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out


def parse_issue_input(raw: str | None, armed_ids: list[int]) -> int:
    """Parse flexible issue input ('110386', '#110386', Expensify URL, or 'auto')."""
    cleaned = (raw or "").strip()
    if not cleaned or cleaned.lower() == "auto":
        if not armed_ids:
            raise ValueError("No armed proposals found in PROPOSALS_JSON.")
        return armed_ids[0]

    url_match = ISSUE_URL_RE.match(cleaned)
    if url_match:
        num = int(url_match.group(1))
        if num <= 0:
            raise ValueError(f"Issue number must be positive, got {num}.")
        return num

    stripped = cleaned.lstrip("#").strip()
    if stripped.isdigit():
        num = int(stripped)
        if num <= 0:
            raise ValueError(f"Issue number must be positive, got {num}.")
        return num

    raise ValueError(
        "Invalid issue input. Use a number (e.g. 110386 or #110386), "
        "an Expensify/App issue URL, or 'auto'."
    )


def _compute_retry_delay(attempt: int, retry_after_header: str | None) -> float:
    if retry_after_header:
        val = retry_after_header.strip()
        if val.isdigit():
            return min(float(int(val)), 15.0)
        try:
            parsed = float(val)
            if parsed >= 0:
                return min(parsed, 15.0)
        except ValueError:
            pass
    base = 1.0 * (2**attempt)
    return min(base + random.uniform(0.0, 0.25), 15.0)


def urlopen_with_retry(
    req: urllib.request.Request,
    *,
    timeout: int = 20,
    max_attempts: int = 4,
    sleep_fn: Callable[[float], None] = time.sleep,
    secrets: Iterable[str] = (),
) -> tuple[bytes, dict[str, str]]:
    """Execute HTTP request with retry/backoff and secret-scrubbed errors."""
    secret_list = list(secrets)
    attempts = max(1, max_attempts)
    last_status: int | None = None
    last_error = "unknown error"

    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read()
                headers = {k.lower(): v for k, v in resp.headers.items()}
                return data, headers
        except urllib.error.HTTPError as exc:
            last_status = exc.code
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                body = ""
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            safe_url = sanitize_text(req.full_url, secret_list)
            safe_body = sanitize_text(body, secret_list)
            last_error = f"HTTP {exc.code} for {safe_url}: {safe_body}"
            if exc.code in RETRYABLE_HTTP_CODES and attempt < attempts - 1:
                sleep_fn(_compute_retry_delay(attempt, retry_after))
                continue
            raise HttpRequestError(exc.code, last_error) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_status = None
            safe_url = sanitize_text(req.full_url, secret_list)
            last_error = f"Network error for {safe_url}: {sanitize_text(str(exc), secret_list)}"
            if attempt < attempts - 1:
                sleep_fn(_compute_retry_delay(attempt, None))
                continue
            raise HttpRequestError(None, last_error) from exc

    raise HttpRequestError(last_status, last_error)


def github_get(
    url: str,
    token: str | None,
    *,
    telemetry: dict[str, Any] | None = None,
    secrets: Iterable[str] = (),
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Any:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    raw, resp_headers = urlopen_with_retry(
        req, timeout=20, max_attempts=4, sleep_fn=sleep_fn, secrets=secrets
    )
    if telemetry is not None:
        rem = resp_headers.get("x-ratelimit-remaining")
        lim = resp_headers.get("x-ratelimit-limit")
        if rem is not None:
            telemetry["rate_limit_remaining"] = rem
        if lim is not None:
            telemetry["rate_limit_limit"] = lim
    return json.loads(raw.decode("utf-8"))


def send_ntfy(
    topic: str,
    title: str,
    message: str,
    *,
    priority: int = 3,
    tags: list[str] | None = None,
    click_url: str | None = None,
    actions: list[dict[str, Any]] | None = None,
    secrets: Iterable[str] = (),
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Publish a notification via ntfy.sh JSON Publish API."""
    if not topic:
        print("WARN: NTFY_TOPIC is empty; skipping push notification.", file=sys.stderr)
        return

    payload: dict[str, Any] = {
        "topic": topic,
        "title": title,
        "message": message,
        "priority": int(priority),
    }
    if tags:
        payload["tags"] = list(tags)
    if click_url:
        payload["click"] = click_url
    if actions:
        payload["actions"] = list(actions)

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        NTFY_JSON_URL,
        data=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    secret_list = list(secrets) + [topic, message]
    urlopen_with_retry(
        req, timeout=15, max_attempts=4, sleep_fn=sleep_fn, secrets=secret_list
    )


def load_state(path: str) -> dict[str, Any]:
    if not os.path.exists(path):
        return {"initialized": False, "alerted_help_wanted": []}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, OSError) as exc:
        print(
            f"WARN: Could not read state file {path} ({exc}); resetting to clean defaults.",
            file=sys.stderr,
        )
        return {"initialized": False, "alerted_help_wanted": []}
    if not isinstance(data, dict):
        print(f"WARN: State file {path} is not a JSON object; resetting.", file=sys.stderr)
        return {"initialized": False, "alerted_help_wanted": []}
    alerted_raw = data.get("alerted_help_wanted", [])
    if not isinstance(alerted_raw, list):
        alerted_raw = []
    alerted_clean: set[int] = set()
    for item in alerted_raw:
        try:
            alerted_clean.add(int(item))
        except (TypeError, ValueError):
            continue
    return {
        "initialized": bool(data.get("initialized", False)),
        "alerted_help_wanted": sorted(alerted_clean),
    }


def save_state(path: str, initialized: bool, alerted_ids: set[int]) -> None:
    capped = sorted(alerted_ids)[-MAX_SEEN_IDS:]
    payload = {
        "initialized": bool(initialized),
        "alerted_help_wanted": capped,
    }
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".seen.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def load_proposals_from_env() -> tuple[dict[int, str], str]:
    """Load PROPOSALS_JSON from environment without ever logging secret contents."""
    raw = os.environ.get("PROPOSALS_JSON") or ""
    if not raw.strip():
        return {}, raw
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        print(
            "WARN: PROPOSALS_JSON could not be parsed as valid JSON; ignoring.",
            file=sys.stderr,
        )
        return {}, raw
    if not isinstance(parsed, dict):
        print(
            "WARN: PROPOSALS_JSON must be a JSON object mapping issue numbers to text; ignoring.",
            file=sys.stderr,
        )
        return {}, raw
    proposals: dict[int, str] = {}
    for key, val in parsed.items():
        if not isinstance(val, str) or not val.strip():
            continue
        cleaned_key = str(key).strip().lstrip("#").strip()
        try:
            num = int(cleaned_key)
        except ValueError:
            continue
        if num > 0:
            proposals[num] = val.strip()
    return proposals, raw


def extract_bounty_price(title: str) -> str | None:
    match = PRICE_RE.search(title or "")
    if match:
        return f"${match.group(1)}"
    return None


def classify_platforms(body: str) -> tuple[bool, str]:
    text = body or ""
    has_web = bool(WEB_PLATFORM_RE.search(text))
    has_mobile = bool(MOBILE_PLATFORM_RE.search(text))
    if has_web and has_mobile:
        return True, "Web+Mobile"
    if has_web:
        return True, "Web"
    if has_mobile:
        return False, "Mobile-only"
    return True, "Unspecified (check body)"


def send_proposal_copy_notification(
    topic: str,
    num: int,
    proposal_text: str,
    html_url: str,
    *,
    title: str = "",
    dry_run: bool,
    secrets: Iterable[str] = (),
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Send Alert #2 containing the pure raw proposal text (backup long-press copy)."""
    comment_url = f"{html_url}#new_comment_field"
    encoded_len = len(proposal_text.encode("utf-8"))
    can_attach_copy = encoded_len <= MAX_NTFY_COPY_ACTION_BYTES

    actions: list[dict[str, Any]] = []
    if can_attach_copy:
        actions.append({"action": "copy", "label": f"Copy #{num} Proposal", "value": proposal_text})
    actions.append({"action": "view", "label": f"Open #{num} Comment", "url": comment_url})

    short_title = " ".join((title or "").split())
    if len(short_title) > 48:
        short_title = short_title[:45].rstrip() + "..."
    backup_title = (
        f"BACKUP COPY #{num}: {short_title}"
        if short_title
        else f"BACKUP COPY #{num} (Long-press body -> Copy)"
    )

    if encoded_len > MAX_NTFY_MESSAGE_BYTES:
        print(
            f"  WARN: Proposal for #{num} is {encoded_len} bytes "
            f"(> {MAX_NTFY_MESSAGE_BYTES}); sending pointer notice instead."
        )
        if dry_run:
            print(
                f"  [DRY-RUN] Would send oversized backup notice for #{num} "
                f"({encoded_len} bytes, copy_btn={can_attach_copy}) -> {comment_url}"
            )
            return
        send_ntfy(
            topic,
            title=f"BACKUP PROPOSAL #{num} (Too long for body)",
            message=(
                f"Proposal #{num} is {encoded_len} bytes (ntfy body cap is 4096 bytes). "
                f"Use the Copy #{num} Proposal button or open proposals/{num}-proposal.md."
            ),
            priority=4,
            tags=["warning", "clipboard"],
            click_url=comment_url,
            actions=actions,
            secrets=secrets,
            sleep_fn=sleep_fn,
        )
        print(f"  SENT oversized backup notice for #{num} ({encoded_len} bytes)")
        return

    if dry_run:
        print(
            f"  [DRY-RUN] Would send Alert #2 backup pure-body copy for #{num} "
            f"({encoded_len} bytes, copy_btn=True) -> {comment_url}"
        )
        return

    send_ntfy(
        topic,
        title=backup_title,
        message=proposal_text,
        priority=4,
        tags=["clipboard"],
        click_url=comment_url,
        actions=actions,
        secrets=secrets,
        sleep_fn=sleep_fn,
    )
    print(f"  SENT Alert #2 backup pure-body copy for #{num} ({encoded_len} bytes)")


def send_armed_alert(
    topic: str,
    num: int,
    title: str,
    html_url: str,
    *,
    comments: int | None = None,
    proposal_text: str | None = None,
    is_drill: bool = False,
    dry_run: bool = False,
    secrets: Iterable[str] = (),
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Send urgent Alert #1 (strictly bound to #num) + pure-body Alert #2 backup if armed."""
    comment_url = f"{html_url}#new_comment_field"
    price = extract_bounty_price(title)
    prefix = "[DRILL] " if is_drill else ""
    if proposal_text:
        alert_title = f"{prefix}READY TO PASTE: Expensify #{num} is HELP WANTED!"
    else:
        alert_title = f"{prefix}UNARMED Watched Issue: Expensify #{num} is HELP WANTED (No Proposal)"

    meta_parts: list[str] = []
    if price:
        meta_parts.append(price)
    if comments is not None:
        meta_parts.append(f"Comments: {comments}")
    meta_line = " | ".join(meta_parts)

    lines: list[str] = []
    if title:
        lines.append(title)
    if meta_line:
        lines.append(meta_line)
    if proposal_text:
        lines.append(
            f"1. Tap 'Copy #{num} Proposal'  2. Tap 'Open #{num} Comment'  3. Paste & Post."
        )
    else:
        lines.append(
            f"No armed proposal for #{num}. Open issue to review comments before drafting."
        )
    alert_body = "\n".join(lines)

    base_actions: list[dict[str, Any]] = [
        {"action": "view", "label": f"Open #{num} Comment", "url": comment_url},
        {"action": "view", "label": f"View #{num} Issue", "url": html_url},
    ]

    prop_bytes = len(proposal_text.encode("utf-8")) if proposal_text else 0
    has_copy_action = bool(proposal_text and prop_bytes <= MAX_NTFY_COPY_ACTION_BYTES)
    actions_with_copy: list[dict[str, Any]] = (
        [{"action": "copy", "label": f"Copy #{num} Proposal", "value": proposal_text}] + base_actions
        if has_copy_action
        else base_actions
    )

    if dry_run:
        print(
            f"  [DRY-RUN] Would send Alert #1: {alert_title} "
            f"(copy_btn={has_copy_action}, prop_bytes={prop_bytes}) -> {comment_url}"
        )
        if proposal_text:
            send_proposal_copy_notification(
                topic,
                num,
                proposal_text,
                html_url,
                title=title,
                dry_run=True,
                secrets=secrets,
                sleep_fn=sleep_fn,
            )
        return

    try:
        send_ntfy(
            topic,
            title=alert_title,
            message=alert_body,
            priority=5,
            tags=["rotating_light", "moneybag"] if proposal_text else ["bell", "warning"],
            click_url=comment_url,
            actions=actions_with_copy,
            secrets=secrets,
            sleep_fn=sleep_fn,
        )
    except HttpRequestError as exc:
        if has_copy_action and exc.status_code in {400, 413}:
            print(
                f"  WARN: Alert #1 with copy action got HTTP {exc.status_code} for #{num}; "
                "retrying without copy action so alert is not lost.",
                file=sys.stderr,
            )
            send_ntfy(
                topic,
                title=alert_title,
                message=alert_body,
                priority=5,
                tags=["rotating_light", "moneybag"],
                click_url=comment_url,
                actions=base_actions,
                secrets=secrets,
                sleep_fn=sleep_fn,
            )
        else:
            raise

    print(f"  SENT Alert #1 for #{num} (copy_btn={has_copy_action})")

    if proposal_text:
        sleep_fn(0.5)
        send_proposal_copy_notification(
            topic,
            num,
            proposal_text,
            html_url,
            title=title,
            dry_run=False,
            secrets=secrets,
            sleep_fn=sleep_fn,
        )


def write_step_summary(
    *,
    mode: str,
    watched_rows: list[dict[str, Any]],
    armed_ids: list[int],
    rate_limit: str,
    errors: list[str],
    secrets: Iterable[str],
) -> None:
    """Append a non-secret Markdown diagnostic table to GITHUB_STEP_SUMMARY if set."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY") or ""
    if not summary_path:
        return
    lines = [
        f"### Expensify Watcher Run (`{mode}`)",
        f"- **Armed proposal IDs:** `{armed_ids}`",
        f"- **GitHub rate limit remaining:** `{rate_limit}`",
        "",
    ]
    if watched_rows:
        lines.extend(
            [
                "| Issue | State | Help Wanted | Comments | Armed |",
                "| :--- | :---: | :---: | :---: | :---: |",
            ]
        )
        for row in watched_rows:
            lines.append(
                f"| #{row['num']} | {row['state']} | {row['hw']} | {row['comments']} | {row['armed']} |"
            )
        lines.append("")
    if errors:
        lines.append("#### Warnings / Errors")
        for err in errors:
            lines.append(f"- `{sanitize_text(err, secrets)}`")
        lines.append("")
    content = sanitize_text("\n".join(lines) + "\n", secrets)
    try:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(content)
    except OSError as exc:
        print(f"WARN: Could not write GITHUB_STEP_SUMMARY: {exc}", file=sys.stderr)


def run_once(
    *,
    token: str | None,
    topic: str,
    proposals: dict[int, str],
    watched_issues: list[int],
    state_path: str,
    dry_run: bool,
    sent_live_ping: bool,
    secrets: list[str],
    telemetry: dict[str, Any],
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Execute one full watcher pass (Check A + Check B) with per-issue isolation."""
    state = load_state(state_path)
    was_initialized = bool(state["initialized"])
    alerted_ids: set[int] = set(state["alerted_help_wanted"])
    original_alerted = set(alerted_ids)
    watched_set = set(watched_issues)
    armed_ids = sorted(proposals.keys())

    watched_rows: list[dict[str, Any]] = []
    errors: list[str] = []
    check_a_ok = 0
    check_a_fail = 0
    check_b_ok = False
    new_alerts_sent = 0

    print(
        f"=== Check A: Watched Issues ({len(watched_issues)}) | Armed proposals: {armed_ids} ==="
    )
    for num in watched_issues:
        try:
            issue = github_get(
                f"https://api.github.com/repos/{REPO}/issues/{num}",
                token,
                telemetry=telemetry,
                secrets=secrets,
                sleep_fn=sleep_fn,
            )
            check_a_ok += 1
        except Exception as exc:
            check_a_fail += 1
            msg = f"Check A failed for #{num}: {sanitize_text(str(exc), secrets)}"
            errors.append(msg)
            print(f"  WARN: {msg}", file=sys.stderr)
            continue

        issue_state = issue.get("state", "unknown")
        labels = [lbl.get("name", "") for lbl in issue.get("labels", [])]
        is_hw = "Help Wanted" in labels
        comments = issue.get("comments", 0)
        title = issue.get("title", "")
        html_url = issue.get("html_url", f"https://github.com/{REPO}/issues/{num}")
        armed = num in proposals
        watched_rows.append(
            {
                "num": num,
                "state": issue_state,
                "hw": "YES" if is_hw else "no",
                "comments": comments,
                "armed": "YES" if armed else "no",
            }
        )
        print(
            f"  #{num} [{issue_state}] HW={is_hw} comments={comments} "
            f"armed={armed} labels={labels}"
        )

        if issue_state == "open" and is_hw and num not in alerted_ids:
            try:
                send_armed_alert(
                    topic,
                    num,
                    title,
                    html_url,
                    comments=comments,
                    proposal_text=proposals.get(num),
                    is_drill=False,
                    dry_run=dry_run,
                    secrets=secrets,
                    sleep_fn=sleep_fn,
                )
                if not dry_run:
                    alerted_ids.add(num)
                    new_alerts_sent += 1
            except Exception as exc:
                msg = f"Alert send failed for #{num}: {sanitize_text(str(exc), secrets)}"
                errors.append(msg)
                print(f"  ERROR: {msg}", file=sys.stderr)

    # Check B: Newly labeled Web-compatible Help Wanted issues
    query = f'repo:{REPO} is:issue is:open label:"Help Wanted" -label:"Awaiting Payment"'
    search_url = (
        f"https://api.github.com/search/issues?q={urllib.parse.quote(query)}"
        f"&sort=updated&order=desc&per_page=15"
    )
    print("\n=== Check B: Search Open Help Wanted (Web-compatible) ===")
    items: list[dict[str, Any]] = []
    try:
        search_res = github_get(
            search_url,
            token,
            telemetry=telemetry,
            secrets=secrets,
            sleep_fn=sleep_fn,
        )
        items = search_res.get("items", [])
        check_b_ok = True
        print(f"  Total reported={search_res.get('total_count', '?')}, fetched={len(items)}")
    except Exception as exc:
        msg = f"Check B search failed: {sanitize_text(str(exc), secrets)}"
        errors.append(msg)
        print(f"  WARN: {msg}", file=sys.stderr)

    if check_b_ok:
        if not was_initialized:
            seeded = []
            for item in items:
                num = int(item["number"])
                if num not in watched_set and num not in alerted_ids:
                    alerted_ids.add(num)
                    seeded.append(num)
            print(
                f"  First-run seeding: recorded {len(seeded)} existing Help Wanted "
                f"issues without alerting: {seeded}"
            )
            for item in items:
                num = int(item["number"])
                is_web_friendly, plat = classify_platforms(item.get("body", ""))
                print(
                    f"    #{num} [{plat} | web_ok={is_web_friendly} | "
                    f"c={item.get('comments', 0)}] {item.get('title', '')[:80]}"
                )

            msg = (
                f"Expensify Watcher is LIVE! Monitoring watched issues {watched_issues} "
                f"+ new Web Help Wanted drops. Armed proposals: {armed_ids}."
            )
            if dry_run:
                print(f"  [DRY-RUN] Would mark initialized=True and send live ping: {msg}")
            elif topic and not sent_live_ping:
                try:
                    send_ntfy(
                        topic,
                        title="Expensify Watcher is LIVE",
                        message=msg,
                        priority=3,
                        tags=["white_check_mark", "bell"],
                        secrets=secrets,
                        sleep_fn=sleep_fn,
                    )
                    print("  Sent first-run confirmation ping.")
                except Exception as exc:
                    err = f"First-run ping failed: {sanitize_text(str(exc), secrets)}"
                    errors.append(err)
                    print(f"  WARN: {err}", file=sys.stderr)
        else:
            for item in items:
                num = int(item["number"])
                is_web_friendly, plat = classify_platforms(item.get("body", ""))
                comments = item.get("comments", 0)
                title = item.get("title", "")
                html_url = item.get("html_url", f"https://github.com/{REPO}/issues/{num}")
                print(
                    f"  #{num} [{plat} | web_ok={is_web_friendly} | "
                    f"c={comments} | seen={num in alerted_ids}] {title[:70]}"
                )

                if not is_web_friendly or num in alerted_ids:
                    continue

                price = extract_bounty_price(title)
                comment_url = f"{html_url}#new_comment_field"
                if num in proposals:
                    try:
                        send_armed_alert(
                            topic,
                            num,
                            title,
                            html_url,
                            comments=comments,
                            proposal_text=proposals[num],
                            is_drill=False,
                            dry_run=dry_run,
                            secrets=secrets,
                            sleep_fn=sleep_fn,
                        )
                        if not dry_run:
                            alerted_ids.add(num)
                            new_alerts_sent += 1
                    except Exception as exc:
                        err = f"Check B alert failed for #{num}: {sanitize_text(str(exc), secrets)}"
                        errors.append(err)
                        print(f"  ERROR: {err}", file=sys.stderr)
                else:
                    actions = [
                        {"action": "view", "label": f"Open #{num} Issue", "url": html_url},
                        {"action": "view", "label": f"Open #{num} Comment", "url": comment_url},
                    ]
                    alert_title = f"UNARMED Web Help Wanted: #{num} (No Proposal Yet)"
                    price_str = f" | {price}" if price else ""
                    alert_body = (
                        f"{title}\n"
                        f"Platform: {plat}{price_str} | Comments: {comments}\n"
                        f"No armed proposal for #{num}. Review comments before drafting."
                    )
                    if dry_run:
                        print(
                            f"  [DRY-RUN] Would send ntfy alert: {alert_title} -> {comment_url}"
                        )
                    else:
                        try:
                            send_ntfy(
                                topic,
                                title=alert_title,
                                message=alert_body,
                                priority=4,
                                tags=["bell", "dollar"],
                                click_url=comment_url,
                                actions=actions,
                                secrets=secrets,
                                sleep_fn=sleep_fn,
                            )
                            alerted_ids.add(num)
                            new_alerts_sent += 1
                            print(f"  SENT alert for #{num}")
                        except Exception as exc:
                            err = (
                                f"Check B alert failed for #{num}: "
                                f"{sanitize_text(str(exc), secrets)}"
                            )
                            errors.append(err)
                            print(f"  ERROR: {err}", file=sys.stderr)

    # Mark initialized only when Check B actually succeeded (avoid blind seeding on failure).
    new_initialized = was_initialized or check_b_ok
    changed = (new_initialized != was_initialized) or (alerted_ids != original_alerted)
    if changed and not dry_run:
        save_state(state_path, initialized=new_initialized, alerted_ids=alerted_ids)
        print(
            f"\nUpdated {state_path} (initialized={new_initialized}, "
            f"count={len(sorted(alerted_ids)[-MAX_SEEN_IDS:])})."
        )
    elif dry_run:
        print("\n[DRY-RUN] Did not modify seen.json or send notifications.")
    else:
        print("\nNo state changes.")

    all_failed = (check_a_ok == 0 and check_a_fail > 0) and (not check_b_ok)
    return {
        "changed": changed,
        "watched_rows": watched_rows,
        "errors": errors,
        "all_failed": all_failed,
        "new_alerts_sent": new_alerts_sent,
    }


def _send_diagnostic_notice(
    topic: str,
    title: str,
    message: str,
    *,
    dry_run: bool,
    secrets: list[str],
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    if dry_run or not topic:
        return
    try:
        send_ntfy(
            topic,
            title=title,
            message=message,
            priority=4,
            tags=["warning"],
            secrets=secrets,
            sleep_fn=sleep_fn,
        )
    except Exception as exc:
        print(
            f"WARN: Failed to send diagnostic ntfy notice: {sanitize_text(str(exc), secrets)}",
            file=sys.stderr,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Alert-only Expensify Help Wanted watcher.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print actions without sending alerts or modifying seen.json.",
    )
    parser.add_argument(
        "--test-ping",
        action="store_true",
        help="Check GitHub connectivity and send a live health ping to ntfy.",
    )
    parser.add_argument(
        "--test-issue",
        type=str,
        default=None,
        help="Drill the alert + copy flow for an issue number, #num, URL, or 'auto'.",
    )
    parser.add_argument(
        "--loop-seconds",
        type=int,
        default=0,
        help="If > 0, poll repeatedly up to this many seconds (exits early if an alert fires).",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=50,
        help="Seconds to sleep between loop passes when --loop-seconds > 0.",
    )
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or None
    topic = (os.environ.get("NTFY_TOPIC") or "").strip()
    proposals, raw_proposals = load_proposals_from_env()
    armed_ids = sorted(proposals.keys())
    watched_issues = sorted(set(WATCHED_ISSUES) | set(armed_ids))
    secrets = collect_secrets(topic=topic, raw_proposals_json=raw_proposals, proposals=proposals)
    telemetry: dict[str, Any] = {}

    if args.test_issue is not None:
        try:
            num = parse_issue_input(args.test_issue, armed_ids)
        except ValueError as exc:
            err_msg = str(exc)
            print(f"ERROR: {err_msg}", file=sys.stderr)
            _send_diagnostic_notice(
                topic,
                title="Drill Input Error",
                message=f"Could not parse test_issue input. {err_msg} Armed: {armed_ids}.",
                dry_run=args.dry_run,
                secrets=secrets,
            )
            write_step_summary(
                mode="drill_proposal",
                watched_rows=[],
                armed_ids=armed_ids,
                rate_limit="n/a",
                errors=[err_msg],
                secrets=secrets,
            )
            return 1

        if num not in proposals:
            err_msg = (
                f"Issue #{num} has no armed proposal in PROPOSALS_JSON. "
                f"Armed proposals: {armed_ids}."
            )
            print(f"ERROR: {err_msg}", file=sys.stderr)
            _send_diagnostic_notice(
                topic,
                title=f"Drill Notice: #{num} Not Armed",
                message=f"Issue #{num} has no armed proposal yet. Armed: {armed_ids}.",
                dry_run=args.dry_run,
                secrets=secrets,
            )
            write_step_summary(
                mode="drill_proposal",
                watched_rows=[],
                armed_ids=armed_ids,
                rate_limit="n/a",
                errors=[err_msg],
                secrets=secrets,
            )
            return 1

        html_url = f"https://github.com/{REPO}/issues/{num}"
        title = ""
        comments: int | None = None
        if not args.dry_run:
            try:
                issue = github_get(
                    f"https://api.github.com/repos/{REPO}/issues/{num}",
                    token,
                    telemetry=telemetry,
                    secrets=secrets,
                )
                title = issue.get("title", "")
                comments = issue.get("comments")
            except Exception as exc:
                print(
                    f"WARN: Could not fetch live title for #{num} during drill: "
                    f"{sanitize_text(str(exc), secrets)}",
                    file=sys.stderr,
                )

        try:
            send_armed_alert(
                topic,
                num,
                title,
                html_url,
                comments=comments,
                proposal_text=proposals[num],
                is_drill=True,
                dry_run=args.dry_run,
                secrets=secrets,
            )
        except Exception as exc:
            err_msg = f"Drill failed for #{num}: {sanitize_text(str(exc), secrets)}"
            print(f"ERROR: {err_msg}", file=sys.stderr)
            write_step_summary(
                mode="drill_proposal",
                watched_rows=[],
                armed_ids=armed_ids,
                rate_limit=str(telemetry.get("rate_limit_remaining", "unknown")),
                errors=[err_msg],
                secrets=secrets,
            )
            return 1

        if args.dry_run:
            print("[DRY-RUN] Drill complete (did not modify seen.json or send notifications).")
        else:
            print(f"SENT 1-tap Copy + Backup drill for #{num} (seen.json unchanged).")
        write_step_summary(
            mode="drill_proposal",
            watched_rows=[],
            armed_ids=armed_ids,
            rate_limit=str(telemetry.get("rate_limit_remaining", "unknown")),
            errors=[],
            secrets=secrets,
        )
        return 0

    if args.test_ping:
        gh_status = "unknown"
        ping_errors: list[str] = []
        try:
            rl = github_get(
                "https://api.github.com/rate_limit",
                token,
                telemetry=telemetry,
                secrets=secrets,
            )
            core = (rl.get("resources") or {}).get("core") or {}
            rem = core.get("remaining", telemetry.get("rate_limit_remaining", "?"))
            lim = core.get("limit", telemetry.get("rate_limit_limit", "?"))
            gh_status = f"{rem}/{lim}"
        except Exception as exc:
            err = f"GitHub connectivity check failed: {sanitize_text(str(exc), secrets)}"
            ping_errors.append(err)
            gh_status = "error"
            print(f"WARN: {err}", file=sys.stderr)

        gh_repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
        actions_url = f"https://github.com/{gh_repo}/actions" if gh_repo else None
        actions = (
            [{"action": "view", "label": "Open Actions", "url": actions_url}]
            if actions_url
            else None
        )
        msg = (
            f"Health check OK! Watching {len(watched_issues)} issues {watched_issues} "
            f"+ new Web Help Wanted drops.\n"
            f"Armed proposals: {armed_ids} | GitHub rate limit: {gh_status}\n"
            f"Tip: Run workflow with mode=drill_proposal to test 1-tap proposal copy."
        )
        if args.dry_run:
            print(f"[DRY-RUN] Would send health ping: {msg}")
        else:
            try:
                send_ntfy(
                    topic,
                    title="Expensify Watcher Health Ping",
                    message=msg,
                    priority=3,
                    tags=["white_check_mark", "rocket"],
                    click_url=actions_url,
                    actions=actions,
                    secrets=secrets,
                )
                print("Sent health ping notification.")
            except Exception as exc:
                err = f"Health ping failed: {sanitize_text(str(exc), secrets)}"
                ping_errors.append(err)
                print(f"ERROR: {err}", file=sys.stderr)
                write_step_summary(
                    mode="health_ping",
                    watched_rows=[],
                    armed_ids=armed_ids,
                    rate_limit=gh_status,
                    errors=ping_errors,
                    secrets=secrets,
                )
                return 1
        write_step_summary(
            mode="health_ping",
            watched_rows=[],
            armed_ids=armed_ids,
            rate_limit=gh_status,
            errors=ping_errors,
            secrets=secrets,
        )
        return 0

    # Normal watcher pass (single run or micro-burst polling loop).
    loop_seconds = max(0, int(args.loop_seconds))
    interval_seconds = max(5, int(args.interval_seconds))
    start_time = time.monotonic()
    last_result: dict[str, Any] = {}
    pass_num = 0

    while True:
        pass_num += 1
        if loop_seconds > 0:
            elapsed = int(time.monotonic() - start_time)
            print(f"\n--- Poll pass #{pass_num} (elapsed={elapsed}s / {loop_seconds}s) ---")

        last_result = run_once(
            token=token,
            topic=topic,
            proposals=proposals,
            watched_issues=watched_issues,
            state_path=STATE_FILE,
            dry_run=args.dry_run,
            sent_live_ping=False,
            secrets=secrets,
            telemetry=telemetry,
        )

        if loop_seconds <= 0:
            break
        if last_result["changed"]:
            print("State changed (alert/init); exiting poll loop immediately to commit seen.json.")
            break
        remaining = loop_seconds - (time.monotonic() - start_time)
        if remaining < interval_seconds:
            print(f"Poll window complete (remaining={int(remaining)}s < interval={interval_seconds}s).")
            break
        time.sleep(interval_seconds)

    rate_limit_str = (
        f"{telemetry.get('rate_limit_remaining', '?')}/{telemetry.get('rate_limit_limit', '?')}"
        if telemetry
        else "unknown"
    )
    write_step_summary(
        mode=f"watcher (passes={pass_num})",
        watched_rows=last_result.get("watched_rows", []),
        armed_ids=armed_ids,
        rate_limit=rate_limit_str,
        errors=last_result.get("errors", []),
        secrets=secrets,
    )

    if last_result.get("all_failed") and not args.dry_run:
        print("ERROR: All GitHub checks failed during watcher run.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
