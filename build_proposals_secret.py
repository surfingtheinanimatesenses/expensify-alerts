#!/usr/bin/env python3
"""Bundle ../proposals/*-proposal.md into PROPOSALS_JSON and copy to Windows clipboard."""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROPOSALS_DIR = os.path.normpath(os.path.join(SCRIPT_DIR, "..", "proposals"))
FILENAME_RE = re.compile(r"^(\d+)-proposal\.md$")
MAX_NTFY_BYTES = 4000
MAX_GITHUB_SECRET_BYTES = 48000
AI_SLOP_RE = re.compile(
    r"\b(delve|tapestry|testament to|beacon of|navigating the landscape)\b",
    re.IGNORECASE,
)


def collect_and_validate_proposals(proposals_dir: str) -> tuple[dict[str, str], list[str]]:
    """Validate all *-proposal.md files in proposals_dir and return (mapping, errors)."""
    pattern = os.path.join(proposals_dir, "*-proposal.md")
    files = sorted(glob.glob(pattern))
    if not files:
        return {}, [f"No proposal files found matching {pattern}"]

    mapping: dict[str, str] = {}
    seen_texts: dict[str, str] = {}
    errors: list[str] = []

    print(f"Scanning {proposals_dir} ({len(files)} file(s)):")
    for path in files:
        name = os.path.basename(path)
        match = FILENAME_RE.match(name)
        if not match:
            print(f"  SKIP  {name} (filename does not match <issue>-proposal.md)")
            continue
        issue_num = match.group(1)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read().strip()
        except (UnicodeDecodeError, OSError) as exc:
            msg = f"#{issue_num}: could not read as UTF-8 ({exc})"
            errors.append(msg)
            print(f"  ERROR {msg}")
            continue

        byte_len = len(text.encode("utf-8"))
        issues: list[str] = []
        if not text.startswith("## Proposal"):
            issues.append("does not start with '## Proposal'")
        if not text.isascii():
            non_ascii = sorted({ch for ch in text if ord(ch) > 127})
            sample = " ".join(f"U+{ord(ch):04X}" for ch in non_ascii[:5])
            issues.append(f"contains non-ASCII characters ({sample})")
        if " -- " in text:
            issues.append("contains double-dash prose separator (' -- ')")
        slop_match = AI_SLOP_RE.search(text)
        if slop_match:
            issues.append(f"contains banned AI buzzword ('{slop_match.group(0)}')")
        if byte_len > MAX_NTFY_BYTES:
            issues.append(f"exceeds ntfy safe limit ({byte_len} > {MAX_NTFY_BYTES} bytes)")

        normalized = " ".join(text.split())
        if normalized in seen_texts:
            other_num = seen_texts[normalized]
            issues.append(f"Duplicate proposal content between #{other_num} and #{issue_num}")
        else:
            seen_texts[normalized] = issue_num

        if issues:
            msg = f"#{issue_num} ({byte_len} bytes): {'; '.join(issues)}"
            errors.append(msg)
            print(f"  ERROR {msg}")
        else:
            print(f"  OK    #{issue_num} ({byte_len} bytes, pure ASCII)")
            mapping[issue_num] = text

    if not mapping and not errors:
        errors.append("No valid <issue>-proposal.md files found.")

    if mapping:
        payload = json.dumps(mapping, separators=(",", ":"), ensure_ascii=True)
        payload_bytes = len(payload.encode("utf-8"))
        if payload_bytes >= MAX_GITHUB_SECRET_BYTES:
            errors.append(
                f"Total PROPOSALS_JSON ({payload_bytes} bytes) meets or exceeds "
                f"GitHub Secret limit ({MAX_GITHUB_SECRET_BYTES} bytes)."
            )
        if json.loads(payload) != mapping:
            errors.append("JSON round-trip integrity check failed.")

    return mapping, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate and bundle proposals into PROPOSALS_JSON.")
    parser.add_argument("--check", action="store_true", help="Validate only; do not modify clipboard.")
    parser.add_argument("--print", dest="print_json", action="store_true", help="Print the bundled JSON to stdout.")
    parser.add_argument("--dir", dest="proposals_dir", default=PROPOSALS_DIR, help="Override proposals directory.")
    args = parser.parse_args(argv)

    mapping, errors = collect_and_validate_proposals(args.proposals_dir)
    if errors or not mapping:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        print("Validation failed; clipboard not updated.", file=sys.stderr)
        return 1

    payload = json.dumps(mapping, separators=(",", ":"), ensure_ascii=True)
    payload_bytes = len(payload.encode("utf-8"))

    if args.print_json:
        print(payload)

    if args.check:
        print(f"CHECK OK: {len(mapping)} proposal(s), {payload_bytes} bytes total.")
        return 0

    subprocess.run(["clip"], input=payload.encode("utf-8"), check=True)
    print(
        f"Copied PROPOSALS_JSON ({len(mapping)} proposals, {payload_bytes} bytes) to clipboard! "
        "Paste into GitHub Secret: PROPOSALS_JSON"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
