#!/usr/bin/env python3
"""Scan newest pre-Help-Wanted External Web-compatible Expensify/App issues."""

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
USER_AGENT = "expensify-target-scanner"

WEB_RE = re.compile(r"\[x\]\s*(Windows|MacOS)", re.IGNORECASE)
MOBILE_RE = re.compile(r"\[x\]\s*(iOS|Android)", re.IGNORECASE)
PRICE_RE = re.compile(r"\[\$\s*(\d+)\]")
PROPOSAL_RE = re.compile(r"^##\s*Proposal\b", re.IGNORECASE | re.MULTILINE)
BLOCKER_RE = re.compile(r"\b(netsuite|quickbooks|xero|sage|intacct|voiceover|screen\s*reader|saml|okta|emulator\s*only)\b", re.IGNORECASE)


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


def classify_platform(body: str) -> tuple[bool, str]:
    text = body or ""
    has_web = bool(WEB_RE.search(text))
    has_mobile = bool(MOBILE_RE.search(text))
    if has_web and has_mobile:
        return True, "Web+Mobile"
    if has_web:
        return True, "Web"
    if has_mobile:
        return False, "Mobile-only"
    return True, "Unspecified"


def analyze_comments(comments: list[dict[str, Any]]) -> tuple[str, list[str]]:
    melvin_status = "Melvin: none"
    proposal_authors: list[str] = []
    for c in comments:
        user = (c.get("user") or {}).get("login", "")
        body = c.get("body") or ""
        if user == "melvin-bot[bot]":
            if "Issue Analysis" in body:
                melvin_status = "Melvin: FAILED (Issue Analysis)"
            elif PROPOSAL_RE.search(body):
                melvin_status = "Melvin: HAS PROPOSAL"
            else:
                melvin_status = "Melvin: commented"
            continue
        if PROPOSAL_RE.search(body):
            if user not in proposal_authors:
                proposal_authors.append(user)
    return melvin_status, proposal_authors


def main() -> int:
    parser = argparse.ArgumentParser(description="Find freshest pre-Help-Wanted Web Expensify/App targets.")
    parser.add_argument("--limit", type=int, default=10, help="Max candidate Web issues to inspect deeply (default: 10).")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or None
    query = (
        f'repo:{REPO} is:issue is:open label:External '
        f'-label:"Help Wanted" -label:"Awaiting Payment" -label:Reviewing -label:Overdue'
    )
    url = (
        f"https://api.github.com/search/issues?q={urllib.parse.quote(query)}"
        f"&sort=created&order=desc&per_page=15"
    )
    res = github_get(url, token)
    items = res.get("items", [])

    candidates: list[dict[str, Any]] = []
    for item in items:
        is_web_ok, plat = classify_platform(item.get("body") or "")
        if not is_web_ok:
            continue
        title = item.get("title") or ""
        blocker_match = BLOCKER_RE.search(title)
        if blocker_match:
            print(f"SKIP #{item['number']} [blocker: {blocker_match.group(1)}] {title[:70]}")
            continue
        candidates.append({"item": item, "plat": plat})
        if len(candidates) >= args.limit:
            break

    results: list[dict[str, Any]] = []
    for entry in candidates:
        item = entry["item"]
        num = int(item["number"])
        title = item.get("title") or ""
        price_match = PRICE_RE.search(title)
        price = f"${price_match.group(1)}" if price_match else "$?"
        created = (item.get("created_at") or "")[:10]
        comments = github_get(f"https://api.github.com/repos/{REPO}/issues/{num}/comments?per_page=30", token)
        melvin_status, proposal_authors = analyze_comments(comments)
        is_best = (
            entry["plat"] == "Web"
            and melvin_status == "Melvin: FAILED (Issue Analysis)"
            and len(proposal_authors) <= 1
        )
        results.append(
            {
                "num": num,
                "price": price,
                "created": created,
                "plat": entry["plat"],
                "melvin": melvin_status,
                "proposals": proposal_authors,
                "title": title,
                "url": item.get("html_url") or f"https://github.com/{REPO}/issues/{num}",
                "is_best": is_best,
                "score": (
                    (0 if is_best else 1),
                    (0 if "FAILED" in melvin_status else 1),
                    len(proposal_authors),
                    (0 if entry["plat"] == "Web" else 1),
                ),
            }
        )

    results.sort(key=lambda r: r["score"])

    print(f"\n=== Pre-Help-Wanted Web Targets ({len(results)} of {res.get('total_count', '?')} total External) ===")
    for r in results:
        tag = "[TOP PICK] " if r["is_best"] else "           "
        authors = ", ".join(r["proposals"]) if r["proposals"] else "none"
        print(f"{tag}#{r['num']} | {r['price']} | {r['created']} | {r['plat']} | {r['melvin']} | proposals({len(r['proposals'])}): [{authors}]")
        print(f"           {r['title']}")
        print(f"           {r['url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
