#!/usr/bin/env python3
"""Alert-only Expensify/App Help Wanted watcher using ntfy.sh.

NEVER posts comments or interacts with GitHub issues as a writer.
Designed to run on GitHub Actions (free on public repos) or locally.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

REPO = "Expensify/App"
WATCHED_ISSUES = [110386, 110469, 110174, 110329]
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seen.json")
MAX_SEEN_IDS = 300
MAX_NTFY_BYTES = 4000
USER_AGENT = "expensify-bounty-watcher"

WEB_PLATFORM_RE = re.compile(r"\[x\]\s*(Windows|MacOS)", re.IGNORECASE)
MOBILE_PLATFORM_RE = re.compile(r"\[x\]\s*(iOS|Android)", re.IGNORECASE)


def github_get(url: str, token: str | None) -> Any:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API HTTP {exc.code} for {url}: {body[:300]}") from exc


def send_ntfy(
    topic: str,
    title: str,
    message: str,
    *,
    priority: int = 3,
    tags: str = "bell",
    click_url: str | None = None,
    actions: str | None = None,
) -> None:
    if not topic:
        print("WARN: NTFY_TOPIC is empty; skipping push notification.", file=sys.stderr)
        return
    url = f"https://ntfy.sh/{urllib.parse.quote(topic, safe='')}"
    # Keep HTTP headers strictly ASCII so http.client never raises UnicodeEncodeError.
    safe_title = title.encode("ascii", errors="replace").decode("ascii")
    headers = {
        "Title": safe_title,
        "Priority": str(priority),
        "Tags": tags,
        "Content-Type": "text/plain; charset=utf-8",
    }
    if click_url:
        headers["Click"] = click_url
    if actions:
        headers["Actions"] = actions.encode("ascii", errors="replace").decode("ascii")
    req = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()


def load_state(path: str) -> dict[str, Any]:
    if not os.path.exists(path):
        return {"initialized": False, "alerted_help_wanted": []}
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        return {"initialized": False, "alerted_help_wanted": []}
    alerted = data.get("alerted_help_wanted", [])
    if not isinstance(alerted, list):
        alerted = []
    return {
        "initialized": bool(data.get("initialized", False)),
        "alerted_help_wanted": sorted({int(x) for x in alerted}),
    }


def save_state(path: str, initialized: bool, alerted_ids: set[int]) -> None:
    capped = sorted(alerted_ids)[-MAX_SEEN_IDS:]
    payload = {
        "initialized": initialized,
        "alerted_help_wanted": capped,
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")


def load_proposals_from_env() -> dict[int, str]:
    raw = os.environ.get("PROPOSALS_JSON") or ""
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        print("WARN: PROPOSALS_JSON could not be parsed as valid JSON; ignoring.", file=sys.stderr)
        return {}
    if not isinstance(parsed, dict):
        print("WARN: PROPOSALS_JSON must be a JSON object mapping issue numbers to text; ignoring.", file=sys.stderr)
        return {}
    proposals: dict[int, str] = {}
    for key, val in parsed.items():
        if not isinstance(val, str) or not val.strip():
            continue
        try:
            num = int(str(key).strip())
        except ValueError:
            continue
        proposals[num] = val.strip()
    return proposals


def send_proposal_copy_notification(topic: str, num: int, proposal_text: str, html_url: str, dry_run: bool) -> None:
    comment_url = f"{html_url}#new_comment_field"
    actions = f"view, Open #{num} Comment Box, {comment_url}"
    encoded = proposal_text.encode("utf-8")
    byte_len = len(encoded)
    if byte_len > MAX_NTFY_BYTES:
        print(f"  WARN: Proposal for #{num} is {byte_len} bytes (> {MAX_NTFY_BYTES}); sending pointer notice instead.")
        if dry_run:
            print(f"  [DRY-RUN] Would send oversized proposal notice for #{num} ({byte_len} bytes) -> {comment_url}")
            return
        send_ntfy(
            topic,
            title=f"PROPOSAL #{num} TOO LONG FOR NTFY",
            message=f"Proposal #{num} is {byte_len} bytes (ntfy limit is 4096 bytes). Open proposals/{num}-proposal.md to copy it.",
            priority=4,
            tags="warning,clipboard",
            click_url=comment_url,
            actions=actions,
        )
        return
    if dry_run:
        print(f"  [DRY-RUN] Would send private copy-ready proposal for #{num} ({byte_len} bytes) | click={comment_url} | actions={actions}")
        return
    send_ntfy(
        topic,
        title=f"COPY PROPOSAL #{num} (Long-press -> Copy)",
        message=proposal_text,
        priority=4,
        tags="clipboard",
        click_url=comment_url,
        actions=actions,
    )
    print(f"  SENT private copy-ready proposal for #{num} ({byte_len} bytes)")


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


def main() -> int:
    parser = argparse.ArgumentParser(description="Alert-only Expensify Help Wanted watcher.")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without sending alerts or modifying seen.json.")
    parser.add_argument("--test-ping", action="store_true", help="Send a live confirmation ping to ntfy.")
    parser.add_argument("--test-issue", type=int, default=None, help="Drill the 2-notification copy flow for an armed issue number.")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or None
    topic = (os.environ.get("NTFY_TOPIC") or "").strip()
    proposals = load_proposals_from_env()
    armed_ids = sorted(proposals.keys())

    if args.test_issue is not None:
        num = args.test_issue
        if num not in proposals:
            print(
                f"ERROR: Issue #{num} is not in PROPOSALS_JSON. Armed proposals: {armed_ids}",
                file=sys.stderr,
            )
            return 1
        html_url = f"https://github.com/{REPO}/issues/{num}"
        comment_url = f"{html_url}#new_comment_field"
        actions = f"view, Open #{num} Comment Box, {comment_url}; view, Top of Issue, {html_url}"
        alert_title = f"[TEST] READY TO PASTE: Expensify #{num} is HELP WANTED!"
        alert_body = (
            f"Drill alert for #{num} (seen.json unchanged).\n"
            f"Flow: Long-press Copy on the next alert -> tap Open #{num} Comment Box -> Paste -> Comment."
        )
        if args.dry_run:
            print(f"[DRY-RUN] Would send Alert #1: {alert_title} | click={comment_url} | actions={actions}")
            send_proposal_copy_notification(topic, num, proposals[num], html_url, dry_run=True)
            print("[DRY-RUN] Did not modify seen.json or send notifications.")
            return 0
        send_ntfy(
            topic,
            title=alert_title,
            message=alert_body,
            priority=5,
            tags="rotating_light,moneybag",
            click_url=comment_url,
            actions=actions,
        )
        send_proposal_copy_notification(topic, num, proposals[num], html_url, dry_run=False)
        print(f"SENT 2-notification drill for #{num} (seen.json unchanged).")
        return 0

    state = load_state(STATE_FILE)
    was_initialized = bool(state["initialized"])
    alerted_ids: set[int] = set(state["alerted_help_wanted"])
    original_alerted = set(alerted_ids)
    watched_issues = sorted(set(WATCHED_ISSUES) | set(proposals.keys()))
    watched_set = set(watched_issues)

    sent_live_ping = False
    if args.test_ping:
        msg = (
            f"Expensify Watcher is LIVE! Monitoring watched issues {watched_issues} "
            f"+ new Web Help Wanted drops. Armed proposals: {armed_ids}."
        )
        if args.dry_run:
            print(f"[DRY-RUN] Would send test ping: {msg}")
        else:
            send_ntfy(
                topic,
                title="Expensify Watcher Test Ping",
                message=msg,
                priority=3,
                tags="white_check_mark,rocket",
            )
            sent_live_ping = True
            print("Sent test ping notification.")

    # Check A: Watched pre-Help-Wanted issues
    print(f"=== Check A: Watched Issues ({len(watched_issues)}) | Armed proposals: {armed_ids} ===")
    for num in watched_issues:
        issue = github_get(f"https://api.github.com/repos/{REPO}/issues/{num}", token)
        issue_state = issue.get("state", "unknown")
        labels = [lbl.get("name", "") for lbl in issue.get("labels", [])]
        is_hw = "Help Wanted" in labels
        comments = issue.get("comments", 0)
        title = issue.get("title", "")
        html_url = issue.get("html_url", f"https://github.com/{REPO}/issues/{num}")
        print(f"  #{num} [{issue_state}] HW={is_hw} comments={comments} armed={num in proposals} labels={labels}")

        if issue_state == "open" and is_hw and num not in alerted_ids:
            comment_url = f"{html_url}#new_comment_field"
            actions = f"view, Open #{num} Comment Box, {comment_url}; view, Top of Issue, {html_url}"
            alert_title = f"READY TO PASTE: Expensify #{num} is HELP WANTED!"
            alert_body = (
                f"{title}\n"
                f"Comments: {comments}\n"
                f"Action: Tap notification to open comment box, skim latest comments, then copy proposal from the next alert."
            )
            if args.dry_run:
                print(f"  [DRY-RUN] Would send URGENT ntfy alert: {alert_title} -> {comment_url} | actions={actions}")
                if num in proposals:
                    send_proposal_copy_notification(topic, num, proposals[num], html_url, dry_run=True)
            else:
                send_ntfy(
                    topic,
                    title=alert_title,
                    message=alert_body,
                    priority=5,
                    tags="rotating_light,moneybag",
                    click_url=comment_url,
                    actions=actions,
                )
                if num in proposals:
                    send_proposal_copy_notification(topic, num, proposals[num], html_url, dry_run=False)
                alerted_ids.add(num)
                print(f"  SENT URGENT alert for #{num}")

    # Check B: Newly labeled Web-compatible Help Wanted issues
    query = f'repo:{REPO} is:issue is:open label:"Help Wanted" -label:"Awaiting Payment"'
    search_url = (
        f"https://api.github.com/search/issues?q={urllib.parse.quote(query)}"
        f"&sort=updated&order=desc&per_page=15"
    )
    print("\n=== Check B: Search Open Help Wanted (Web-compatible) ===")
    search_res = github_get(search_url, token)
    items = search_res.get("items", [])
    print(f"  Total reported={search_res.get('total_count', '?')}, fetched={len(items)}")

    if not was_initialized:
        seeded = []
        for item in items:
            num = int(item["number"])
            if num not in watched_set and num not in alerted_ids:
                alerted_ids.add(num)
                seeded.append(num)
        print(f"  First-run seeding: recorded {len(seeded)} existing Help Wanted issues without alerting: {seeded}")
        for item in items:
            num = int(item["number"])
            is_web_friendly, plat = classify_platforms(item.get("body", ""))
            print(f"    #{num} [{plat} | web_ok={is_web_friendly} | c={item.get('comments', 0)}] {item.get('title', '')[:80]}")

        msg = (
            f"Expensify Watcher is LIVE! Monitoring watched issues {watched_issues} "
            f"+ new Web Help Wanted drops. Armed proposals: {armed_ids}."
        )
        if args.dry_run:
            print(f"  [DRY-RUN] Would mark initialized=True and send live ping: {msg}")
        else:
            if topic and not sent_live_ping:
                send_ntfy(
                    topic,
                    title="Expensify Watcher is LIVE",
                    message=msg,
                    priority=3,
                    tags="white_check_mark,bell",
                )
                print("  Sent first-run confirmation ping.")
    else:
        for item in items:
            num = int(item["number"])
            is_web_friendly, plat = classify_platforms(item.get("body", ""))
            comments = item.get("comments", 0)
            title = item.get("title", "")
            html_url = item.get("html_url", f"https://github.com/{REPO}/issues/{num}")
            print(f"  #{num} [{plat} | web_ok={is_web_friendly} | c={comments} | seen={num in alerted_ids}] {title[:70]}")

            if not is_web_friendly or num in alerted_ids:
                continue

            comment_url = f"{html_url}#new_comment_field"
            actions = f"view, Open #{num} Comment Box, {comment_url}; view, Top of Issue, {html_url}"
            alert_title = f"NEW Web Help Wanted: Expensify #{num}"
            alert_body = (
                f"{title}\n"
                f"Platform: {plat} | Comments: {comments}\n"
                f"Review comments before drafting or posting a proposal."
            )
            if args.dry_run:
                print(f"  [DRY-RUN] Would send ntfy alert: {alert_title} -> {comment_url} | actions={actions}")
                if num in proposals:
                    send_proposal_copy_notification(topic, num, proposals[num], html_url, dry_run=True)
            else:
                send_ntfy(
                    topic,
                    title=alert_title,
                    message=alert_body,
                    priority=4,
                    tags="bell,dollar",
                    click_url=comment_url,
                    actions=actions,
                )
                if num in proposals:
                    send_proposal_copy_notification(topic, num, proposals[num], html_url, dry_run=False)
                alerted_ids.add(num)
                print(f"  SENT alert for #{num}")

    changed = (not was_initialized) or (alerted_ids != original_alerted)
    if changed and not args.dry_run:
        save_state(STATE_FILE, initialized=True, alerted_ids=alerted_ids)
        print(f"\nUpdated {STATE_FILE} (initialized=True, count={len(sorted(alerted_ids)[-MAX_SEEN_IDS:])}).")
    elif args.dry_run:
        print("\n[DRY-RUN] Did not modify seen.json or send notifications.")
    else:
        print("\nNo state changes.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
