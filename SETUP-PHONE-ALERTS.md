# 24/7 Phone Alert Setup (Laptop OFF, Rs. 0)

This watcher is **alert-only**: it never posts comments to GitHub. When your phone buzzes, tap **Copy Proposal** (or long-press the backup card), tap **Open Comment Box**, skim the latest comments, paste, and post manually.

---

## Step 1: Subscribe in the `ntfy` app on your phone
1. Open the **ntfy** app on your phone (Android or iOS). For the 1-tap **Copy Proposal** button, keep the app updated to **v1.23.0+** (older versions still get the pure-body Backup Copy alert).
2. Tap **+** to subscribe to a topic.
3. Invent a **long random secret topic name** (treat it like a password so nobody else can subscribe or spam you).
4. Tap **Subscribe**. Keep notifications enabled and set Android Battery optimization for `ntfy` to **Unrestricted** so urgent alerts buzz instantly.

---

## Step 2: Public GitHub repo & Secrets
The repo (`expensify-alerts`) is **Public** for unlimited free GitHub Actions minutes. All private values live ONLY in **Settings -> Secrets and variables -> Actions**:
- `NTFY_TOPIC` — your exact secret `ntfy` topic name.
- `PROPOSALS_JSON` — generated locally by running `python watcher/build_proposals_secret.py` (auto-validates `## Proposal`, pure ASCII, `<= 4000` bytes, and copies pure-ASCII JSON to your clipboard).

*(Note: `GITHUB_TOKEN` is provided automatically by GitHub Actions.)*

---

## Step 3: Push updates safely (Windows PowerShell 5.1)
Because the bot commits `seen.json` automatically on GitHub, always rebase first:

```powershell
cd C:\Users\archi\OneDrive\bug-bounty\watcher
git pull --rebase origin main
git push origin main
```

---

## Step 4: Test the 1-tap Copy Proposal flow anytime
1. Open your GitHub repo -> **Actions** tab.
2. Click **Expensify Help Wanted Watcher** on the left.
3. Click **Run workflow** -> leave `mode` on **`drill_proposal`** (default) and `test_issue` blank (auto-drills your first armed proposal, or pass `110386` / `#110386` / full GitHub issue URL) -> click **Run workflow**.
4. Wait ~20 seconds. You will receive 2 notifications:
   - **Alert #1 (Urgent, Priority 5):** **`[DRILL] READY TO PASTE: Expensify #<num> is HELP WANTED!`** with buttons **`Copy Proposal`**, **`Open Comment Box`**, and **`Top of Issue`**.
   - **Alert #2 (Backup, Priority 4):** **`BACKUP COPY #<num>`** whose body is **only** the exact raw `## Proposal` text (long-press -> Copy works on every app version).

Other workflow dispatch modes:
- `health_ping` — checks GitHub API connectivity + rate limit and sends a status ping.
- `run_watcher_now` — runs a single live watcher pass immediately.

---

## How 24/7 Monitoring Works
- GitHub Actions runs on `2,7,12,17,22,27,32,37,42,47,52,57 * * * *` (offset off peak `:00/:05` minutes) and performs a **micro-burst polling loop** (`--loop-seconds 250 --interval-seconds 45`), polling every ~45 seconds for 4.2 minutes per cron tick and exiting immediately to commit `seen.json` the moment an alert fires.
- Watched issues are checked individually (one transient failure never blocks the others).
- Every HTTP request has automatic retry/backoff (handles `ntfy.sh` HTTP 429 / 5xx and network blips).
- If Alert #1's `copy` action payload is ever rejected (HTTP 400/413), it degrades gracefully and re-sends Alert #1 without the `copy` action so you never miss an urgent alert.
- `ci-tests.yml` runs `python -m unittest discover -s . -p "test_*.py" -v` automatically on every code push.
