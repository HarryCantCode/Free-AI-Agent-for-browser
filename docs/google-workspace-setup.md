# Google Workspace Setup Guide (Gmail + Google Docs + Google Drive)

Your Browser AI Agent connects directly to **Gmail**, **Google Docs**, and **Google Drive** using official Google OAuth 2.0 credentials—no Node.js or external MCP server processes required.

## Step 1 — Create a Google Cloud Project
1. Go to [Google Cloud Console](https://console.cloud.google.com/).
2. Click the project dropdown at the top left → **New Project**.
3. Give it a name (e.g., `Personal Browser AI Agent`) and click **Create**.

## Step 2 — Enable the 3 APIs
In your new project, open **APIs & Services → Library** and enable:
1. **Gmail API**
2. **Google Docs API**
3. **Google Drive API**

## Step 3 — Configure the OAuth Consent Screen
1. Go to **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Overview**).
2. Choose **External** → fill in an app name (e.g., `Browser AI Agent`) and your email.
3. Under **Audience / Test users**, add **your own Gmail address** (this keeps the app private to you in Testing mode without needing Google verification).

## Step 4 — Download Your OAuth Client JSON
1. Go to **APIs & Services → Credentials** → **Create Credentials → OAuth client ID**.
2. Application type: **Desktop app**.
3. Name it `Browser AI Agent` and click **Create**.
4. Click **Download JSON** and save the file inside your project folder as:
   ```text
   d:\Coding projects\Projects\AI Agent\google_credentials.json
   ```
   *(Already listed in `.gitignore` so it is never committed.)*

## Step 5 — Connect in 1 Click
- **Web UI:** Open the left **Controls** panel → **Google Workspace** → click **Connect Google**.
- **CLI:** Run `/google connect` (or check status with `/google status`).

Your browser will open Google's sign-in screen once. Approve access, and the agent saves a local refresh token to `google_token.json` (also `.gitignore`d).

## Example Prompts Once Connected
- *"Create a Google Doc titled Project Update with a 3-bullet summary, then email the link to alex@example.com."*
- *"Search my Gmail for invoices from November and summarize them."*
- *"Create a meeting agenda doc and send the link to Mike on Messenger."*
- *"Export my Project Update doc as a PDF."*
