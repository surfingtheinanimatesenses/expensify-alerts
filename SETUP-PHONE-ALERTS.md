# 24/7 Phone Alert Setup (Laptop OFF, Rs. 0)

This watcher is **alert-only**: it never posts comments to GitHub. When your phone buzzes, open the link, do a 20-second check on the latest comments, and manually paste your pre-written proposal.

---

## Step 1: Subscribe in the `ntfy` app on your phone
1. Open the **ntfy** app on your phone (Android or iOS).
2. Tap **+** to subscribe to a topic.
3. Invent a **long random secret topic name** (treat it like a password so nobody else can subscribe or spam you), for example:
   `archit-exp-7k9m2p4q8x`
4. Tap **Subscribe**. Keep notifications enabled (and disable battery optimization for ntfy on Android so urgent alerts buzz instantly).

---

## Step 2: Create a new Public GitHub repo
1. Go to https://github.com/new
2. Repository name: `expensify-alerts` (or any name you like)
3. Select **Public** *(required for unlimited free GitHub Actions minutes)*.
4. Leave **Add a README**, **.gitignore**, and **license** **unchecked**.
5. Click **Create repository**.

---

## Step 3: Save your private `NTFY_TOPIC` as a GitHub Secret
Even though the repo is public, your secret is encrypted and hidden from everyone.
1. Inside your new repo, click **Settings** → **Secrets and variables** → **Actions**.
2. Click **New repository secret**.
3. Name: `NTFY_TOPIC`
4. Secret: paste the exact topic name you subscribed to in Step 1 (e.g. `archit-exp-7k9m2p4q8x`).
5. Click **Add secret**.

*(Optional note: `GITHUB_TOKEN` is provided automatically by GitHub Actions — you do not need to create it.)*

---

## Step 4: Push this watcher folder (Windows PowerShell 5.1)
Replace `<YOUR_GITHUB_USERNAME>` and `<REPO_NAME>` with your real values:

```powershell
cd C:\Users\archi\OneDrive\bug-bounty\watcher
git init
git add .
git commit -m "Add Expensify Help Wanted phone watcher"
git branch -M main
git remote add origin https://github.com/<YOUR_GITHUB_USERNAME>/<REPO_NAME>.git
git push -u origin main
```

---

## Step 5: Test your phone alert immediately
1. In your GitHub repo, open the **Actions** tab.
2. Click **Expensify Help Wanted Watcher** on the left.
3. Click **Run workflow** → **Run workflow**.
4. Wait ~20 seconds — your phone should buzz with **"Expensify Watcher Test Ping"**.

From now on, GitHub's cloud runners run every ~5 minutes (even when your laptop is completely shut down). Note: GitHub's scheduled cron can occasionally run slightly delayed during peak load, and `seen.json` is committed automatically whenever a new issue is alerted so you never get duplicate buzzes.
