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


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate and bundle proposals into PROPOSALS_JSON.")
    parser.add_argument("--check", action="store_true", help="Validate only; do not modify clipboard.")
    parser.add_argument("--print", dest="print_json", action="store_true", help="Print the bundled JSON to stdout.")
    args = parser.parse_args()

    pattern = os.path.join(PROPOSALS_DIR, "*-proposal.md")
    files = sorted(glob.glob(pattern))
    if not files:
        print(f"ERROR: No proposal files found matching {pattern}", file=sys.stderr)
        return 1

    mapping: dict[str, str] = {}
    has_errors = False

    print(f"Scanning {PROPOSALS_DIR} ({len(files)} file(s)):")
    for path in files:
        name = os.path.basename(path)
        match = FILENAME_RE.match(name)
        if not match:
            print(f"  SKIP  {name} (filename does not match <issue>-proposal.md)")
            continue
        issue_num = match.group(1)
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read().strip()
        byte_len = len(text.encode("utf-8"))
        issues: list[str] = []
        if not text.startswith("## Proposal"):
            issues.append("does not start with '## Proposal'")
        if byte_len > MAX_NTFY_BYTES:
            issues.append(f"exceeds ntfy safe limit ({byte_len} > {MAX_NTFY_BYTES} bytes)")
        if issues:
            has_errors = True
            print(f"  ERROR #{issue_num} ({byte_len} bytes): {'; '.join(issues)}")
        else:
            print(f"  OK    #{issue_num} ({byte_len} bytes)")
            mapping[issue_num] = text

    if has_errors or not mapping:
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
    print(f"Copied PROPOSALS_JSON ({len(mapping)} proposals, {payload_bytes} bytes) to clipboard! Paste into GitHub Secret: PROPOSALS_JSON")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
